"""Cas d'usage de la revue ADV : recevoir, corriger, vérifier, valider et envoyer à l'ERP.

L'ordre des étapes de ``validate_and_send`` est ce qui rend l'envoi sûr :
1. on ENREGISTRE « validée » (avec contrôle de version : un double clic échoue ici) ;
2. on envoie à l'ERP avec une clé d'idempotence = l'id de la revue ;
3. on enregistre « envoyée ».
Si le PC s'éteint entre 1 et 3, la revue reste « validée » : ``resume_pending`` la renvoie
au démarrage avec la MÊME clé, et l'ERP ne crée pas de doublon.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from app.application.assistant import ReplyAssistant
from app.application.dashboard import Dashboard, build_dashboard
from app.application.extract_order import ExtractionOutcome
from app.application.reply_tools import DocumentSearch, build_tools
from app.application.rule_settings import rule_settings_for
from app.domain.completion import complete_order
from app.domain.duplicates import duplicate_anomaly
from app.domain.errors import ConflictError, CopiloteError, ReviewError
from app.domain.models import Anomaly, PurchaseOrder
from app.domain.review import OrderReview, Stage, Status
from app.domain.rules import OrderCheck, RuleSettings
from app.domain.triage import (
    DEFAULT_MAX_TOTAL_HT,
    ObservationStats,
    observation_stats,
    triage,
)
from app.ports.catalogue import Catalogue
from app.ports.customers import CustomerDirectory
from app.ports.mail_sender import MailSender
from app.ports.reviews import ERP, ReviewRepository

logger = logging.getLogger(__name__)

# ``read(path)`` ou ``read(path, note)`` (note = texte du mail qui accompagnait le document).
ReadOrder = Callable[..., ExtractionOutcome]
_EMAIL = re.compile(r"[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+")


def _now() -> datetime:
    return datetime.now(UTC)


class ReviewService:
    def __init__(
        self,
        *,
        read: ReadOrder,
        repository: ReviewRepository,
        erp: ERP,
        customers: CustomerDirectory | None = None,
        catalogue: Catalogue | None = None,
        auto_max_total_ht: Decimal = DEFAULT_MAX_TOTAL_HT,
        assistant: ReplyAssistant | None = None,
        search: DocumentSearch | None = None,
        mail_sender: MailSender | None = None,
        clock: Callable[[], datetime] = _now,
    ) -> None:
        self._read = read
        self._repository = repository
        self._erp = erp
        self._customers = customers
        self._catalogue = catalogue
        self._auto_max_total_ht = auto_max_total_ht
        self._assistant = assistant
        self._search = search
        self._mail_sender = mail_sender
        self._clock = clock

    def receive(
        self,
        path: Path,
        *,
        source: str,
        by: str,
        review_id: str | None = None,
        customer_email: str | None = None,
        mail_message_id: str | None = None,
        outcome: ExtractionOutcome | None = None,
        extra_anomalies: tuple[Anomaly, ...] = (),
    ) -> OrderReview:
        """Lit le document avec le LLM et enregistre la commande « à corriger » ou « prête ».

        ``review_id`` fixe (ex. calculé depuis le mail) : si cette commande existe déjà, on la
        renvoie sans relire le document. Un mail relevé deux fois = une seule commande.
        ``outcome`` : document déjà lu (``read_document``), pour ne pas rappeler le LLM.
        ``extra_anomalies`` : alertes venues du mail (pièce jointe non lue…).
        """
        if review_id is not None and (existing := self._repository.get(review_id)) is not None:
            return existing
        if outcome is None:
            outcome = self._read(path)
        # Cases vides complétées par le CODE (TVA du catalogue, prix du tarif…), jamais
        # par le LLM ; une désignation ambiguë devient une anomalie.
        completion = complete_order(outcome.order, self.settings_for(outcome.order))
        # Audit M1 : une commande déjà reçue du même client → alerte bloquante, pas de
        # double saisie dans l'ERP.
        duplicate = duplicate_anomaly(completion.order, self._repository.all())
        review = OrderReview.receive(
            id=review_id or uuid.uuid4().hex,
            source=source,
            order=completion.order,
            extraction_anomalies=(
                *outcome.anomalies,
                *completion.anomalies,
                *((duplicate,) if duplicate else ()),
                *extra_anomalies,
            ),
            by=by,
            at=self._clock(),
            detail=f"{source} lu par {outcome.model_name} en {outcome.seconds:.1f} s"
            + (
                f" ; {len(completion.filled)} case(s) vide(s) complétée(s) (catalogue, tarif)"
                if completion.filled
                else ""
            ),
        )
        # Mode observation : le verdict est noté À LA RÉCEPTION, avant toute correction.
        settings = self.settings_for(review.order)
        verdict = triage(review.check(settings), settings, max_total_ht=self._auto_max_total_ht)
        review = review.model_copy(
            update={
                "triage": verdict,
                "document_path": str(path),
                "customer_email": customer_email,
                "mail_message_id": mail_message_id,
                "filled": completion.filled,
            }
        )
        self._repository.add(review)
        return review

    def read_document(self, path: Path, note: str = "") -> ExtractionOutcome:
        """Lit un document avec le LLM SANS l'enregistrer (le relevé mail trie d'abord)."""
        return self._read(path, note) if note else self._read(path)

    def exists(self, review_id: str) -> bool:
        """Cette commande a-t-elle déjà été reçue (même supprimée depuis) ?"""
        return self._repository.get(review_id) is not None

    def get(self, review_id: str) -> OrderReview:
        review = self._repository.get(review_id)
        if review is None:
            raise ReviewError(f"commande {review_id} introuvable")
        if review.deleted:
            # Audit E3 : supprimée = plus aucune action possible (ni correction, ni ERP).
            raise ReviewError("cette commande a été supprimée")
        return review

    def all(self) -> list[OrderReview]:
        """Les commandes affichées (sans celles que l'ADV a supprimées)."""
        return [review for review in self._repository.all() if not review.deleted]

    def delete(self, review_id: str, *, by: str, version: int) -> OrderReview:
        review = self._load(review_id, version)
        updated = review.delete(by=by, at=self._clock())
        self._repository.save(updated, expected_version=review.version)
        return updated

    # --- Contrôles avec le profil du client -------------------------------------------------

    def settings_for(self, order: PurchaseOrder) -> RuleSettings:
        """Les réglages des règles pour CETTE commande : tarif de son client + catalogue.

        Recalculé à chaque fois : si l'ADV corrige le nom du client, le bon tarif s'applique.
        """
        return rule_settings_for(order, self._customers, self._catalogue)

    def check(self, review: OrderReview) -> OrderCheck:
        return review.check(self.settings_for(review.order))

    def status(self, review: OrderReview) -> Status:
        return review.status(self.settings_for(review.order))

    def dashboard(self, *, today: date, manual_minutes_per_order: int) -> Dashboard:
        rows = [(r, self.status(r), self.check(r)) for r in self.all()]
        return build_dashboard(rows, today=today, manual_minutes_per_order=manual_minutes_per_order)

    def observation(self) -> ObservationStats:
        """Le tri automatique avait-il raison ? (commandes déjà validées par l'ADV)"""
        return observation_stats(self.all())

    def correct(
        self, review_id: str, corrections: dict[str, str], *, by: str, version: int
    ) -> OrderReview:
        """Applique toutes les corrections du formulaire d'un coup (une seule version)."""
        review = self._load(review_id, version)
        updated = review
        for field, text in corrections.items():
            updated = updated.correct(field, text, by=by, at=self._clock())
        if updated is not review:
            self._repository.save(updated, expected_version=review.version)
        return updated

    @property
    def has_assistant(self) -> bool:
        return self._assistant is not None

    def prepare_reply(self, review_id: str, *, by: str, version: int) -> OrderReview:
        """L'assistant (agent) prépare le mail au client. Rien n'est envoyé."""
        if self._assistant is None:
            raise ReviewError("assistant non configuré")
        review = self._load(review_id, version)
        if self.status(review) not in {Status.TO_FIX, Status.REFUSED}:
            raise ReviewError("l'assistant sert aux commandes à corriger ou refusées")
        settings = self.settings_for(review.order)
        tools = build_tools(review.check(settings), settings.customer, self._search)
        reply = self._assistant(tools)  # plusieurs appels au LLM : peut prendre une minute
        updated = review.with_reply(reply, by=by, at=self._clock())
        self._repository.save(updated, expected_version=review.version)
        return updated

    @property
    def mail_sender_address(self) -> str | None:
        """L'adresse qui envoie les réponses (None : envoi non configuré)."""
        return self._mail_sender.sender_address if self._mail_sender else None

    def send_reply(
        self, review_id: str, *, to: str, subject: str, body: str, by: str, version: int
    ) -> OrderReview:
        """Envoie au client la réponse RELUE par l'ADV (texte final du formulaire).

        Ordre sûr : on enregistre « envoyée » AVANT d'envoyer (un double clic échoue sur le
        contrôle de version), puis on envoie ; si l'envoi échoue, on remet le brouillon.
        """
        if self._mail_sender is None:
            raise ReviewError("envoi de mails non configuré (boîte Gmail dans .env)")
        to, subject, body = to.strip(), subject.strip(), body.strip()
        if not _EMAIL.fullmatch(to):
            raise ReviewError(f"adresse du client invalide : « {to} »")
        if not subject or not body:
            raise ReviewError("l'objet et le message ne peuvent pas être vides")
        review = self._load(review_id, version)
        sent = review.mark_reply_sent(to=to, subject=subject, body=body, by=by, at=self._clock())
        self._repository.save(sent, expected_version=review.version)
        try:
            self._mail_sender.send(
                to=to, subject=subject, body=body, in_reply_to=review.mail_message_id
            )
        except CopiloteError:
            self._repository.save(
                review.model_copy(update={"version": sent.version + 1}),
                expected_version=sent.version,
            )
            raise
        return sent

    def acknowledge(self, review_id: str, index: int, *, by: str, version: int) -> OrderReview:
        review = self._load(review_id, version)
        updated = review.acknowledge(index, by=by, at=self._clock())
        self._repository.save(updated, expected_version=review.version)
        return updated

    def validate_and_send(self, review_id: str, *, by: str, version: int) -> OrderReview:
        review = self._load(review_id, version)
        validated = review.approve(
            by=by, at=self._clock(), settings=self.settings_for(review.order)
        )
        self._repository.save(validated, expected_version=review.version)  # étape 1
        return self._send(validated)  # étapes 2 et 3

    def resume_pending(self) -> list[OrderReview]:
        """Au démarrage : renvoie les commandes restées « validées » (arrêt pendant l'envoi)."""
        resumed = []
        for review in self._repository.all():
            if review.stage is Stage.VALIDATED:
                logger.warning("resuming ERP submission", extra={"review": review.id})
                resumed.append(self._send(review))
        return resumed

    def _send(self, review: OrderReview) -> OrderReview:
        reference = self._erp.submit(review.order, idempotency_key=review.id)
        sent = review.mark_sent(reference, at=self._clock())
        if sent is not review:
            self._repository.save(sent, expected_version=review.version)
        return sent

    def _load(self, review_id: str, version: int) -> OrderReview:
        """La revue, si la page de l'ADV affichait bien la dernière version."""
        review = self.get(review_id)
        if review.version != version:
            raise ConflictError(
                "la commande a été modifiée entre-temps (autre onglet ou double clic) : "
                "recharger la page"
            )
        return review
