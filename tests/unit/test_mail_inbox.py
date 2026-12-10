"""Boîte mail (dossier de .eml) : pièces jointes, texte du mail, pas de doublon, erreurs."""

from email.message import EmailMessage
from pathlib import Path

import pytest

from app.adapters.erp.fake import FakeERP
from app.adapters.mail.folder import FolderInbox
from app.adapters.persistence.sqlite_reviews import SqliteReviewRepository
from app.application.collect_mail import MailAttempts, collect_mail, is_order_mail
from app.application.extract_order import ExtractionOutcome
from app.application.review_order import ReviewService
from app.domain.errors import ExtractionError, LLMError
from app.ports.inbox import IncomingMail
from tests.fixtures.orders import make_order
from tests.unit.test_review_service import outcome_for


def write_mail(
    folder: Path, name: str, *, attachments: dict[str, bytes] | None = None, body: str = ""
) -> Path:
    message = EmailMessage()
    message["From"] = "Épicerie Martin <commandes@example.test>"
    message["Subject"] = f"Commande {name}"
    message["Message-ID"] = f"<{name}@example.test>"
    message.set_content(body or "Bonjour, ci-joint notre commande.")
    for filename, content in (attachments or {}).items():
        message.add_attachment(
            content, maintype="application", subtype="octet-stream", filename=filename
        )
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{name}.eml"
    path.write_bytes(message.as_bytes())
    return path


class Reader:
    """Faux lecteur : retient les fichiers lus (sans LLM)."""

    def __init__(self, error: Exception | None = None) -> None:
        self.read: list[str] = []
        self.error = error

    def __call__(self, path: Path, note: str = "") -> ExtractionOutcome:
        if self.error:
            raise self.error
        self.read.append(path.name)
        return outcome_for(make_order())


def setup(tmp_path: Path, reader: Reader) -> tuple[FolderInbox, ReviewService]:
    inbox = FolderInbox(tmp_path / "inbox", tmp_path / "work")
    service = ReviewService(
        read=reader,
        repository=SqliteReviewRepository(tmp_path / "reviews.db"),
        erp=FakeERP(tmp_path / "erp.db"),
    )
    return inbox, service


def test_each_order_attachment_becomes_an_order(tmp_path: Path) -> None:
    reader = Reader()
    inbox, service = setup(tmp_path, reader)
    write_mail(
        tmp_path / "inbox",
        "m1",
        attachments={"bc-1.pdf": b"%PDF", "bc-2.xlsx": b"PK", "logo.png": b"\x89PNG"},
    )

    report = collect_mail(inbox, service)

    assert len(report.orders) == 2  # le logo est ignoré
    assert sorted(reader.read) == ["bc-1.pdf", "bc-2.xlsx"]
    assert "mail de Épicerie Martin" in service.get(report.orders[0]).source
    assert (tmp_path / "inbox" / "traités" / "m1.eml").is_file()  # rangé après traitement


def test_a_mail_without_attachment_is_read_as_the_order_itself(tmp_path: Path) -> None:
    reader = Reader()
    inbox, service = setup(tmp_path, reader)
    write_mail(tmp_path / "inbox", "m2", body="30 sacs de Riz 1 kg (réf. P006) à 1,85 € HT")

    report = collect_mail(inbox, service)

    assert len(report.orders) == 1
    assert reader.read == ["m2.eml"]


def test_the_same_mail_received_twice_gives_one_order(tmp_path: Path) -> None:
    reader = Reader()
    inbox, service = setup(tmp_path, reader)
    write_mail(tmp_path / "inbox", "m3", attachments={"bc.pdf": b"%PDF"})
    first = collect_mail(inbox, service)

    # Le même mail est déposé une 2ᵉ fois (même Message-ID).
    write_mail(tmp_path / "inbox", "m3", attachments={"bc.pdf": b"%PDF"})
    second = collect_mail(inbox, service)

    assert first.orders == second.orders
    assert len(service.all()) == 1
    assert reader.read == ["bc.pdf"]  # le LLM n'a lu le document qu'une fois


def test_when_ollama_is_down_the_mail_stays_in_the_inbox(tmp_path: Path) -> None:
    inbox, service = setup(tmp_path, Reader(LLMError("Ollama ne répond pas")))
    write_mail(tmp_path / "inbox", "m4", attachments={"bc.pdf": b"%PDF"})

    report = collect_mail(inbox, service)

    assert report.orders == []
    assert "sera réessayé" in report.failed[0]
    assert (tmp_path / "inbox" / "m4.eml").is_file()  # toujours là pour le prochain relevé


