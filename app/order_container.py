"""Assemblage de la lecture des bons de commande : Docling + LLM Ollama + contrôles.

Comme ``rag_container.py`` : le seul endroit qui choisit les implémentations concrètes.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import TracebackType

from app.adapters.extraction.docling import DoclingExtractor
from app.adapters.extraction.order_document import OrderDocumentExtractor
from app.adapters.llm.ollama import OllamaLLM
from app.adapters.persistence.json_catalogue import JsonCatalogue
from app.adapters.persistence.json_customers import JsonCustomerDirectory
from app.application.extract_order import ExtractionOutcome, ExtractOrder, review_extracted_order
from app.application.rule_settings import rule_settings_for
from app.config import Settings, get_settings
from app.domain.completion import complete_order
from app.domain.rules import OrderCheck


class OrderReader:
    """Document → commande extraite → contrôles."""

    def __init__(self, settings: Settings | None = None) -> None:
        settings = settings or get_settings()
        self._extractor = OrderDocumentExtractor(
            DoclingExtractor(tokenizer_model=settings.embedding_model)
        )
        self._llm = OllamaLLM(
            settings.llm_model,
            base_url=settings.ollama_url,
            gpu_layers=settings.llm_gpu_layers,
            keep_alive=settings.llm_keep_alive,
            threads=settings.llm_threads,
        )
        self._extract = ExtractOrder(self._llm)
        self._customers = JsonCustomerDirectory(settings.customers_path)
        self._catalogue = JsonCatalogue(settings.catalogue_path)

    def __call__(self, path: Path) -> tuple[ExtractionOutcome, OrderCheck]:
        outcome = self.read(path)
        # Contrôles avec le tarif du client, comme dans la page ADV.
        rules = rule_settings_for(outcome.order, self._customers, self._catalogue)
        # Cases vides complétées depuis le catalogue et le tarif, comme à la réception.
        completion = complete_order(outcome.order, rules)
        outcome = replace(
            outcome,
            order=completion.order,
            anomalies=(*outcome.anomalies, *completion.anomalies),
        )
        return outcome, review_extracted_order(outcome, rules)

    def read(self, path: Path, note: str = "") -> ExtractionOutcome:
        return self._extract(self._extractor.extract(path), note)

    def close(self) -> None:
        self._llm.close()

    def __enter__(self) -> OrderReader:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()
