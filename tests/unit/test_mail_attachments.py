"""Pièces jointes d'un mail : photos, signatures, formats non lus, CGV, texte du mail."""

from email.message import EmailMessage
from pathlib import Path

from app.adapters.mail.parsing import MIN_IMAGE_BYTES, parse_mail
from app.application.collect_mail import collect_mail
from app.application.extract_order import ExtractionOutcome
from tests.fixtures.orders import make_order
from tests.unit.test_mail_inbox import setup, write_mail
from tests.unit.test_review_service import outcome_for

BIG_PHOTO = b"\xff\xd8\xff" + b"0" * MIN_IMAGE_BYTES


def mail_with_inline_logo(body: str = "Bonjour, voici la commande.") -> bytes:
    message = EmailMessage()
    message["From"] = "client@example.test"
    message["Message-ID"] = "<logo@example.test>"
    message.set_content(body)
    message.add_alternative(f"<p>{body}</p><img src='cid:logo'>", subtype="html")
    html = message.get_payload()[1]  # type: ignore[index]
    html.add_related(BIG_PHOTO, maintype="image", subtype="png", cid="<logo>", filename="logo.png")
    return message.as_bytes()


def parse(raw: bytes, tmp_path: Path):  # type: ignore[no-untyped-def]
    return parse_mail(raw, work_dir=tmp_path, ref="1", name="mail.eml")


def raw_mail(tmp_path: Path, **options) -> bytes:  # type: ignore[no-untyped-def]
    return write_mail(tmp_path / "raw", "m", **options).read_bytes()


# --- Lecture du mail -------------------------------------------------------------------------


def test_a_photo_of_the_order_is_read(tmp_path: Path) -> None:
    mail = parse(raw_mail(tmp_path, attachments={"bon.jpg": BIG_PHOTO}), tmp_path)

    assert [d.name for d in mail.documents] == ["bon.jpg"]


def test_a_signature_image_in_the_mail_body_is_ignored_silently(tmp_path: Path) -> None:
    mail = parse(mail_with_inline_logo(), tmp_path)

    assert [d.name for d in mail.documents] == ["mail.eml"]  # le texte du mail est lu
    assert mail.skipped == ()  # un logo n'est pas une alerte


def test_legacy_office_and_outlook_files_are_now_read(tmp_path: Path) -> None:
    files = {"bc.xls": b"x", "bc.doc": b"x", "bc.msg": b"x", "bc.csv": b"x"}

    mail = parse(raw_mail(tmp_path, attachments=files), tmp_path)

    assert sorted(d.name for d in mail.documents) == sorted(files)


def test_an_unknown_format_is_reported_not_dropped_silently(tmp_path: Path) -> None:
    mail = parse(raw_mail(tmp_path, attachments={"bc.pdf": b"%PDF", "a.zip": b"PK"}), tmp_path)

    assert [d.name for d in mail.documents] == ["bc.pdf"]
    assert mail.skipped == ("a.zip (format .zip non lu)",)


def test_the_mail_text_goes_with_the_attachment(tmp_path: Path) -> None:
    body = "Bonjour,\nMerci de livrer le 20/12/2026.\n\nLe 3 déc. 2026, ADV a écrit :\n> ancien"

    mail = parse(raw_mail(tmp_path, attachments={"bc.pdf": b"%PDF"}, body=body), tmp_path)

    assert "livrer le 20/12/2026" in mail.note
    assert "ancien" not in mail.note  # l'historique cité n'est pas relu


def test_no_note_when_the_mail_text_is_the_order_itself(tmp_path: Path) -> None:
    mail = parse(raw_mail(tmp_path, body="Commande : 10 x P006 à 1,85 €"), tmp_path)

    assert mail.note == ""


# --- Relevé ----------------------------------------------------------------------------------


class Reader:
    """Faux LLM : « cgv » dans le nom = document sans aucune ligne de produit."""

    def __init__(self) -> None:
        self.notes: list[str] = []

    def __call__(self, path: Path, note: str = "") -> ExtractionOutcome:
        self.notes.append(note)
        order = make_order()
        if "cgv" in path.name:
            order = order.model_copy(update={"lines": ()})
        return outcome_for(order)


def test_terms_and_conditions_next_to_the_order_do_not_become_an_order(tmp_path: Path) -> None:
    inbox, service = setup(tmp_path, Reader())  # type: ignore[arg-type]
    write_mail(tmp_path / "inbox", "m1", attachments={"bc.pdf": b"%PDF", "cgv.pdf": b"%PDF"})

    report = collect_mail(inbox, service)

    assert len(report.orders) == 1
    assert service.get(report.orders[0]).source.startswith("bc.pdf")
    assert any("cgv.pdf" in s and "pas un bon de commande" in s for s in report.skipped)
    alerts = service.get(report.orders[0]).extraction_anomalies
    assert any(a.code == "ATTACHMENT_NOT_READ" and "cgv.pdf" in a.message for a in alerts)


def test_when_nothing_looks_like_an_order_everything_is_kept_for_the_adv(tmp_path: Path) -> None:
    inbox, service = setup(tmp_path, Reader())  # type: ignore[arg-type]
    write_mail(tmp_path / "inbox", "m1", attachments={"cgv-1.pdf": b"%PDF"})

    report = collect_mail(inbox, service)

    assert len(report.orders) == 1  # mieux vaut une fausse commande qu'une vraie perdue


def test_an_unread_attachment_is_shown_on_the_order(tmp_path: Path) -> None:
    inbox, service = setup(tmp_path, Reader())  # type: ignore[arg-type]
    write_mail(tmp_path / "inbox", "m1", attachments={"bc.pdf": b"%PDF", "plan.zip": b"PK"})

    report = collect_mail(inbox, service)

    alerts = service.get(report.orders[0]).extraction_anomalies
    assert any(a.code == "ATTACHMENT_NOT_READ" and "plan.zip" in a.message for a in alerts)
    assert any("plan.zip" in s for s in report.skipped)


def test_the_mail_text_is_given_to_the_reader(tmp_path: Path) -> None:
    reader = Reader()
    inbox, service = setup(tmp_path, reader)  # type: ignore[arg-type]
    write_mail(
        tmp_path / "inbox", "m1", attachments={"bc.pdf": b"%PDF"}, body="Livrer le 20/12/2026 svp."
    )

    collect_mail(inbox, service)

    assert reader.notes == ["Livrer le 20/12/2026 svp."]