def test_an_unreadable_document_puts_the_mail_aside_with_the_reason(tmp_path: Path) -> None:
    inbox, service = setup(tmp_path, Reader(ExtractionError("PDF illisible")))
    write_mail(tmp_path / "inbox", "m5", attachments={"bc.pdf": b"pas un pdf"})

    report = collect_mail(inbox, service)

    assert len(report.failed) == 1
    reason = (tmp_path / "inbox" / "erreurs" / "m5.txt").read_text(encoding="utf-8")
    assert "PDF illisible" in reason


def test_a_path_in_an_attachment_name_cannot_escape_the_work_folder(tmp_path: Path) -> None:
    reader = Reader()
    inbox, service = setup(tmp_path, reader)
    write_mail(tmp_path / "inbox", "m6", attachments={"../../pirate.pdf": b"%PDF"})

    collect_mail(inbox, service)

    assert reader.read == ["pirate.pdf"]
    assert not (tmp_path / "pirate.pdf").exists()


def mail_from(sender: str) -> IncomingMail:
    return IncomingMail(key="k", sender=sender, subject="s", documents=())


@pytest.mark.parametrize(
    "sender",
    [
        "Google <no-reply@accounts.google.com>",
        "noreply@exemple.test",
        "Mail Delivery Subsystem <mailer-daemon@googlemail.com>",
        "Notifications <notification@facebookmail.com>",
        "Google Workspace <workspace-noreply@google.com>",
    ],
)
def test_automated_mails_are_never_orders(sender: str) -> None:
    assert not is_order_mail(mail_from(sender))


def test_a_customer_mail_is_an_order() -> None:
    assert is_order_mail(mail_from("Épicerie Martin <commandes@epicerie-martin.fr>"))


def test_only_allowed_senders_when_the_list_is_set() -> None:
    allowed = ("achats@epicerie.fr", "@client.fr")

    assert is_order_mail(mail_from("achats@epicerie.fr"), allowed)
    assert is_order_mail(mail_from("Paul <paul@client.fr>"), allowed)
    assert not is_order_mail(mail_from("inconnu@autre.fr"), allowed)


def test_ignored_mails_stay_in_the_inbox_and_are_not_read(tmp_path: Path) -> None:
    reader = Reader()
    inbox, service = setup(tmp_path, reader)
    google = write_mail(tmp_path / "inbox", "g1", attachments={"x.pdf": b"%PDF"})
    google.write_bytes(
        google.read_bytes().replace(b"commandes@example.test", b"no-reply@accounts.google.com")
    )

    report = collect_mail(inbox, service)

    assert report.ignored == 1
    assert reader.read == []  # le LLM n'a rien lu
    assert google.is_file()  # toujours dans la boîte
    assert "1 mail(s) ignoré(s)" in report.summary


def test_a_mail_is_given_up_after_three_llm_failures(tmp_path: Path) -> None:
    # Audit E4 : avant, un mail en échec était relu par le LLM à chaque relevé, sans fin.
    inbox, service = setup(tmp_path, Reader(LLMError("Ollama n'a pas répondu à temps")))
    write_mail(tmp_path / "inbox", "m9", attachments={"bc.pdf": b"%PDF"})
    attempts = MailAttempts(tmp_path / "attempts.json")

    first = collect_mail(inbox, service, attempts=attempts)
    second = collect_mail(inbox, service, attempts=attempts)
    assert "essai 1/3" in first.failed[0]
    assert "essai 2/3" in second.failed[0]
    assert (tmp_path / "inbox" / "m9.eml").is_file()  # encore dans la boîte

    third = collect_mail(inbox, service, attempts=attempts)

    assert "après 3 essais" in third.failed[0]
    reason = (tmp_path / "inbox" / "erreurs" / "m9.txt").read_text(encoding="utf-8")
    assert "après 3 essais" in reason
    assert collect_mail(inbox, service, attempts=attempts).failed == []  # plus relu


def test_the_attempt_count_survives_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "attempts.json"
    MailAttempts(path).failed("<m@x>")

    assert MailAttempts(path).failed("<m@x>") == 2
