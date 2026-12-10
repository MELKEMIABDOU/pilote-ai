"""Contrat d'une boîte de réception de commandes (dossier local aujourd'hui, IMAP plus tard)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True, slots=True)
class MailDocument:
    name: str  # nom affiché (pièce jointe, ou l'email lui-même)
    path: Path  # fichier local à lire


@dataclass(frozen=True, slots=True)
class IncomingMail:
    key: str  # identifiant stable (Message-ID) : sert à ne jamais traiter deux fois le même mail
    sender: str
    subject: str
    documents: tuple[MailDocument, ...]
    ref: str = ""  # référence propre à la boîte (fichier, n° IMAP…), pour mark_done/failed
    # Texte du mail quand la commande est EN PIÈCE JOINTE (remarque, date de livraison…) ;
    # vide quand c'est le texte du mail lui-même qui est lu comme commande.
    note: str = ""
    # Pièces jointes NON lues (format inconnu, trop grosse) : « nom (raison) », à montrer à
    # l'ADV. Les images de signature (logo…) n'y sont pas : ce n'est que du bruit.
    skipped: tuple[str, ...] = ()


class Inbox(Protocol):
    def fetch(self) -> list[IncomingMail]:
        """Les mails pas encore traités."""
        ...

    def mark_done(self, mail: IncomingMail) -> None: ...

    def mark_failed(self, mail: IncomingMail, reason: str) -> None: ...
