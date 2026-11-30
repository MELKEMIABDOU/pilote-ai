"""Envoyer la réponse au client (faux serveur SMTP : aucun vrai mail n'est envoyé)."""

import smtplib
from email.message import EmailMessage
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.adapters.erp.fake import FakeERP
from app.adapters.mail.folder import FolderInbox
from app.adapters.mail.smtp import MailSendError, SmtpMailSender
from app.adapters.persistence.json_users import JsonUserStore
from app.adapters.persistence.sqlite_reviews import SqliteReviewRepository
from app.application.assistant import ReplyAssistant
from app.application.collect_mail import collect_mail
from app.application.review_order import ReviewService
from app.config import Settings
from app.domain.errors import ReviewError
from app.main import create_app
from tests.fixtures.orders import make_order
from tests.unit.test_assistant import ScriptedLLM, step
from tests.unit.test_mail_inbox import write_mail
from tests.unit.test_review_service import outcome_for

# Total HT faux (250,00 au lieu de 244,00) : la commande est « à corriger ».
TO_FIX = make_order(total_ht="250.00", total_ttc=None)


class FakeSmtp:
    def __init__(self, *, fail: Exception | None = None) -> None:
        self.sent: list[EmailMessage] = []
        self.logins: list[tuple[str, str]] = []
        self.fail = fail

    def __enter__(self) -> "FakeSmtp":
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def login(self, user: str, password: str) -> None:
        self.logins.append((user, password))

    def send_message(self, message: EmailMessage) -> None:
        if self.fail:
            raise self.fail
        self.sent.append(message)


def sender_with(smtp: FakeSmtp) -> SmtpMailSender:
    return SmtpMailSender(
        host="smtp.gmail.com",
        user="tastadv@gmail.com",
        password="app-password",
        connect=lambda host, port: smtp,  # type: ignore[arg-type,return-value]
    )


def service_with(tmp_path: Path, smtp: FakeSmtp) -> ReviewService:
    llm = ScriptedLLM(
        *[step("voir_commande"), step("rediger", subject="Objet", message="Texte")] * 3
    )
    return ReviewService(
        read=lambda path: outcome_for(TO_FIX),
        repository=SqliteReviewRepository(tmp_path / "reviews.db"),
        erp=FakeERP(tmp_path / "erp.db"),
        assistant=ReplyAssistant(llm),
        mail_sender=sender_with(smtp),
    )


def order_from_a_mail(tmp_path: Path, service: ReviewService) -> str:
    write_mail(tmp_path / "inbox", "cmd1", body="20 Riz 1 kg (réf. P006) à 1,85 €")
    report = collect_mail(FolderInbox(tmp_path / "inbox", tmp_path / "work"), service)
    review_id = report.orders[0]
    review = service.get(review_id)
    return service.prepare_reply(review_id, by="adv", version=review.version).id


def test_the_reply_goes_to_the_customer_in_the_same_thread(tmp_path: Path) -> None:
    smtp = FakeSmtp()
    service = service_with(tmp_path, smtp)
    review_id = order_from_a_mail(tmp_path, service)
    review = service.get(review_id)
    assert review.customer_email == "commandes@example.test"  # l'expéditeur de la commande

    sent = service.send_reply(
        review_id,
        to=review.customer_email,
        subject="Votre commande",
        body="Bonjour, texte relu par l'ADV.",
        by="Sarah Martin",
        version=review.version,
    )

    [mail] = smtp.sent
    assert mail["To"] == "commandes@example.test"
    assert mail["From"] == "tastadv@gmail.com"
    assert mail["In-Reply-To"] == "<cmd1@example.test>"  # même fil que la commande
    assert "texte relu par l'ADV" in mail.get_content()
    assert sent.reply is not None
    assert sent.reply.sent_to == "commandes@example.test"
    assert sent.events[-1].action == "réponse envoyée"
    assert sent.events[-1].by == "Sarah Martin"


def test_a_reply_cannot_be_sent_twice(tmp_path: Path) -> None:
    smtp = FakeSmtp()
    service = service_with(tmp_path, smtp)
    review_id = order_from_a_mail(tmp_path, service)
    review = service.get(review_id)
    sent = service.send_reply(
        review_id, to="a@b.fr", subject="o", body="m", by="adv", version=review.version
    )

    with pytest.raises(ReviewError, match="déjà envoyée"):
        service.send_reply(
            review_id, to="a@b.fr", subject="o", body="m", by="adv", version=sent.version
        )
    assert len(smtp.sent) == 1


def test_a_failed_send_keeps_the_draft(tmp_path: Path) -> None:
    smtp = FakeSmtp(fail=smtplib.SMTPServerDisconnected("coupure"))
    service = service_with(tmp_path, smtp)
    review_id = order_from_a_mail(tmp_path, service)
    review = service.get(review_id)

    with pytest.raises(MailSendError):
        service.send_reply(
            review_id, to="a@b.fr", subject="o", body="m", by="adv", version=review.version
        )

    after = service.get(review_id)
    assert after.reply is not None
    assert after.reply.sent_to is None


@pytest.mark.parametrize("address", ["", "pas-une-adresse", "a@b"])
def test_an_invalid_address_is_refused(tmp_path: Path, address: str) -> None:
    service = service_with(tmp_path, FakeSmtp())
    review_id = order_from_a_mail(tmp_path, service)
    review = service.get(review_id)

    with pytest.raises(ReviewError, match="adresse"):
        service.send_reply(
            review_id, to=address, subject="o", body="m", by="adv", version=review.version
        )


def test_a_wrong_gmail_password_gives_a_clear_message() -> None:
    smtp = FakeSmtp(fail=smtplib.SMTPAuthenticationError(535, b"bad credentials"))

    with pytest.raises(MailSendError, match="mot de passe d'application"):
        sender_with(smtp).send(to="a@b.fr", subject="o", body="m")


def test_the_page_shows_the_send_button_with_the_customer_address(tmp_path: Path) -> None:
    smtp = FakeSmtp()
    service = service_with(tmp_path, smtp)
    review_id = order_from_a_mail(tmp_path, service)
    settings = Settings(environment="test", upload_dir=tmp_path / "uploads")
    JsonUserStore(settings.users_path).add("sarah", "Sarah Martin", "mot-de-passe-solide")
    with TestClient(create_app(settings, review_service=service)) as client:
        client.post(
            "/connexion", data={"identifiant": "sarah", "mot_de_passe": "mot-de-passe-solide"}
        )
        page = client.get(f"/commandes/{review_id}").text
        assert "Envoyer au client" in page
        assert 'value="commandes@example.test"' in page
        version = page.split('name="version" value="')[1].split('"')[0]

        page = client.post(
            f"/commandes/{review_id}/envoyer",
            data={
                "destinataire": "commandes@example.test",
                "objet": "Votre commande",
                "message": "Bonjour",
                "version": version,
            },
        ).text

        assert "Envoyée à <strong>commandes@example.test</strong>" in page
        assert len(smtp.sent) == 1
