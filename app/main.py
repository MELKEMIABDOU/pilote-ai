"""Point d'entrée de l'API et de la page ADV : ``uv run uvicorn app.main:app``.

Page de revue : http://127.0.0.1:8000/
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from datetime import timedelta

import anyio
from fastapi import FastAPI

from app.adapters.llm.ollama import OllamaLLM
from app.adapters.persistence.json_users import JsonUserStore
from app.api.routes import health
from app.application.collect_mail import MailAttempts, collect_mail
from app.application.health import Alerter, HealthMonitor
from app.application.review_order import ReviewService
from app.config import Settings, get_settings
from app.logging_config import configure_logging
from app.ports.inbox import Inbox
from app.ports.llm import LlmStatus
from app.review_container import build_inbox
from app.web import routes as web
from app.web.auth import Sessions, install_auth, load_secret

logger = logging.getLogger(__name__)


async def poll_mail(
    inbox: Inbox,
    service: ReviewService,
    *,
    minutes: int,
    allowed: tuple[str, ...] = (),
    attempts: MailAttempts | None = None,
    monitor: HealthMonitor | None = None,
) -> None:
    """Relevé automatique : toutes les ``minutes``, les nouveaux mails deviennent des commandes.

    Le relevé tourne dans un thread (il appelle le LLM, qui prend du temps) : la page reste
    utilisable pendant ce temps. Une erreur n'arrête jamais la boucle.
    """
    monitor = monitor or HealthMonitor()
    while True:
        try:
            report = await anyio.to_thread.run_sync(
                lambda: monitor.run_collect(
                    lambda: collect_mail(inbox, service, allowed_senders=allowed, attempts=attempts)
                )
            )
            if report.orders or report.failed:
                logger.info("mail collected", extra={"summary": report.summary})
        except Exception:  # la boucle doit survivre à tout : on journalise et on continue
            logger.exception("mail collection failed")
        await asyncio.sleep(minutes * 60)


async def watch_health(
    monitor: HealthMonitor,
    probe: Callable[[], LlmStatus] | None,
    alerter: Alerter,
    *,
    seconds: int,
) -> None:
    """Toutes les ``seconds`` : vérifie l'IA, puis prévient l'ADV si un problème dure."""
    while True:
        try:
            if probe is not None:
                monitor.record_llm(await anyio.to_thread.run_sync(probe))
            snapshot = monitor.snapshot()
            await anyio.to_thread.run_sync(alerter.check, snapshot)
        except Exception:  # la surveillance ne doit jamais s'arrêter
            logger.exception("health check failed")
        await asyncio.sleep(seconds)


def create_app(
    settings: Settings | None = None,
    *,
    review_service: ReviewService | None = None,
    llm_probe: Callable[[], LlmStatus] | None = None,
) -> FastAPI:
    """``review_service``, ``llm_probe`` : injectables pour les tests (faux LLM, bases
    temporaires). Sans service injecté, l'IA est vérifiée sur le vrai Ollama."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    inbox = build_inbox(settings)
    monitor = HealthMonitor(poll_minutes=settings.mail_poll_minutes)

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

        tasks = []
        if settings.mail_poll_minutes:
            tasks.append(
                asyncio.create_task(
                    poll_mail(
                        inbox,
                        service,
                        minutes=settings.mail_poll_minutes,
                        allowed=settings.allowed_senders,
                        attempts=application.state.mail_attempts,
                        monitor=monitor,
                    )
                )
            )
        probe = llm_probe
        if probe is None and review_service is None:
            probe = OllamaLLM(settings.llm_model, base_url=settings.ollama_url).status
        if settings.health_check_seconds:
            from app.review_container import build_mail_sender

            alerter = Alerter(
                build_mail_sender(settings),
                settings.alert_email,
                after=timedelta(minutes=settings.alert_after_minutes),
            )
            tasks.append(
                asyncio.create_task(
                    watch_health(monitor, probe, alerter, seconds=settings.health_check_seconds)
                )
            )
        yield
        for task in tasks:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    application = FastAPI(title=settings.app_name, lifespan=lifespan)
    application.state.adv_user = settings.adv_user
    application.state.upload_dir = settings.upload_dir
    application.state.inbox = inbox
    application.state.allowed_senders = settings.allowed_senders
    application.state.mail_attempts = MailAttempts(settings.upload_dir / "mail" / "attempts.json")
    application.state.inbox_dir_label = (
        f"la boîte {settings.imap_user}" if settings.imap_user else str(settings.inbox_dir)
    )
    application.state.mail_poll_minutes = settings.mail_poll_minutes
    application.state.health = monitor
    application.state.alert_email = settings.alert_email
    application.state.alert_after_minutes = settings.alert_after_minutes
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
