"""Le choix de la lecture d'un bon de commande : texte brut du PDF, ou Docling."""

from pathlib import Path

from app.adapters.extraction.order_document import OrderDocumentExtractor
from app.adapters.extraction.pdf_text import _clean
from app.ports.extraction import ExtractedDocument, ExtractedPage

# pypdfium2 est une dépendance principale : ces tests tournent aussi en CI (audit T1).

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


def test_a_hyphen_cut_at_the_end_of_a_line_is_restored() -> None:
    assert _clean("ARC" + chr(0xFFFE) + "904 Bloc de glace") == "ARC-904 Bloc de glace"
    assert _clean("dé" + chr(0xAD) + "gustation") == "dégustation"


def test_a_text_file_is_read_as_is_without_docling(tmp_path: Path) -> None:
    docling = FakeExtractor("ne doit pas servir")
    order = tmp_path / "commande.txt"
    order.write_text("Commande : 10 x P006 à 1,85 €", encoding="utf-8")

    document = OrderDocumentExtractor(docling).extract(order)

    assert docling.calls == []
    assert "P006" in document.markdown
