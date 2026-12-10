"""Relever la boîte : chaque mail reçu devient une (ou plusieurs) commande(s) à revoir.

Un mail avec 2 bons de commande en pièce jointe = 2 commandes. L'identifiant de chaque
commande est calculé depuis le mail (Message-ID + nom du document) : relever deux fois le
même mail, même après un arrêt du PC au milieu, ne crée jamais de doublon.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from dataclasses import dataclass, field
from email.utils import parseaddr
from pathlib import Path

from app.application.extract_order import ExtractionOutcome
from app.application.review_order import ReviewService
from app.domain.errors import CopiloteError, LLMError
from app.domain.models import Anomaly, Severity
from app.ports.inbox import Inbox, IncomingMail, MailDocument

logger = logging.getLogger(__name__)

# Un seul relevé à la fois (bouton de la page + relevé automatique).
_ONE_AT_A_TIME = threading.Lock()


@dataclass
class CollectReport:
    orders: list[str] = field(default_factory=list)  # ids des commandes créées ou retrouvées
    failed: list[str] = field(default_factory=list)  # « sujet : raison »
    ignored: int = 0  # mails automatiques ou d'expéditeurs non autorisés (laissés dans la boîte)
    # Pièces jointes non transformées en commande : « sujet : nom (raison) ».
    skipped: list[str] = field(default_factory=list)
    # Un autre relevé (souvent l'automatique) lisait déjà la boîte : rien n'a été fait, et ce
    # n'est PAS une erreur. Les commandes apparaîtront à la fin de ce relevé.
    busy: bool = False
    # Pour la page « Santé » : boîte injoignable, mails à relire plus tard (IA en panne),
    # temps de lecture de chaque document.
    inbox_error: str | None = None
    retrying: int = 0
    read_seconds: list[float] = field(default_factory=list)

    @property
    def summary(self) -> str:
        if self.busy:
            return (
                "Relevé déjà en cours (le relevé automatique lit les mails) : les nouvelles "
                "commandes apparaîtront dans la liste d'ici quelques instants."
            )
        text = f"{len(self.orders)} commande(s) reçue(s) par mail"
        if self.ignored:
            text += f", {self.ignored} mail(s) ignoré(s) (pas des commandes)"
        if self.skipped:
            text += f", {len(self.skipped)} pièce(s) jointe(s) non lue(s)"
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


MAX_LLM_ATTEMPTS = 3


class MailAttempts:
    """Nombre d'échecs de lecture par mail (audit E4 : pas de relecture sans fin).

    Gardé dans un petit fichier JSON (``path``) pour survivre à un redémarrage ; ``None`` =
    en mémoire seulement (tests).
    """

    def __init__(self, path: Path | None = None) -> None:
        self._path = path
        self._counts: dict[str, int] = {}
        if path is not None and path.is_file():
            self._counts = json.loads(path.read_text(encoding="utf-8"))

    def failed(self, key: str) -> int:
        """Note un échec et renvoie le total pour ce mail."""
        self._counts[key] = self._counts.get(key, 0) + 1
        self._save()
        return self._counts[key]

    def forget(self, key: str) -> None:
        if self._counts.pop(key, None) is not None:
            self._save()

    def _save(self) -> None:
        if self._path is not None:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps(self._counts), encoding="utf-8")


def review_id_for(mail: IncomingMail, document: MailDocument) -> str:
    return hashlib.sha256(f"{mail.key}|{document.name}".encode()).hexdigest()[:32]


def collect_mail(
    inbox: Inbox,
    service: ReviewService,
    *,
    by: str = "boîte mail",
    allowed_senders: tuple[str, ...] = (),
    attempts: MailAttempts | None = None,
) -> CollectReport:
    if not _ONE_AT_A_TIME.acquire(blocking=False):
        return CollectReport(busy=True)
    try:
        return _collect(inbox, service, by, allowed_senders, attempts or MailAttempts())
    finally:
        _ONE_AT_A_TIME.release()


def _collect(
    inbox: Inbox,
    service: ReviewService,
    by: str,
    allowed_senders: tuple[str, ...],
    attempts: MailAttempts,
) -> CollectReport:
    report = CollectReport()
    try:
        mails = inbox.fetch()
    except CopiloteError as exc:  # boîte injoignable, mot de passe refusé…
        report.failed.append(f"boîte mail : {exc}")
        report.inbox_error = str(exc)
        return report
    for mail in mails:
        if not is_order_mail(mail, allowed_senders):
            # Laissé dans la boîte, sans lecture par le LLM ni déplacement.
            report.ignored += 1
            continue
        try:
            ids, not_orders = _receive_mail(mail, service, by, report.read_seconds)
        except LLMError as exc:
            # Ollama arrêté ou trop lent : on réessaie au prochain relevé, mais pas sans fin
            # (audit E4 : chaque essai fait travailler le LLM et chauffe le PC).
            count = attempts.failed(mail.key)
            if count < MAX_LLM_ATTEMPTS:
                report.retrying += 1
                report.failed.append(
                    f"{mail.subject or mail.key} : {exc} (essai {count}/{MAX_LLM_ATTEMPTS}, "
                    "sera réessayé)"
                )
                continue
            reason = f"lecture impossible après {count} essais : {exc}"
            logger.warning("mail given up", extra={"subject": mail.subject, "reason": reason})
            inbox.mark_failed(mail, reason)
            attempts.forget(mail.key)
            report.failed.append(f"{mail.subject or mail.key} : {reason}")
            continue
        except (CopiloteError, OSError) as exc:
            # Document illisible… : le mail est mis de côté dans « erreurs/ », pas perdu.
            logger.warning("mail not processed", extra={"subject": mail.subject})
            inbox.mark_failed(mail, f"{type(exc).__name__} : {exc}")
            report.failed.append(f"{mail.subject or mail.key} : {exc}")
            continue
        inbox.mark_done(mail)
        attempts.forget(mail.key)
        report.orders += ids
        report.skipped += [f"{mail.subject or mail.key} : {name}" for name in mail.skipped]
        report.skipped += [
            f"{mail.subject or mail.key} : {name} (pas un bon de commande)" for name in not_orders
        ]
    return report


def _receive_mail(
    mail: IncomingMail, service: ReviewService, by: str, read_seconds: list[float]
) -> tuple[list[str], list[str]]:
    """Les commandes du mail (ids), et les documents écartés car ce ne sont pas des commandes.

    Un mail peut joindre, à côté du bon, des CGV, un catalogue, un devis… Lu par le LLM, un
    tel document ne donne AUCUNE ligne de produit : on ne le transforme pas en commande, tant
    qu'au moins un autre document du même mail en est une. Si aucun n'en a l'air, tous sont
    gardés : l'ADV regarde (mieux vaut une fausse commande à supprimer qu'une vraie perdue).
    """
    ids: list[str] = []
    read: list[tuple[MailDocument, str, ExtractionOutcome]] = []
    for document in mail.documents:
        review_id = review_id_for(mail, document)
        if service.exists(review_id):  # déjà reçue (relevé coupé au milieu) : pas relue
            ids.append(review_id)
            continue
        outcome = service.read_document(document.path, mail.note)
        read_seconds.append(outcome.seconds)
        read.append((document, review_id, outcome))

    orders = [item for item in read if item[2].order.lines]
    if not orders and not ids:
        orders = read
    kept = {review_id for _, review_id, _ in orders}
    not_orders = [document.name for document, review_id, _ in read if review_id not in kept]

    alerts = tuple(
        Anomaly(
            code="ATTACHMENT_NOT_READ",
            severity=Severity.WARNING,
            field="document",
            message=f"Pièce jointe du même mail non lue : {name}. À regarder dans le mail.",
        )
        for name in (
            *mail.skipped,
            *(f"{name} (écartée : pas un bon de commande)" for name in not_orders),
        )
    )
    for document, review_id, outcome in orders:
        ids.append(
            service.receive(
                document.path,
                source=f"{document.name} — mail de {mail.sender or 'expéditeur inconnu'}",
                by=by,
                review_id=review_id,
                customer_email=_address(mail.sender) or None,
                mail_message_id=mail.key if mail.key.startswith("<") else None,
                outcome=outcome,
                extra_anomalies=alerts,
            ).id
        )
    return ids, not_orders
