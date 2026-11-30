"""Boîte mail réelle via IMAP (Gmail pour commencer ; marche aussi avec OVH, o2switch…).

- Lit TOUS les mails du dossier de réception (``INBOX``) : utiliser une adresse DÉDIÉE aux
  commandes, pas une boîte personnelle.
- Après traitement, le mail RESTE dans la boîte de réception et reçoit le libellé
  ``Copilote-Traites`` (ou ``Copilote-Erreurs``) : il n'est jamais relu, et l'ADV voit dans
  Gmail ce qui a été traité. Rien n'est supprimé.
- Une connexion par opération : simple, et rien ne reste ouvert entre deux relevés.

Gmail : activer la validation en 2 étapes, puis créer un « mot de passe d'application »
(compte Google → Sécurité). Ce mot de passe va dans ``.env``, jamais dans le code.
"""

from __future__ import annotations

import imaplib
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from app.adapters.mail.parsing import parse_mail
from app.domain.errors import CopiloteError
from app.ports.inbox import IncomingMail

# Sans accents : les noms de dossiers IMAP non ASCII demandent un encodage spécial.
DONE_FOLDER = "Copilote-Traites"
FAILED_FOLDER = "Copilote-Erreurs"


class MailboxError(CopiloteError):
    """La boîte mail est injoignable ou refuse la connexion."""


class ImapInbox:
    def __init__(
        self,
        *,
        host: str,
        user: str,
        password: str,
        work_dir: str | Path,
        folder: str = "INBOX",
        keep_in_inbox: bool = True,
        connect: Callable[[str], imaplib.IMAP4] | None = None,  # injectable pour les tests
    ) -> None:
        """``keep_in_inbox`` (Gmail) : le mail traité RESTE dans la boîte de réception et reçoit
        seulement le libellé ``Copilote-Traites`` ; les relevés suivants ignorent ce libellé.
        Hors Gmail (pas de libellés), le mail est déplacé dans le dossier."""
        self._host = host
        self._user = user
        self._password = password
        self._work = Path(work_dir)
        self._folder = folder
        self._keep = keep_in_inbox and "gmail" in host.casefold()
        self._connect = connect or (lambda host: imaplib.IMAP4_SSL(host, timeout=30))

    def fetch(self) -> list[IncomingMail]:
        mails = []
        with self._session() as imap:
            if self._keep:  # recherche Gmail : seulement les mails pas encore étiquetés
                query = f'"-label:{DONE_FOLDER} -label:{FAILED_FOLDER}"'
                _, data = imap.uid("SEARCH", "X-GM-RAW", query)
            else:
                _, data = imap.uid("SEARCH", "ALL")
            for uid in (data[0] or b"").decode().split():
                _, parts = imap.uid("FETCH", uid, "(RFC822)")
                raw = next(
                    (part[1] for part in parts if isinstance(part, tuple)), None
                )  # [(b"1 (UID 1 RFC822 {n}", contenu), b")"]
                if isinstance(raw, bytes):
                    mails.append(
                        parse_mail(raw, work_dir=self._work, ref=uid, name=f"mail-{uid}.eml")
                    )
        return mails

    def mark_done(self, mail: IncomingMail) -> None:
        self._move(mail, DONE_FOLDER)

    def mark_failed(self, mail: IncomingMail, reason: str) -> None:
        # La raison est dans le journal de l'app ; dans Gmail, le mail est rangé à part.
        self._move(mail, FAILED_FOLDER)

    # --- Détails ----------------------------------------------------------------------------

    @contextmanager
    def _session(self) -> Iterator[imaplib.IMAP4]:
        try:
            imap = self._connect(self._host)
            imap.login(self._user, self._password)
        except imaplib.IMAP4.error as exc:
            raise MailboxError(
                f"connexion refusée par {self._host} : vérifier l'adresse et le mot de passe "
                "d'application"
            ) from exc
        except OSError as exc:
            raise MailboxError(f"boîte mail injoignable ({self._host}) : {exc}") from exc
        try:
            status, _ = imap.select(self._folder)
            if status != "OK":
                raise MailboxError(f"dossier {self._folder} introuvable dans la boîte")
            yield imap
        except imaplib.IMAP4.error as exc:
            raise MailboxError(f"erreur de la boîte mail : {exc}") from exc
        finally:
            with suppress(imaplib.IMAP4.error, OSError):  # déjà déconnecté : rien à faire
                imap.logout()

    def _move(self, mail: IncomingMail, folder: str) -> None:
        with self._session() as imap:
            imap.create(folder)  # « existe déjà » renvoie NO : sans importance
            if self._keep:
                # Gmail : copier dans un dossier = AJOUTER le libellé ; le mail reste dans la
                # boîte de réception, rien n'est supprimé.
                imap.uid("COPY", mail.ref, folder)
                return
            try:
                status, _ = imap.uid("MOVE", mail.ref, folder)
            except imaplib.IMAP4.error:
                status = "NO"
            if status != "OK":  # serveur sans MOVE : copier, puis supprimer
                imap.uid("COPY", mail.ref, folder)
                imap.uid("STORE", mail.ref, "+FLAGS", r"(\Deleted)")
                imap.expunge()
