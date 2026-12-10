"""Boîte Gmail (IMAP) testée avec un FAUX serveur : ni internet, ni mot de passe."""

import imaplib
import threading
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from app.adapters.mail.folder import FolderInbox
from app.adapters.mail.imap import DONE_FOLDER, ImapInbox, MailboxError
from app.application import collect_mail as collect_module
from app.config import Settings
from app.domain.errors import CopiloteError
from app.review_container import build_inbox
from tests.unit.test_mail_inbox import Reader, setup, write_mail


class FakeImap:
    """Ce que le code utilise d'``imaplib.IMAP4``, avec des mails en mémoire."""

    def __init__(self, mails: dict[str, bytes], *, password: str = "app-password") -> None:
        self.mails = mails
        self.password = password
        self.folders: dict[str, list[str]] = {}
        self.logged_out = False

    def login(self, user: str, password: str) -> tuple[str, list[bytes]]:
        if password != self.password:
            raise imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Invalid credentials")
        return "OK", [b"logged in"]

    def select(self, folder: str) -> tuple[str, list[bytes]]:
        return "OK", [str(len(self.mails)).encode()]

    def create(self, folder: str) -> tuple[str, list[bytes]]:
        self.folders.setdefault(folder, [])
        return "OK", [b""]

    def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
        if command == "SEARCH":
            labelled = {uid for uids in self.folders.values() for uid in uids}
            if args and args[0] == "X-GM-RAW":  # recherche Gmail : sans nos libellés
                return "OK", [" ".join(u for u in self.mails if u not in labelled).encode()]
            return "OK", [" ".join(self.mails).encode()]
        if command == "FETCH":
            uid = args[0]
            return "OK", [(f"{uid} (UID {uid} RFC822 {{1}}".encode(), self.mails[uid]), b")"]
        if command == "COPY":  # Gmail : ajoute un libellé, le mail reste dans la boîte
            uid, folder = args
            self.folders[folder].append(uid)
            return "OK", [b""]
        if command == "MOVE":
            uid, folder = args
            self.folders[folder].append(uid)
            del self.mails[uid]
            return "OK", [b""]
        raise AssertionError(command)

    def logout(self) -> tuple[str, list[bytes]]:
        self.logged_out = True
        return "BYE", [b""]


def raw_mail(tmp_path: Path, name: str, **kwargs: Any) -> bytes:
    return write_mail(tmp_path / "eml", name, **kwargs).read_bytes()


def gmail(
    server: FakeImap, tmp_path: Path, password: str = "app-password", *, keep: bool = True
) -> ImapInbox:
    return ImapInbox(
        host="imap.gmail.com",
        user="commandes.demo@gmail.com",
        password=password,
        work_dir=tmp_path / "work",
        keep_in_inbox=keep,
        connect=lambda host: server,  # type: ignore[arg-type,return-value]
    )


def test_mails_are_read_with_their_attachments(tmp_path: Path) -> None:
    server = FakeImap({"7": raw_mail(tmp_path, "g1", attachments={"bc.pdf": b"%PDF"})})

    [mail] = gmail(server, tmp_path).fetch()

    assert mail.ref == "7"
    assert [d.name for d in mail.documents] == ["bc.pdf"]
    assert mail.documents[0].path.read_bytes() == b"%PDF"
    assert server.logged_out  # rien ne reste connecté


def test_a_processed_mail_stays_in_the_inbox_with_a_label(tmp_path: Path) -> None:
    server = FakeImap({"7": raw_mail(tmp_path, "g2", attachments={"bc.pdf": b"%PDF"})})
    inbox = gmail(server, tmp_path)
    _, service = setup(tmp_path, Reader())

    report = collect_module.collect_mail(inbox, service)
    again = collect_module.collect_mail(inbox, service)

    assert len(report.orders) == 1
    assert server.folders[DONE_FOLDER] == ["7"]  # libellé ajouté
    assert "7" in server.mails  # toujours dans la boîte de réception : rien n'est supprimé
    assert again.orders == []  # le relevé suivant ne le reprend pas


def test_the_move_mode_takes_the_mail_out_of_the_inbox(tmp_path: Path) -> None:
    server = FakeImap({"7": raw_mail(tmp_path, "g3", attachments={"bc.pdf": b"%PDF"})})
    _, service = setup(tmp_path, Reader())

    collect_module.collect_mail(gmail(server, tmp_path, keep=False), service)

    assert server.mails == {}
    assert server.folders[DONE_FOLDER] == ["7"]


def test_a_wrong_password_gives_a_clear_message(tmp_path: Path) -> None:
    server = FakeImap({})

    with pytest.raises(MailboxError, match="mot de passe d'application"):
        gmail(server, tmp_path, password="faux").fetch()


def test_an_unreachable_mailbox_is_reported_not_crashed(tmp_path: Path) -> None:
    server = FakeImap({})
    _, service = setup(tmp_path, Reader())

    report = collect_module.collect_mail(gmail(server, tmp_path, password="faux"), service)

    assert report.orders == []
    assert "boîte mail" in report.failed[0]


def test_two_collections_never_run_at_the_same_time(tmp_path: Path) -> None:
    inbox, service = setup(tmp_path, Reader())
    lock: threading.Lock = collect_module._ONE_AT_A_TIME
    lock.acquire()  # un relevé est en cours (ex. le relevé automatique)
    try:
        report = collect_module.collect_mail(inbox, service)
    finally:
        lock.release()

    assert report.busy
    assert report.failed == []  # pas une erreur : un autre relevé travaille déjà
    assert "déjà en cours" in report.summary


def test_gmail_is_used_only_when_configured(tmp_path: Path) -> None:
    folder = build_inbox(Settings(inbox_dir=tmp_path / "inbox"))
    gmail_inbox = build_inbox(
        Settings(imap_user="commandes.demo@gmail.com", imap_password=SecretStr("app-password"))
    )

    assert isinstance(folder, FolderInbox)
    assert isinstance(gmail_inbox, ImapInbox)
    with pytest.raises(CopiloteError, match="COPILOTE_IMAP_PASSWORD"):
        build_inbox(Settings(imap_user="commandes.demo@gmail.com", imap_password=None))
