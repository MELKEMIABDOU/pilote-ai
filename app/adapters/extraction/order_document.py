"""Choisir comment lire un BON DE COMMANDE (pas un rapport : pour le RAG, voir docling.py).

- PDF avec du texte → texte brut dans l'ordre de lecture (``pdf_text.py``) : les lignes de
  commande restent entières, même quand Docling décale les colonnes d'un tableau ;
- PDF scanné (pas de texte) et autres formats (Excel, Word, HTML, email) → Docling.
"""

from __future__ import annotations

from pathlib import Path

from app.adapters.extraction.pdf_text import PdfTextExtractor, has_text
from app.ports.extraction import DocumentExtractor, ExtractedDocument

# Formats de bon de commande acceptés (page web, boîte mail).
ORDER_FILE_SUFFIXES = frozenset({".pdf", ".xlsx", ".docx", ".html", ".htm", ".eml", ".txt", ".md"})


class OrderDocumentExtractor:
    def __init__(self, docling: DocumentExtractor, pdf_text: DocumentExtractor | None = None):
        self._docling = docling
        self._pdf_text = pdf_text or PdfTextExtractor()

    def extract(self, source: str | Path) -> ExtractedDocument:
        if Path(source).suffix.lower() == ".pdf":
            document = self._pdf_text.extract(source)
            if has_text(document):
                return document
        return self._docling.extract(source)
