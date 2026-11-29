"""Lire un mail brut (format .eml) : ses bons de commande, en pièce jointe ou dans le texte.

Commun à toutes les boîtes (dossier local, Gmail…) : elles ne diffèrent que par la façon
d'aller chercher les mails.
"""

from __future__ import annotations

import hashlib
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path

from app.adapters.extraction.order_document import ORDER_FILE_SUFFIXES
from app.ports.inbox import IncomingMail, MailDocument

MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024


def parse_mail(raw: bytes, *, work_dir: Path, ref: str, name: str) -> IncomingMail:
    """``name`` : nom du document quand la commande est le texte du mail (ex. « 12.eml »).

    Les pièces jointes sont enregistrées dans ``work_dir`` pour être lues ensuite.
    """
    message = BytesParser(policy=policy.default).parsebytes(raw)
    if not isinstance(message, EmailMessage):  # pragma: no cover - toujours vrai ici
        raise TypeError("policy.default doit produire un EmailMessage")
    # Message-ID = identifiant du mail ; à défaut, l'empreinte de son contenu.
    key = str(message.get("Message-ID") or hashlib.sha256(raw).hexdigest())
    folder = work_dir / hashlib.sha256(key.encode()).hexdigest()[:16]
    folder.mkdir(parents=True, exist_ok=True)

    documents = []
    for part in message.iter_attachments():
        filename = Path(part.get_filename() or "").name  # jamais de chemin venant du mail
        content = part.get_payload(decode=True)
        if (
            not filename
            or Path(filename).suffix.lower() not in ORDER_FILE_SUFFIXES
            or not isinstance(content, bytes)
            or len(content) > MAX_ATTACHMENT_BYTES
        ):
            continue  # signature en image, logo, fichier trop gros… : ignoré
        (folder / filename).write_bytes(content)
        documents.append(MailDocument(name=filename, path=folder / filename))
    if not documents:  # la commande est écrite dans le mail lui-même
        (folder / name).write_bytes(raw)
        documents.append(MailDocument(name=name, path=folder / name))

    return IncomingMail(
        key=key,
        sender=str(message.get("From", "")),
        subject=str(message.get("Subject", "")),
        documents=tuple(documents),
        ref=ref,
    )
