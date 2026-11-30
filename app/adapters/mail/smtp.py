"""Envoyer un mail par SMTP (Gmail : même adresse et même mot de passe d'application que IMAP).

La réponse porte ``In-Reply-To`` et ``References`` = Message-ID du mail du client : sa
messagerie la range dans le même fil que sa commande.
"""

from __future__ import annotations

import smtplib
from collections.abc import Callable
from email.message import EmailMessage
from email.utils import make_msgid

from app.domain.errors import CopiloteError


class MailSendError(CopiloteError):
    """Le mail n'a pas pu être envoyé."""


class SmtpMailSender:
    def __init__(
        self,
        *,
        host: str,
        user: str,
        password: str,
        port: int = 465,
        connect: Callable[[str, int], smtplib.SMTP] | None = None,  # injectable pour les tests
    ) -> None:
        self._host = host
        self._port = port
        self._user = user
        self._password = password
        self._connect = connect or (lambda h, p: smtplib.SMTP_SSL(h, p, timeout=30))

    @property
    def sender_address(self) -> str:
        return self._user

    def send(self, *, to: str, subject: str, body: str, in_reply_to: str | None = None) -> None:
        message = EmailMessage()
        message["From"] = self._user
        message["To"] = to
        message["Subject"] = subject
        message["Message-ID"] = make_msgid(domain=self._user.rsplit("@", 1)[-1])
        if in_reply_to:
            message["In-Reply-To"] = in_reply_to
            message["References"] = in_reply_to
        message.set_content(body)
        try:
            with self._connect(self._host, self._port) as smtp:
                smtp.login(self._user, self._password)
                smtp.send_message(message)
        except smtplib.SMTPAuthenticationError as exc:
            raise MailSendError(
                "envoi refusé par Gmail : vérifier l'adresse et le mot de passe d'application"
            ) from exc
        except (smtplib.SMTPException, OSError) as exc:
            raise MailSendError(f"le mail n'a pas pu être envoyé : {exc}") from exc
