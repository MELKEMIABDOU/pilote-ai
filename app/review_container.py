"""Assemblage de la revue ADV : lecteur de commandes + stockage SQLite + faux ERP."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from app.adapters.erp.fake import FakeERP
from app.adapters.persistence.json_customers import JsonCustomerDirectory
from app.adapters.persistence.sqlite_reviews import SqliteReviewRepository
from app.application.extract_order import ExtractionOutcome
from app.application.review_order import ReviewService
from app.config import Settings

if TYPE_CHECKING:  # import pour mypy seulement : le vrai import est retardé (Docling est lourd)
    from app.order_container import OrderReader


class _LazyReader:
    """Ne charge Docling + Ollama qu'à la PREMIÈRE commande reçue : la page démarre vite."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._reader: OrderReader | None = None

    def __call__(self, path: Path) -> ExtractionOutcome:
        if self._reader is None:
            from app.order_container import OrderReader

            self._reader = OrderReader(self._settings)
        return self._reader.read(path)


def build_review_service(settings: Settings) -> ReviewService:
    return ReviewService(
        read=_LazyReader(settings),
        repository=SqliteReviewRepository(settings.review_db_path),
        erp=FakeERP(settings.erp_db_path),
        customers=JsonCustomerDirectory(settings.customers_path),
        auto_max_total_ht=settings.auto_max_total_ht,
    )
