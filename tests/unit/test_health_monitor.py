"""Santé : une panne se voit (bandeau, page, /health) et l'ADV est prévenu par mail."""

from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app.adapters.erp.fake import FakeERP
from app.adapters.llm.ollama import OllamaLLM
from app.adapters.persistence.json_users import JsonUserStore
from app.adapters.persistence.sqlite_reviews import SqliteReviewRepository
from app.application.collect_mail import CollectReport, collect_mail
from app.application.dashboard import corrected_fields
from app.application.health import Alerter, HealthMonitor
from app.application.review_order import ReviewService
from app.config import Settings
from app.domain.errors import CopiloteError, LLMError
from app.main import create_app
from app.ports.llm import LlmStatus
from tests.fixtures.orders import make_order
from tests.unit.test_mail_inbox import Reader, setup, write_mail
from tests.unit.test_review_service import Setup, outcome_for

START = datetime(2026, 12, 10, 9, 0, tzinfo=UTC)
UP = LlmStatus(model="qwen3:8b", reachable=True, model_available=True)
DOWN = LlmStatus(model="qwen3:8b", reachable=False, model_available=False)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, minutes: int) -> None:
        self.now += timedelta(minutes=minutes)


def monitor(poll_minutes: int = 0) -> tuple[HealthMonitor, Clock]:
    clock = Clock()
    return HealthMonitor(poll_minutes=poll_minutes, clock=clock), clock


def codes(health: HealthMonitor) -> list[str]:
    return [problem.code for problem in health.snapshot().problems]


# --- Ce qui est détecté ----------------------------------------------------------------------


def test_everything_fine_means_no_problem() -> None:
    health, _ = monitor()
    health.record_llm(UP)
    health.record(CollectReport())

    assert health.snapshot().ok


def test_the_ai_not_answering_is_a_problem_until_it_answers_again() -> None:
    health, _ = monitor()

    health.record_llm(DOWN)
    assert codes(health) == ["llm_down"]
    assert "ne répond pas" in health.snapshot().problems[0].message

    health.record_llm(UP)
    assert codes(health) == []


def test_a_missing_model_tells_how_to_install_it() -> None:
    health, _ = monitor()
    health.record_llm(LlmStatus(model="qwen3:8b", reachable=True, model_available=False))

    assert "ollama pull qwen3:8b" in health.snapshot().problems[0].message


def test_an_unreachable_mailbox_is_shown_with_its_start_time() -> None:
    health, clock = monitor()
    health.record(CollectReport(inbox_error="mot de passe refusé"))
    clock.advance(30)
    health.record(CollectReport(inbox_error="mot de passe refusé"))

    [problem] = health.snapshot().problems
    assert problem.code == "inbox_down"
    assert problem.since == START  # depuis la PREMIÈRE erreur
    assert "mot de passe refusé" in problem.message

    health.record(CollectReport())
    assert codes(health) == []


def test_a_collection_running_for_too_long_is_probably_stuck() -> None:
    health, clock = monitor()

    def slow_collect() -> CollectReport:
        clock.advance(20)
        assert codes(health) == ["collect_stuck"]  # vu PENDANT le relevé
        return CollectReport()

    health.run_collect(slow_collect)
    assert codes(health) == []


def test_no_successful_collection_for_a_long_time_is_a_problem() -> None:
    health, clock = monitor(poll_minutes=5)
    health.record(CollectReport())
    clock.advance(19)
    assert codes(health) == []

    clock.advance(2)  # 3 × 5 min + 5 min de marge dépassés
    assert codes(health) == ["collect_late"]


def test_a_busy_collection_is_not_counted() -> None:
    health, _ = monitor()
    health.record(CollectReport(inbox_error="panne"))
    health.record(CollectReport(busy=True))

    assert codes(health) == ["inbox_down"]


def test_reading_times_and_mails_to_retry_come_from_the_collection(tmp_path: Path) -> None:
    inbox, service = setup(tmp_path, Reader())
    write_mail(tmp_path / "inbox", "m1", attachments={"bc.pdf": b"%PDF"})
    health, _ = monitor()

    report = health.run_collect(lambda: collect_mail(inbox, service))

    assert report.read_seconds == [0.1]
    assert health.snapshot().average_read_seconds == 0.1

    inbox, service = setup(tmp_path / "b", Reader(error=LLMError("Ollama ne répond pas")))
    write_mail(tmp_path / "b" / "inbox", "m2", attachments={"bc.pdf": b"%PDF"})
    health.run_collect(lambda: collect_mail(inbox, service))
    assert health.snapshot().mails_waiting_retry == 1


# --- Alertes par mail ------------------------------------------------------------------------


