"""Connexion des ADV : pages protégées, mots de passe chiffrés, cookie infalsifiable."""

import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.adapters.erp.fake import FakeERP
from app.adapters.persistence.json_users import JsonUserStore
from app.adapters.persistence.sqlite_reviews import SqliteReviewRepository
from app.application.review_order import ReviewService
from app.config import Settings
from app.domain.errors import CopiloteError
from app.main import create_app
from app.web.auth import COOKIE, LoginLimiter, Sessions
from tests.fixtures.orders import make_order
from tests.unit.test_review_service import outcome_for

PASSWORD = "mot-de-passe-solide"


def app_client(tmp_path: Path) -> TestClient:
    service = ReviewService(
        read=lambda path: outcome_for(make_order()),
        repository=SqliteReviewRepository(tmp_path / "reviews.db"),
        erp=FakeERP(tmp_path / "erp.db"),
    )
    settings = Settings(environment="test", upload_dir=tmp_path / "uploads")
    JsonUserStore(settings.users_path).add("sarah", "Sarah Martin", PASSWORD)
    return TestClient(create_app(settings, review_service=service))


def login(client: TestClient, password: str = PASSWORD) -> None:
    client.post("/connexion", data={"identifiant": "sarah", "mot_de_passe": password})


def test_every_page_needs_a_login(tmp_path: Path) -> None:
    with app_client(tmp_path) as client:
        for method, url in [("GET", "/"), ("GET", "/commandes/x"), ("POST", "/boite")]:
            response = client.request(method, url, follow_redirects=False)
            assert (response.status_code, response.headers["location"]) == (303, "/connexion")
        assert client.get("/health").status_code == 200  # reste publique (supervision)


def test_a_good_password_opens_the_session_and_shows_the_name(tmp_path: Path) -> None:
    with app_client(tmp_path) as client:
        login(client)

        page = client.get("/").text

        assert "Sarah Martin" in page
        assert "Se déconnecter" in page


def test_a_wrong_password_is_refused_without_saying_why(tmp_path: Path) -> None:
    with app_client(tmp_path) as client:
        login(client, password="faux-mot-de-passe")

        response = client.get("/", follow_redirects=False)

        assert response.status_code == 303
        page = client.post("/connexion", data={"identifiant": "personne", "mot_de_passe": "x"}).text
        assert "identifiant ou mot de passe incorrect" in page


def test_logout_closes_the_session(tmp_path: Path) -> None:
    with app_client(tmp_path) as client:
        login(client)

        client.post("/deconnexion")

        assert client.get("/", follow_redirects=False).status_code == 303


def test_passwords_are_never_stored_in_clear(tmp_path: Path) -> None:
    store = JsonUserStore(tmp_path / "users.json")
    store.add("sarah", "Sarah Martin", PASSWORD)

    content = (tmp_path / "users.json").read_text(encoding="utf-8")

    assert PASSWORD not in content
    assert "scrypt$" in content
    assert store.authenticate("SARAH", PASSWORD) is not None  # identifiant sans casse
    assert store.authenticate("sarah", "presque-le-bon") is None


@pytest.mark.parametrize(
    ("username", "password", "message"),
    [("Sarah Martin", PASSWORD, "identifiant"), ("sarah", "court", "trop court")],
)
def test_weak_accounts_are_refused(
    tmp_path: Path, username: str, password: str, message: str
) -> None:
    with pytest.raises(CopiloteError, match=message):
        JsonUserStore(tmp_path / "users.json").add(username, "Sarah", password)


def test_a_session_cookie_cannot_be_forged_or_reused_after_expiry() -> None:
    sessions = Sessions(b"cle-secrete" * 3, hours=1)
    cookie = sessions.create("sarah")
    username, expires, signature = cookie.split("|")

    assert sessions.read(cookie) == "sarah"
    assert sessions.read(f"admin|{expires}|{signature}") is None  # autre nom : signature fausse
    assert sessions.read(f"{username}|9999999999|{signature}") is None  # expiration modifiée
    assert Sessions(b"autre-cle" * 3).read(cookie) is None  # autre clé
    expired = Sessions(b"cle-secrete" * 3, hours=-1).create("sarah")
    assert sessions.read(expired) is None
    assert sessions.read(None) is None
    assert time.time() < int(expires)


def test_the_cookie_is_http_only(tmp_path: Path) -> None:
    with app_client(tmp_path) as client:
        response = client.post(
            "/connexion",
            data={"identifiant": "sarah", "mot_de_passe": PASSWORD},
            follow_redirects=False,
        )

        header = response.headers["set-cookie"].lower()
        assert COOKIE in header
        assert "httponly" in header
        assert "samesite=lax" in header


class FakeClock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_five_failures_block_the_login_for_fifteen_minutes() -> None:
    # Audit S2 : avant, aucun frein à l'essai de mots de passe.
    clock = FakeClock()
    limiter = LoginLimiter(max_failures=5, window_seconds=900, clock=clock)
    for _ in range(5):
        assert limiter.wait_seconds("sarah|1.2.3.4") == 0
        limiter.failure("sarah|1.2.3.4")

    assert limiter.wait_seconds("sarah|1.2.3.4") > 0  # bloqué
    assert limiter.wait_seconds("karim|1.2.3.4") == 0  # les autres comptes ne sont pas gênés
    clock.now += 901
    assert limiter.wait_seconds("sarah|1.2.3.4") == 0  # débloqué après 15 min


def test_a_successful_login_resets_the_counter() -> None:
    limiter = LoginLimiter(max_failures=2, clock=FakeClock())
    limiter.failure("sarah|ip")

    limiter.success("sarah|ip")
    limiter.failure("sarah|ip")

    assert limiter.wait_seconds("sarah|ip") == 0


def test_the_login_page_blocks_after_five_wrong_passwords(tmp_path: Path) -> None:
    with app_client(tmp_path) as client:
        for _ in range(5):
            login(client, password="faux-mot-de-passe")

        page = client.post(
            "/connexion", data={"identifiant": "sarah", "mot_de_passe": PASSWORD}
        ).text

        assert "trop d’essais" in page  # même le BON mot de passe est refusé pendant 15 min
        assert client.get("/", follow_redirects=False).status_code == 303
