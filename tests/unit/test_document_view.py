"""Le document original affiché à côté de la lecture du copilote."""

from pathlib import Path

from fastapi.testclient import TestClient

from app.web.document_view import read_mail, safe_document
from tests.unit.test_mail_inbox import write_mail
from tests.unit.test_review_web import client, upload  # noqa: F401  (fixture pytest)


def test_the_uploaded_pdf_is_shown_next_to_the_reading(client: TestClient) -> None:  # noqa: F811
    review_id = upload(client)

    page = client.get(f"/commandes/{review_id}").text
    document = client.get(f"/commandes/{review_id}/document")

    assert "Document reçu" in page
    assert f'src="/commandes/{review_id}/document"' in page
    assert document.status_code == 200
    assert document.headers["content-type"] == "application/pdf"
    assert document.headers["content-disposition"].startswith("inline")
    assert document.content == b"%PDF-1.4 fictif"


def test_a_mail_is_shown_with_sender_subject_and_text(tmp_path: Path) -> None:
    path = write_mail(
        tmp_path, "m1", body="30 sacs de Riz 1 kg (réf. P006)", attachments={"bc.pdf": b"%PDF"}
    )

    mail = read_mail(path)

    assert "Épicerie Martin" in mail.sender
    assert mail.subject == "Commande m1"
    assert "30 sacs de Riz" in mail.body
    assert mail.attachments == ("bc.pdf",)


def test_only_files_of_the_received_documents_folder_are_served(tmp_path: Path) -> None:
    root = tmp_path / "uploads"
    root.mkdir()
    inside = root / "a.pdf"
    inside.write_bytes(b"%PDF")
    outside = tmp_path / "secret.txt"
    outside.write_text("mot de passe", encoding="utf-8")

    assert safe_document(str(inside), root) == inside.resolve()
    assert safe_document(str(outside), root) is None  # hors du dossier : refusé
    assert safe_document(str(root / ".." / "secret.txt"), root) is None
    assert safe_document(None, root) is None
