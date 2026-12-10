"""Lire un mail brut (format .eml) : ses bons de commande, en pièce jointe ou dans le texte.

Commun à toutes les boîtes (dossier local, Gmail…) : elles ne diffèrent que par la façon
d'aller chercher les mails.
"""

from __future__ import annotations

import hashlib
import re
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path

from app.adapters.extraction.order_document import IMAGE_SUFFIXES, ORDER_FILE_SUFFIXES
from app.ports.inbox import IncomingMail, MailDocument

MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
# Une image plus petite est un logo ou une icône de signature, jamais la photo d'un bon.
MIN_IMAGE_BYTES = 30 * 1024
# Texte du mail joint à la lecture d'une pièce jointe : assez pour une remarque, pas plus.
MAX_NOTE_CHARS = 2000
_MIN_NOTE_CHARS = 20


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
    skipped = []
    for part in message.iter_attachments():
        filename = Path(part.get_filename() or "").name  # jamais de chemin venant du mail
        content = part.get_payload(decode=True)
        if not filename or not isinstance(content, bytes):
            continue
        suffix = Path(filename).suffix.lower()
        if suffix in IMAGE_SUFFIXES and _is_signature_image(part, content):
            continue  # logo, icône de réseau social… : ni lu, ni signalé
        if suffix not in ORDER_FILE_SUFFIXES:
            skipped.append(f"{filename} (format {suffix or 'inconnu'} non lu)")
            continue
        if len(content) > MAX_ATTACHMENT_BYTES:
            skipped.append(f"{filename} (plus de {MAX_ATTACHMENT_BYTES // 1024 // 1024} Mo)")
            continue
        (folder / filename).write_bytes(content)
        documents.append(MailDocument(name=filename, path=folder / filename))

    note = ""
    if documents:
        note = mail_text(message)
    else:  # la commande est écrite dans le mail lui-même
        (folder / name).write_bytes(raw)
        documents.append(MailDocument(name=name, path=folder / name))

    return IncomingMail(
        key=key,
        sender=str(message.get("From", "")),
        subject=str(message.get("Subject", "")),
        documents=tuple(documents),
        ref=ref,
        note=note,
        skipped=tuple(skipped),
    )


def _is_signature_image(part: EmailMessage, content: bytes) -> bool:
    """Image collée DANS le corps du mail (signature) ou trop petite pour être un bon."""
    inline = part.get_content_disposition() == "inline" or part.get("Content-ID") is not None
    return inline or len(content) < MIN_IMAGE_BYTES


_QUOTED = re.compile(r"^\s*>")
# Début d'un ancien message cité (« Le 3 déc. 2026, X a écrit : », « -----Original Message »).
_REPLY_HEADER = re.compile(
    r"^\s*(le .{5,80} a écrit\s*:|on .{5,80} wrote\s*:"
    r"|-{2,}\s*(original message|message d'origine))",
    re.IGNORECASE,
)


def mail_text(message: EmailMessage) -> str:
    """Le texte écrit par l'expéditeur (sans l'historique cité), ou "" s'il n'y a presque rien."""
    body = message.get_body(preferencelist=("plain",))
    if body is None:
        return ""
    try:
        text = str(body.get_content())
    except (LookupError, ValueError):  # encodage inconnu : on n'ajoute rien
        return ""
    kept: list[str] = []
    for line in text.splitlines():
        if _REPLY_HEADER.match(line):
            break
        if not _QUOTED.match(line):
            kept.append(line.rstrip())
    note = "\n".join(kept).strip()[:MAX_NOTE_CHARS]
    return note if len(note) >= _MIN_NOTE_CHARS else ""
