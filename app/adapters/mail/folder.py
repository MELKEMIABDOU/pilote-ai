"""Boîte de réception = un DOSSIER de fichiers .eml (``data/inbox/``).

Simple pour tester et pour démarrer : on y dépose les emails (Outlook et Thunderbird savent
« enregistrer sous .eml »). Une vraie boîte (IMAP) se branchera plus tard derrière le même port.

- Pièces jointes au bon format (PDF, Excel…) → chacune est une commande à lire.
- Pas de pièce jointe utile → c'est le TEXTE du mail qui est la commande.
- Après traitement : le mail part dans ``traités/`` ; en cas d'erreur dans ``erreurs/``, avec
  un fichier ``.txt`` qui explique pourquoi.
"""

from __future__ import annotations

import hashlib
import shutil
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path

from app.adapters.extraction.order_document import ORDER_FILE_SUFFIXES
from app.ports.inbox import IncomingMail, MailDocument

MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024


class FolderInbox:
    def __init__(self, inbox_dir: str | Path, work_dir: str | Path) -> None:
        self._inbox = Path(inbox_dir)
        self._work = Path(work_dir)  # où les pièces jointes sont enregistrées pour être lues

    def fetch(self) -> list[IncomingMail]:
        self._inbox.mkdir(parents=True, exist_ok=True)
        return [self._read(path) for path in sorted(self._inbox.glob("*.eml"))]

    def mark_done(self, mail: IncomingMail) -> None:
        self._move(mail, "traités")

    def mark_failed(self, mail: IncomingMail, reason: str) -> None:
        target = self._move(mail, "erreurs")
        target.with_suffix(".txt").write_text(reason, encoding="utf-8")

    # --- Détails ----------------------------------------------------------------------------

    def _read(self, path: Path) -> IncomingMail:
        raw = path.read_bytes()
        message = BytesParser(policy=policy.default).parsebytes(raw)
        if not isinstance(message, EmailMessage):  # pragma: no cover - toujours vrai ici
            raise TypeError("policy.default doit produire un EmailMessage")
        # Message-ID = identifiant du mail ; à défaut, l'empreinte du fichier.
        key = str(message.get("Message-ID") or hashlib.sha256(raw).hexdigest())
        folder = self._work / hashlib.sha256(key.encode()).hexdigest()[:16]
        documents = []
        for part in message.iter_attachments():
            name = Path(part.get_filename() or "").name  # jamais de chemin venant du mail
            content = part.get_payload(decode=True)
            if (
                not name
                or Path(name).suffix.lower() not in ORDER_FILE_SUFFIXES
                or not isinstance(content, bytes)
                or len(content) > MAX_ATTACHMENT_BYTES
            ):
                continue  # signature en image, logo, fichier trop gros… : ignoré
            folder.mkdir(parents=True, exist_ok=True)
            (folder / name).write_bytes(content)
            documents.append(MailDocument(name=name, path=folder / name))
        if not documents:  # la commande est écrite dans le mail lui-même
            documents.append(MailDocument(name=path.name, path=path))
        return IncomingMail(
            key=key,
            sender=str(message.get("From", "")),
            subject=str(message.get("Subject", "")),
            documents=tuple(documents),
            ref=str(path),
        )

    def _move(self, mail: IncomingMail, folder: str) -> Path:
        source = Path(mail.ref)
        target_dir = self._inbox / folder
        target_dir.mkdir(exist_ok=True)
        target = target_dir / source.name
        shutil.move(source, target)
        return target
