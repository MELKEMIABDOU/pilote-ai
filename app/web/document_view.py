"""Afficher le document ORIGINAL d'une commande, à côté de ce que le copilote a lu.

- PDF → la visionneuse du navigateur ;
- mail (.eml) → une page simple : expéditeur, objet, date, texte, pièces jointes ;
- texte (.txt, .md) → affiché tel quel ;
- autres (Excel, Word, HTML) → téléchargement (jamais exécuté dans la page).

Sécurité : on ne sert QUE des fichiers rangés dans le dossier des documents reçus.
"""

from __future__ import annotations

from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import parseaddr
from pathlib import Path

from pydantic import BaseModel, ConfigDict


class MailView(BaseModel):
    model_config = ConfigDict(frozen=True)

    sender: str
    to: str
    date: str
    subject: str
    body: str
    attachments: tuple[str, ...]
    message_id: str = ""

    @property
    def sender_address(self) -> str:
        return parseaddr(self.sender)[1]


def safe_document(stored: str | None, root: Path) -> Path | None:
    """Le fichier, s'il existe ET se trouve dans ``root`` (sinon None)."""
    if not stored:
        return None
    path = Path(stored).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        return None
    return path


def read_mail(path: Path) -> MailView:
    message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
    if not isinstance(message, EmailMessage):  # pragma: no cover - toujours vrai ici
        raise TypeError("policy.default doit produire un EmailMessage")
    body = message.get_body(preferencelist=("plain", "html"))
    text = body.get_content() if body is not None else ""
    if body is not None and body.get_content_type() == "text/html":
        text = "(mail en HTML : texte brut non disponible, voir la lecture du copilote)"
    return MailView(
        sender=str(message.get("From", "")),
        to=str(message.get("To", "")),
        date=str(message.get("Date", "")),
        subject=str(message.get("Subject", "")),
        body=str(text).strip(),
        attachments=tuple(
            part.get_filename() or "pièce jointe" for part in message.iter_attachments()
        ),
        message_id=str(message.get("Message-ID", "")),
    )
