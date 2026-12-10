"""Assemblage de la revue ADV : lecteur, stockage SQLite, faux ERP, assistant (agent)."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from app.adapters.erp.fake import FakeERP
from app.adapters.llm.ollama import OllamaLLM
from app.adapters.mail.folder import FolderInbox
from app.adapters.mail.imap import ImapInbox
from app.adapters.mail.smtp import SmtpMailSender
from app.adapters.persistence.json_catalogue import JsonCatalogue
from app.adapters.persistence.json_customers import JsonCustomerDirectory
from app.adapters.persistence.sqlite_reviews import SqliteReviewRepository
from app.application.assistant import ReplyAssistant
from app.application.extract_order import ExtractionOutcome
from app.application.review_order import ReviewService
from app.config import Settings
from app.domain.errors import CopiloteError
from app.ports.inbox import Inbox

if TYPE_CHECKING:  # import pour mypy seulement : le vrai import est retardé (Docling est lourd)
    from app.order_container import OrderReader
    from app.rag_container import RagServices


class _LazyReader:
    """Ne charge Docling + Ollama qu'à la PREMIÈRE commande reçue : la page démarre vite."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._reader: OrderReader | None = None

    def __call__(self, path: Path, note: str = "") -> ExtractionOutcome:
        if self._reader is None:
            from app.order_container import OrderReader

            self._reader = OrderReader(self._settings)
        return self._reader.read(path, note)


class _LazySearch:
    """Recherche RAG pour l'assistant : le modèle d'embeddings n'est chargé qu'au 1er appel."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._rag: RagServices | None = None

    def __call__(self, question: str, client_id: str) -> str:
        if self._rag is None:
            from app.rag_container import build_rag_services

            self._rag = build_rag_services(self._settings)
        results = self._rag.search(question, client_id=client_id, top_k=3)
        if not results:
            return "Aucun document indexé pour ce client."
        passages = (f"[{r.source}, page {r.pages or '?'}]\n{r.text}" for r in results)
        return "\n\n".join(passages)


def build_mail_sender(settings: Settings) -> SmtpMailSender | None:
    """Envoi des mails (réponses aux clients, alertes) : avec la même boîte Gmail que la
    réception, si elle est configurée."""
    if not settings.imap_user or settings.imap_password is None:
        return None
    return SmtpMailSender(
        host=settings.smtp_host,
        user=settings.imap_user,
        password=settings.imap_password.get_secret_value().replace(" ", ""),
    )


def build_review_service(settings: Settings) -> ReviewService:
    llm = OllamaLLM(
        settings.llm_model,
        base_url=settings.ollama_url,
        gpu_layers=settings.llm_gpu_layers,
        keep_alive=settings.llm_keep_alive,
        threads=settings.llm_threads,
    )
    # Le RAG n'est proposé à l'assistant que si des documents ont déjà été indexés.
    search = _LazySearch(settings) if settings.vector_store_path.is_file() else None
    sender = build_mail_sender(settings)
    return ReviewService(
        read=_LazyReader(settings),
        repository=SqliteReviewRepository(settings.review_db_path),
        erp=FakeERP(settings.erp_db_path),
        customers=JsonCustomerDirectory(settings.customers_path),
        catalogue=JsonCatalogue(settings.catalogue_path),
        auto_max_total_ht=settings.auto_max_total_ht,
        assistant=ReplyAssistant(llm, pause_seconds=settings.llm_pause_seconds),
        search=search,
        mail_sender=sender,
    )


def build_inbox(settings: Settings) -> Inbox:
    """La vraie boîte (IMAP) si elle est configurée, sinon le dossier ``data/inbox``."""
    work_dir = settings.upload_dir / "mail"
    if settings.imap_user:
        if settings.imap_password is None:
            raise CopiloteError("COPILOTE_IMAP_PASSWORD manque dans .env")
        return ImapInbox(
            host=settings.imap_host,
            user=settings.imap_user,
            # Gmail affiche le mot de passe d'application avec des espaces : on les retire.
            password=settings.imap_password.get_secret_value().replace(" ", ""),
            work_dir=work_dir,
            keep_in_inbox=settings.mail_keep_in_inbox,
        )
    return FolderInbox(settings.inbox_dir, work_dir)
