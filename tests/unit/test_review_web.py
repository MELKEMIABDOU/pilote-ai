"""La page ADV de bout en bout, sans Ollama : faux LLM, bases SQLite temporaires."""

import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.adapters.erp.fake import FakeERP
from app.adapters.persistence.json_users import JsonUserStore
from app.adapters.persistence.sqlite_reviews import SqliteReviewRepository
from app.application.review_order import ReviewService
from app.config import Settings
from app.main import create_app
from tests.fixtures.orders import make_line, make_order
from tests.unit.test_mail_inbox import write_mail
from tests.unit.test_review_service import outcome_for

# Le café est faux sur le document : 50 × 4,20 = 210,00 et non 215,00.
WRONG = make_order(
    make_line(1),
    make_line(
        2,
        product_code="P004",
        description="Café 250 g",
        quantity="50",
        unit_price="4.20",
        line_total="215.00",
    ),
    total_ht="400.00",
    total_ttc=None,
)


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    service = ReviewService(
        read=lambda path, note="": outcome_for(WRONG),
        repository=SqliteReviewRepository(tmp_path / "reviews.db"),
        erp=FakeERP(tmp_path / "erp.db"),
    )
    settings = Settings(
        environment="test",
        upload_dir=tmp_path / "uploads",
        inbox_dir=tmp_path / "inbox",
        adv_user="nouha",
    )
    JsonUserStore(settings.users_path).add("nouha", "nouha", "mot-de-passe-solide")
    with TestClient(create_app(settings, review_service=service)) as test_client:
        test_client.post(
            "/connexion", data={"identifiant": "nouha", "mot_de_passe": "mot-de-passe-solide"}
        )
        yield test_client


def upload(client: TestClient, name: str = "commande.pdf") -> str:
    response = client.post("/commandes", files={"document": (name, b"%PDF-1.4 fictif")})
    assert response.status_code == 200, response.text  # TestClient suit la redirection
    return str(response.url).rsplit("/", 1)[-1]


def version_of(page: str) -> str:
    match = re.search(r'name="version" value="(\d+)"', page)
    assert match
    return match.group(1)


def test_the_home_page_lists_the_received_orders(client: TestClient) -> None:
    upload(client)

    page = client.get("/").text

    assert "commande.pdf" in page
    assert "à corriger" in page


def test_the_adv_corrects_then_validates_and_the_order_reaches_the_erp(
    client: TestClient,
) -> None:
    review_id = upload(client)
    page = client.get(f"/commandes/{review_id}").text
    assert "total incohérent" in page
    assert re.search(r"<button type=\"submit\"\s+disabled", page)  # « Valider » désactivé

    page = client.post(
        f"/commandes/{review_id}/corriger",
        data={
            "version": version_of(page),
            "f:lines[2].line_total": "210,00",
            "f:total_ht": "395,00",
        },
    ).text
    assert "prête" in page

    page = client.post(f"/commandes/{review_id}/valider", data={"version": version_of(page)}).text

    assert "ERP-000001" in page
    assert "envoyée" in page
    assert "nouha" in page  # le journal dit qui a validé


def test_validating_an_order_with_anomalies_shows_an_error(client: TestClient) -> None:
    review_id = upload(client)
    page = client.get(f"/commandes/{review_id}").text

    page = client.post(f"/commandes/{review_id}/valider", data={"version": version_of(page)}).text

    assert "impossible de valider" in page


def test_an_unsupported_file_is_refused(client: TestClient) -> None:
    page = client.post("/commandes", files={"document": ("virus.exe", b"MZ")}).text

    assert "format .exe non accepté" in page


def test_the_inbox_button_turns_mails_into_orders(client: TestClient, tmp_path: Path) -> None:
    write_mail(tmp_path / "inbox", "web1", attachments={"bc.pdf": b"%PDF"})

    page = client.post("/boite").text

    assert "1 commande(s) reçue(s) par mail" in page
    assert "bc.pdf — mail de" in page


def test_the_delete_button_removes_the_order_from_the_list(client: TestClient) -> None:
    review_id = upload(client)
    page = client.get(f"/commandes/{review_id}").text
    assert "Supprimer cette commande" in page

    page = client.post(f"/commandes/{review_id}/supprimer", data={"version": version_of(page)}).text

    assert "Commande supprimée : commande.pdf" in page
    assert f"/commandes/{review_id}" not in page
