"""Relever la boîte : chaque mail reçu devient une (ou plusieurs) commande(s) à revoir.

Un mail avec 2 bons de commande en pièce jointe = 2 commandes. L'identifiant de chaque
commande est calculé depuis le mail (Message-ID + nom du document) : relever deux fois le
même mail, même après un arrêt du PC au milieu, ne crée jamais de doublon.
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
from dataclasses import dataclass, field
from email.utils import parseaddr

from app.application.review_order import ReviewService
from app.domain.errors import CopiloteError, LLMError
from app.ports.inbox import Inbox, IncomingMail, MailDocument

logger = logging.getLogger(__name__)

# Un seul relevé à la fois (bouton de la page + relevé automatique).
_ONE_AT_A_TIME = threading.Lock()


@dataclass
class CollectReport:
    orders: list[str] = field(default_factory=list)  # ids des commandes créées ou retrouvées
    failed: list[str] = field(default_factory=list)  # « sujet : raison »
    ignored: int = 0  # mails automatiques ou d'expéditeurs non autorisés (laissés dans la boîte)

    @property
    def summary(self) -> str:
        text = f"{len(self.orders)} commande(s) reçue(s) par mail"
        if self.ignored:
            text += f", {self.ignored} mail(s) ignoré(s) (pas des commandes)"
        return text + (f", {len(self.failed)} mail(s) en erreur" if self.failed else "")


# Mails envoyés par des robots (Google, notifications…) : jamais des commandes.
_AUTOMATED = re.compile(
    r"(no-?reply|do-?not-?reply|ne-?pas-?repondre|mailer-daemon|postmaster|notification)"
    r"|@(accounts\.)?google\.com\b",
    re.IGNORECASE,
)


def _address(sender: str) -> str:
    return parseaddr(sender)[1].casefold()


def is_order_mail(mail: IncomingMail, allowed_senders: tuple[str, ...] = ()) -> bool:
    """Ce mail peut-il être une commande ?

    - jamais les mails automatiques (« no-reply », Google, notifications) ;
    - si ``allowed_senders`` est rempli (adresses ou domaines, ex. « @client.fr »), SEULEMENT
      ces expéditeurs.
    """
    address = _address(mail.sender)
    if not address or _AUTOMATED.search(address):
        return False
    if allowed_senders:
        return any(
            address == allowed.casefold() or address.endswith(allowed.casefold())
            for allowed in allowed_senders
        )
    return True


def review_id_for(mail: IncomingMail, document: MailDocument) -> str:
    return hashlib.sha256(f"{mail.key}|{document.name}".encode()).hexdigest()[:32]


def collect_mail(
    inbox: Inbox,
    service: ReviewService,
    *,
    by: str = "boîte mail",
    allowed_senders: tuple[str, ...] = (),
) -> CollectReport:
    if not _ONE_AT_A_TIME.acquire(blocking=False):
        return CollectReport(failed=["un relevé est déjà en cours : réessayer dans un instant"])
    try:
        return _collect(inbox, service, by, allowed_senders)
    finally:
        _ONE_AT_A_TIME.release()


def _collect(
    inbox: Inbox, service: ReviewService, by: str, allowed_senders: tuple[str, ...]
) -> CollectReport:
    report = CollectReport()
    try:
        mails = inbox.fetch()
    except CopiloteError as exc:  # boîte injoignable, mot de passe refusé…
        report.failed.append(f"boîte mail : {exc}")
        return report
    for mail in mails:
        if not is_order_mail(mail, allowed_senders):
            # Laissé dans la boîte, sans lecture par le LLM ni déplacement.
            report.ignored += 1
            continue
        try:
            ids = [
                service.receive(
                    document.path,
                    source=f"{document.name} — mail de {mail.sender or 'expéditeur inconnu'}",
                    by=by,
                    review_id=review_id_for(mail, document),
                    customer_email=_address(mail.sender) or None,
                    mail_message_id=mail.key if mail.key.startswith("<") else None,
                ).id
                for document in mail.documents
            ]
        except LLMError as exc:
            # Ollama arrêté : problème PASSAGER. Le mail reste dans la boîte, il sera relu au
            # prochain relevé (les commandes déjà créées ne seront pas refaites).
            report.failed.append(f"{mail.subject or mail.key} : {exc} (sera réessayé)")
            continue
        except (CopiloteError, OSError) as exc:
            # Document illisible… : le mail est mis de côté dans « erreurs/ », pas perdu.
            logger.warning("mail not processed", extra={"subject": mail.subject})
            inbox.mark_failed(mail, f"{type(exc).__name__} : {exc}")
            report.failed.append(f"{mail.subject or mail.key} : {exc}")
            continue
        inbox.mark_done(mail)
        report.orders += ids
    return report