class Sender:
    sender_address = "commandes@example.test"

    def __init__(self, fail: bool = False) -> None:
        self.sent: list[tuple[str, str]] = []
        self.fail = fail

    def send(self, *, to: str, subject: str, body: str, in_reply_to: str | None = None) -> None:
        if self.fail:
            raise CopiloteError("SMTP injoignable")
        self.sent.append((to, subject))


def test_an_alert_is_sent_once_after_ten_minutes_then_a_resolved_mail() -> None:
    health, clock = monitor()
    sender = Sender()
    alerter = Alerter(sender, "adv@example.test")
    health.record_llm(DOWN)

    clock.advance(5)
    assert alerter.check(health.snapshot()) == []  # pas encore : panne courte
    clock.advance(6)
    assert alerter.check(health.snapshot()) == ["llm_down"]
    clock.advance(10)
    assert alerter.check(health.snapshot()) == []  # une seule alerte par panne

    health.record_llm(UP)
    assert alerter.check(health.snapshot()) == ["llm_down:résolu"]
    assert [subject.split(" : ")[0] for _, subject in sender.sent] == [
        "[Copilote ADV] Problème",
        "[Copilote ADV] Résolu",
    ]
    assert {to for to, _ in sender.sent} == {"adv@example.test"}


def test_no_alert_without_an_address_or_a_mailbox() -> None:
    health, clock = monitor()
    health.record_llm(DOWN)
    clock.advance(60)

    assert Alerter(Sender(), None).check(health.snapshot()) == []
    assert Alerter(None, "adv@example.test").check(health.snapshot()) == []


def test_an_alert_that_could_not_be_sent_is_tried_again() -> None:
    health, clock = monitor()
    sender = Sender(fail=True)
    alerter = Alerter(sender, "adv@example.test")
    health.record_llm(DOWN)
    clock.advance(11)

    assert alerter.check(health.snapshot()) == []
    sender.fail = False
    assert alerter.check(health.snapshot()) == ["llm_down"]


# --- Ollama ------------------------------------------------------------------------------------


def test_ollama_status_says_if_the_model_is_installed_and_loaded() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{"name": "qwen3:8b"}]})
        return httpx.Response(200, json={"models": [{"name": "qwen3:8b"}]})

    status = OllamaLLM("qwen3:8b", transport=httpx.MockTransport(handler)).status()

    assert status == LlmStatus("qwen3:8b", True, True, ("qwen3:8b",))


def test_ollama_stopped_is_reported_not_raised() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refusé")

    status = OllamaLLM("qwen3:8b", transport=httpx.MockTransport(handler)).status()

    assert not status.reachable


# --- Dans la page --------------------------------------------------------------------------------


def test_a_problem_is_shown_in_red_on_every_page_and_in_health(tmp_path: Path) -> None:
    service = ReviewService(
        read=lambda path, note="": outcome_for(make_order()),
        repository=SqliteReviewRepository(tmp_path / "reviews.db"),
        erp=FakeERP(tmp_path / "erp.db"),
    )
    settings = Settings(
        environment="test",
        upload_dir=tmp_path / "uploads",
        inbox_dir=tmp_path / "inbox",
        users_path=tmp_path / "users.json",
        session_secret_path=tmp_path / "secret",
        health_check_seconds=3600,
    )
    JsonUserStore(settings.users_path).add("nouha", "nouha", "mot-de-passe-solide")
    app = create_app(settings, review_service=service, llm_probe=lambda: DOWN)
    with TestClient(app) as client:
        assert client.get("/health").status_code in {200, 503}  # avant ou après la 1re sonde
        app.state.health.record_llm(DOWN)  # sans attendre la boucle
        client.post(
            "/connexion", data={"identifiant": "nouha", "mot_de_passe": "mot-de-passe-solide"}
        )

        home = client.get("/").text
        health_page = client.get("/sante").text
        status = client.get("/health")

    assert "ne répond pas" in home
    assert "ne répond pas" in health_page
    assert status.status_code == 503
    assert status.json() == {"status": "degraded", "problems": ["llm_down"]}


# --- Tableau de bord -----------------------------------------------------------------------------


def test_corrected_fields_count_each_order_once_per_field(tmp_path: Path) -> None:
    review = Setup(tmp_path).service.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")
    at = datetime(2026, 12, 10, tzinfo=UTC)
    review = review.correct("lines[1].quantity", "12", by="adv", at=at)
    review = review.correct("lines[2].quantity", "13", by="adv", at=at)
    other = Setup(tmp_path / "b").service.receive(tmp_path / "d.pdf", source="d.pdf", by="adv")

    assert corrected_fields([review, other]) == [("quantité", 1, 0.5)]
