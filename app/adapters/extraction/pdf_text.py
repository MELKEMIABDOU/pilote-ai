"""Texte brut d'un PDF, dans l'ordre de lecture (pypdfium2, déjà installé avec Docling).

Pourquoi, alors qu'on a Docling ? Sur certains PDF (ex. une page web « imprimée en PDF »
par Chrome), Docling reconstruit mal les TABLEAUX : les colonnes se décalent et le prix se
retrouve sous « Qté ». Le texte brut, lui, garde chaque ligne de commande dans l'ordre :
« P001 Coca-Cola 33 cl Boissons Gros 0,82 € 48 39,36 € ». Pour lire une commande, c'est plus
sûr qu'un tableau faux.

Un PDF scanné (une image, sans texte) renvoie un texte vide : il faut alors Docling (OCR).
"""

from __future__ import annotations

from pathlib import Path

from app.domain.errors import ExtractionError, MissingDependencyError
from app.ports.extraction import ExtractedDocument, ExtractedPage


class PdfTextExtractor:
    def extract(self, source: str | Path) -> ExtractedDocument:
        path = Path(source)
        try:
            import pypdfium2 as pdfium
        except ImportError as exc:  # pragma: no cover - installé avec l'extra rag
            raise MissingDependencyError("pypdfium2 manque : uv sync --extra rag") from exc

        try:
            pdf = pdfium.PdfDocument(path)
        except pdfium.PdfiumError as exc:
            raise ExtractionError(f"PDF illisible : {path.name}") from exc
        try:
            pages = tuple(
                ExtractedPage(
                    page_number=number,
                    markdown=_clean(pdf[number - 1].get_textpage().get_text_range()),
                )
                for number in range(1, len(pdf) + 1)
            )
        finally:
            pdf.close()
        return ExtractedDocument(
            source=path.name, source_type="file", file_type=".pdf", pages=pages
        )


def _clean(text: str) -> str:
    # pdfium remplace un tiret de fin de ligne par le caractère U+FFFE : vu sur un vrai bon de
    # commande, « ARC-904 » coupé en fin de ligne était lu « ARC<U+FFFE>904 ». On remet le
    # tiret, et on retire les tirets « conditionnels » invisibles (U+00AD).
    return text.replace(chr(0xFFFE), "-").replace(chr(0xAD), "").strip()


def has_text(document: ExtractedDocument, *, min_chars: int = 50) -> bool:
    """Un PDF « avec du texte » (et pas un scan) : assez de caractères lisibles."""
    return sum(len(page.markdown) for page in document.pages) >= min_chars
