"""Le choix de la lecture d'un bon de commande : texte brut du PDF, ou Docling."""

from pathlib import Path

import pytest

from app.adapters.extraction.order_document import OrderDocumentExtractor
from app.ports.extraction import ExtractedDocument, ExtractedPage

pytest.importorskip("pypdfium2")

ORDERS = Path(__file__).resolve().parents[1] / "fixtures" / "orders"


class FakeExtractor:
    def __init__(self, text: str) -> None:
        self.text = text
        self.calls: list[str] = []

    def extract(self, source: str | Path) -> ExtractedDocument:
        self.calls.append(Path(source).name)
        return ExtractedDocument(
            source=Path(source).name,
            source_type="file",
            file_type=Path(source).suffix,
            pages=(ExtractedPage(page_number=1, markdown=self.text),),
        )


def test_a_pdf_with_text_is_read_line_by_line_without_docling() -> None:
    docling = FakeExtractor("tableau reconstruit par Docling")

    document = OrderDocumentExtractor(docling).extract(ORDERS / "o01_pdf_correct.pdf")

    assert docling.calls == []
    # Une ligne de commande reste ENTIÈRE, dans l'ordre : référence, désignation, chiffres.
    assert any(
        line.startswith("P006") and "1,85" in line for line in document.markdown.splitlines()
    )


def test_a_scanned_pdf_without_text_goes_to_docling() -> None:
    docling = FakeExtractor("texte reconnu par OCR")
    empty_pdf = FakeExtractor("")  # un scan : aucune couche de texte

    document = OrderDocumentExtractor(docling, pdf_text=empty_pdf).extract("scan.pdf")

    assert docling.calls == ["scan.pdf"]
    assert "OCR" in document.markdown


def test_other_formats_go_to_docling() -> None:
    docling = FakeExtractor("feuille Excel")

    OrderDocumentExtractor(docling).extract(ORDERS / "o03_xlsx.xlsx")

    assert docling.calls == ["o03_xlsx.xlsx"]
