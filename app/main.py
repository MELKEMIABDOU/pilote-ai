"""Point d'entrée de l'API et de la page ADV : ``uv run uvicorn app.main:app``.

Page de revue : http://127.0.0.1:8000/
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.adapters.mail.folder import FolderInbox
from app.api.routes import health
from app.application.review_order import ReviewService
from app.config import Settings, get_settings
from app.logging_config import configure_logging
from app.web import routes as web


def create_app(
    settings: Settings | None = None, *, review_service: ReviewService | None = None
) -> FastAPI:
    """``review_service`` : injectable pour les tests (faux LLM, bases temporaires)."""
    settings = settings or get_settings()
    configure_logging(settings.log_level)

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
        yield

    application = FastAPI(title=settings.app_name, lifespan=lifespan)
    application.state.adv_user = settings.adv_user
    application.state.upload_dir = settings.upload_dir
    application.state.inbox_dir_label = str(settings.inbox_dir)
    application.state.inbox = FolderInbox(settings.inbox_dir, settings.upload_dir / "mail")
    application.include_router(health.router)
    application.include_router(web.router)
    return application


app = create_app()
