"""Contrat de l'envoi d'un mail au client (Gmail aujourd'hui)."""

from __future__ import annotations

from typing import Protocol


class MailSender(Protocol):
    @property
    def sender_address(self) -> str:
        """L'adresse qui envoie (ex. la boîte des commandes)."""
        ...

    def send(self, *, to: str, subject: str, body: str, in_reply_to: str | None = None) -> None:
        """Envoie le mail. ``in_reply_to`` : Message-ID du mail du client (même fil).

        Lève ``CopiloteError`` si l'envoi échoue.
        """
        ...
