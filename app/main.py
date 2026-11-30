"""Point d'entrée de l'API et de la page ADV : ``uv run uvicorn app.main:app``.

Page de revue : http://127.0.0.1:8000/
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import anyio
from fastapi import FastAPI

from app.adapters.persistence.json_users import JsonUserStore
from app.api.routes import health
from app.application.collect_mail import collect_mail
from app.application.review_order import ReviewService
from app.config import Settings, get_settings
from app.logging_config import configure_logging
from app.ports.inbox import Inbox
from app.review_container import build_inbox
from app.web import routes as web
from app.web.auth import Sessions, install_auth, load_secret

logger = logging.getLogger(__name__)


async def poll_mail(
    inbox: Inbox, service: ReviewService, *, minutes: int, allowed: tuple[str, ...] = ()
) -> None:
    """Relevé automatique : toutes les ``minutes``, les nouveaux mails deviennent des commandes.

    Le relevé tourne dans un thread (il appelle le LLM, qui prend du temps) : la page reste
    utilisable pendant ce temps. Une erreur n'arrête jamais la boucle.
    """
    while True:
        try:
            report = await anyio.to_thread.run_sync(
                lambda: collect_mail(inbox, service, allowed_senders=allowed)
            )
            if report.orders or report.failed:
                logger.info("mail collected", extra={"summary": report.summary})
        except Exception:  # la boucle doit survivre à tout : on journalise et on continue
            logger.exception("mail collection failed")
        await asyncio.sleep(minutes * 60)


def create_app(
    settings: Settings | None = None, *, review_service: ReviewService | None = None
) -> FastAPI:
    """``review_service`` : injectable pour les tests (faux LLM, bases temporaires)."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    inbox = build_inbox(settings)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        service = review_service
        if service is None:
            from app.review_container import build_review_service

            service = build_review_service(settings)
        # Reprise : une commande validée dont l'envoi a été coupé (arrêt du PC) est renvoyée,
        # avec la même clé d'idempotence, donc sans doublon dans l'ERP.
        service.resume_pending()
        application.state.reviews = service

        polling = None
        if settings.mail_poll_minutes:
            polling = asyncio.create_task(
                poll_mail(
                    inbox,
                    service,
                    minutes=settings.mail_poll_minutes,
                    allowed=settings.allowed_senders,
                )
            )
        yield
        if polling is not None:
            polling.cancel()
            with suppress(asyncio.CancelledError):
                await polling

    application = FastAPI(title=settings.app_name, lifespan=lifespan)
    application.state.adv_user = settings.adv_user
    application.state.upload_dir = settings.upload_dir
    application.state.inbox = inbox
    application.state.allowed_senders = settings.allowed_senders
    application.state.inbox_dir_label = (
        f"la boîte {settings.imap_user}" if settings.imap_user else str(settings.inbox_dir)
    )
    application.state.mail_poll_minutes = settings.mail_poll_minutes
    application.state.manual_minutes_per_order = settings.manual_minutes_per_order
    install_auth(
        application,
        JsonUserStore(settings.users_path),
        Sessions(load_secret(settings.session_secret_path)),
    )
    application.include_router(health.router)
    application.include_router(web.router)
    return application


app = create_app()
