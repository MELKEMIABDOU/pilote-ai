"""Choisir comment lire un BON DE COMMANDE (pas un rapport : pour le RAG, voir docling.py).

- PDF avec du texte → texte brut dans l'ordre de lecture (``pdf_text.py``) : les lignes de
  commande restent entières, même quand Docling décale les colonnes d'un tableau ;
- texte (.txt, .md) → lu tel quel ;
- PDF scanné (pas de texte), photo, et autres formats (Excel, Word, HTML, email) → Docling
  (OCR pour les scans et les photos).
"""

from __future__ import annotations

from pathlib import Path

from app.adapters.extraction.pdf_text import PdfTextExtractor, has_text
from app.ports.extraction import DocumentExtractor, ExtractedDocument, ExtractedPage

TEXT_SUFFIXES = frozenset({".txt", ".md"})
# Photo ou scan d'un bon de commande : lu par OCR (Docling).
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"})

# Formats de bon de commande acceptés (page web, boîte mail).
ORDER_FILE_SUFFIXES = frozenset(
    {
        ".pdf",
        ".xlsx",
        ".xls",
        ".ods",
        ".csv",
        ".docx",
        ".doc",
        ".odt",
        ".rtf",
        ".html",
        ".htm",
        ".eml",
        ".msg",
        *TEXT_SUFFIXES,
        *IMAGE_SUFFIXES,
    }
)


class OrderDocumentExtractor:
    def __init__(self, docling: DocumentExtractor, pdf_text: DocumentExtractor | None = None):
        self._docling = docling
        self._pdf_text = pdf_text or PdfTextExtractor()

    def extract(self, source: str | Path) -> ExtractedDocument:
        path = Path(source)
        suffix = path.suffix.lower()
        if suffix == ".pdf":
            document = self._pdf_text.extract(source)
            if has_text(document):
                return document
        if suffix in TEXT_SUFFIXES:
            # Docling ne lit pas les .txt : inutile de toute façon pour du texte brut.
            text = path.read_text(encoding="utf-8", errors="replace")
            return ExtractedDocument(
                source=path.name,
                source_type="file",
                file_type=suffix,
                pages=(ExtractedPage(page_number=None, markdown=text),),
            )
        return self._docling.extract(source)
