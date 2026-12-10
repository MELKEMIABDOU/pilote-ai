"""La revue d'une commande par l'ADV : corriger, vérifier, valider, envoyer.

Cycle de vie :

    À CORRIGER ⇄ PRÊTE ──valider──> VALIDÉE ──envoi ERP──> ENVOYÉE

- « À corriger » / « prête » ne sont PAS stockés : on les recalcule à partir des anomalies.
  Impossible donc d'avoir une commande « prête » qui a encore une anomalie bloquante.
- « Validée » et « envoyée » sont des DÉCISIONS : elles sont stockées et définitives.
- Les règles sont ICI (pas dans la page web) : même un appel direct à l'API les respecte.

Une ``OrderReview`` est immuable : chaque action renvoie une nouvelle version, avec un
événement de plus dans le journal et ``version`` + 1 (pour détecter un double clic).
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from app.domain.completion import FilledValue
from app.domain.errors import ReviewError
from app.domain.models import Anomaly, PurchaseOrder, Severity
from app.domain.parsing import parse_date, parse_decimal
from app.domain.rules import OrderCheck, RuleSettings, check_order
from app.domain.triage import Triage

_CONFIG = ConfigDict(extra="forbid", frozen=True)


class Stage(StrEnum):
    DRAFT = "brouillon"  # en cours de revue : « à corriger » ou « prête »
    VALIDATED = "validée"  # l'ADV a validé ; envoi à l'ERP en cours (ou à reprendre)
    SENT = "envoyée"  # l'ERP a confirmé : définitif


# Anomalies qui font REFUSER la commande : elle ne concerne pas ce que vend le magasin.
REFUSAL_CODES = frozenset({"UNKNOWN_PRODUCT"})


REFUSED_MESSAGE = (
    "commande refusée : elle contient un produit que le magasin ne vend pas "
    "(corrigez la référence si elle est mal lue, sinon préparez la réponse au client)"
)


class Status(StrEnum):
    """Ce qu'on affiche à l'ADV."""

    TO_FIX = "à corriger"
    REFUSED = "refusée"  # produit(s) que le magasin ne vend pas : pas de correction possible
    READY = "prête"
    VALIDATED = "validée"
    SENT = "envoyée"


class ReviewEvent(BaseModel):
    """Une ligne du journal : qui a fait quoi, quand."""

    model_config = _CONFIG

    at: datetime
    by: str
    action: str  # "reçue", "correction", "vérifiée", "validée", "envoyée"
    detail: str


class CustomerReply(BaseModel):
    """Brouillon de mail au client, préparé par l'assistant (agent). JAMAIS envoyé seul."""

    model_config = _CONFIG

    subject: str
    body: str
    tools_used: tuple[str, ...] = ()  # ex. ("voir_commande", "voir_tarif_client")
    sent_to: str | None = None  # adresse à laquelle l'ADV l'a ENVOYÉ (None = brouillon)
    sent_at: datetime | None = None


# Champs que l'ADV peut corriger, et comment convertir le texte qu'elle tape.
_TEXT_FIELDS = {"customer_name", "customer_code", "document_number"}
_DATE_FIELDS = {"order_date", "requested_delivery_date"}
_MONEY_FIELDS = {"total_ht", "total_ttc"}
_LINE_TEXT_FIELDS = {"product_code", "description"}
_LINE_NUMBER_FIELDS = {"quantity", "unit_price", "vat_rate", "line_total"}
_LINE_FIELD = re.compile(r"lines\[(\d+)\]\.(\w+)")


class OrderReview(BaseModel):
    model_config = _CONFIG

    id: str
    source: str  # nom du fichier reçu
    order: PurchaseOrder
    # Problèmes trouvés à la LECTURE (valeur introuvable, texte qui s'adresse à l'IA…).
    # Ils restent tant que l'ADV n'a pas corrigé le champ ou coché « j'ai vérifié ».
    extraction_anomalies: tuple[Anomaly, ...] = ()
    stage: Stage = Stage.DRAFT
    erp_reference: str | None = None
    # Verdict du tri automatique À LA RÉCEPTION (mode observation) ; None = commande reçue
    # avant cette fonctionnalité.
    triage: Triage | None = None
    reply: CustomerReply | None = None  # dernier brouillon de mail préparé par l'assistant
    # Retirée de la liste par l'ADV (fausse commande, doublon…). Gardée en base : le journal
    # dit qui l'a supprimée et quand.
    deleted: bool = False
    # Le fichier reçu (PDF, mail…), pour l'afficher à côté de la lecture. None = ancienne
    # commande, reçue avant cette fonctionnalité.
    document_path: str | None = None
    # Commande reçue par mail : à qui répondre, et dans quel fil (Message-ID d'origine).
    customer_email: str | None = None
    mail_message_id: str | None = None
    # Valeurs absentes du document, remplies depuis le catalogue ou le tarif (affichées
    # « du catalogue » / « du tarif »). Une correction de l'ADV sur le champ les retire.
    filled: tuple[FilledValue, ...] = ()
    events: tuple[ReviewEvent, ...] = ()
    version: int = 1

    # --- Création ---------------------------------------------------------------------------

    @classmethod
    def receive(
        cls,
        *,
        id: str,
        source: str,
        order: PurchaseOrder,
        extraction_anomalies: tuple[Anomaly, ...],
        by: str,
        at: datetime,
        detail: str = "",
        triage: Triage | None = None,
    ) -> OrderReview:
        return cls(
            id=id,
            source=source,
            order=order,
            extraction_anomalies=extraction_anomalies,
            triage=triage,
            events=(ReviewEvent(at=at, by=by, action="reçue", detail=detail or source),),
        )

    # --- Lecture ----------------------------------------------------------------------------

    def check(self, settings: RuleSettings | None = None) -> OrderCheck:
        """Anomalies de lecture restantes + contrôles métier sur la commande ACTUELLE.

        Une valeur illisible est signalée une fois : on retire l'anomalie des règles
        (« quantité manquante ») sur le même champ.
        """
        unreadable = {a.field for a in self.extraction_anomalies if a.code == "UNREADABLE_VALUE"}
        rules = check_order(self.order, settings).anomalies
        kept = tuple(a for a in rules if a.field not in unreadable)
        return OrderCheck(order=self.order, anomalies=self.extraction_anomalies + kept)

    @property
    def filled_sources(self) -> dict[str, str]:
        """Champ → d'où vient la valeur remplie (« catalogue », « tarif »), pour l'écran."""
        return {value.field: value.source for value in self.filled}

    @property
    def decided(self) -> bool:
        """L'ADV a validé la commande (elle est « validée » ou « envoyée »)."""
        return self.stage is not Stage.DRAFT

    def status(self, settings: RuleSettings | None = None) -> Status:
        if self.stage is Stage.SENT:
            return Status.SENT
        if self.stage is Stage.VALIDATED:
            return Status.VALIDATED
        check = self.check(settings)
        if any(anomaly.code in REFUSAL_CODES for anomaly in check.anomalies):
            return Status.REFUSED
        return Status.READY if check.is_ready else Status.TO_FIX

    # --- Actions de l'ADV -------------------------------------------------------------------

    def correct(self, field: str, text: str, *, by: str, at: datetime) -> OrderReview:
        """Remplace la valeur d'un champ par ce que l'ADV a tapé.

        La correction efface les anomalies de LECTURE de ce champ (l'ADV a regardé le
        document) ; les contrôles métier, eux, sont recalculés et peuvent rester.
        """
        self._require_draft("corriger")
        old = self._current_text(field)
        order = self._with_value(field, text.strip())
        new = self._current_text(field, order)
        if new == old:
            return self
        return self._next(
            order=order,
            extraction_anomalies=tuple(a for a in self.extraction_anomalies if a.field != field),
            filled=tuple(f for f in self.filled if f.field != field),
            event=ReviewEvent(
                at=at, by=by, action="correction", detail=f"{field} : « {old} » → « {new} »"
            ),
        )

    def mark_reply_sent(
        self, *, to: str, subject: str, body: str, by: str, at: datetime
    ) -> OrderReview:
        """Le mail au client est parti (texte final, relu et modifié par l'ADV)."""
        if self.reply is None:
            raise ReviewError("aucune réponse préparée")
        if self.reply.sent_to:
            raise ReviewError(f"réponse déjà envoyée à {self.reply.sent_to}")
        sent = self.reply.model_copy(
            update={"subject": subject, "body": body, "sent_to": to, "sent_at": at}
        )
        return self._next(
            reply=sent,
            event=ReviewEvent(
                at=at, by=by, action="réponse envoyée", detail=f"à {to} : « {subject} »"
            ),
        )

    def delete(self, *, by: str, at: datetime) -> OrderReview:
        """Retire la commande de la liste. Interdit une fois validée : elle est partie à l'ERP."""
        if self.decided:
            raise ReviewError(
                f"impossible de supprimer une commande déjà {self.stage.value} (trace ERP)"
            )
        return self._next(
            deleted=True,
            event=ReviewEvent(at=at, by=by, action="supprimée", detail="retirée de la liste"),
        )

    def with_reply(self, reply: CustomerReply, *, by: str, at: datetime) -> OrderReview:
        """Enregistre le brouillon de l'assistant (le journal dit quels outils il a utilisés)."""
        self._require_draft("préparer une réponse")
        tools = ", ".join(reply.tools_used) or "aucun"
        return self._next(
            reply=reply,
            event=ReviewEvent(
                at=at,
                by=by,
                action="réponse préparée",
                detail=f"par l'assistant (outils : {tools})",
            ),
        )

    def acknowledge(self, index: int, *, by: str, at: datetime) -> OrderReview:
        """« J'ai vérifié » sur une anomalie de lecture (ex. texte qui s'adresse à l'IA)."""
        self._require_draft("vérifier")
        if not 0 <= index < len(self.extraction_anomalies):
            raise ReviewError("cette anomalie n'existe plus (page à recharger)")
        anomaly = self.extraction_anomalies[index]
        remaining = self.extraction_anomalies[:index] + self.extraction_anomalies[index + 1 :]
        return self._next(
            extraction_anomalies=remaining,
            event=ReviewEvent(
                at=at, by=by, action="vérifiée", detail=f"{anomaly.code} : {anomaly.message}"
            ),
        )

    def approve(
        self, *, by: str, at: datetime, settings: RuleSettings | None = None
    ) -> OrderReview:
        if self.stage is not Stage.DRAFT:
            raise ReviewError(f"commande déjà {self.stage.value}")
        if self.status(settings) is Status.REFUSED:
            raise ReviewError(REFUSED_MESSAGE)
        blocking = [a for a in self.check(settings).anomalies if a.severity is Severity.BLOCKING]
        if blocking:
            raise ReviewError(
                f"impossible de valider : {len(blocking)} anomalie(s) bloquante(s) à traiter"
            )
        return self._next(
            stage=Stage.VALIDATED,
            event=ReviewEvent(at=at, by=by, action="validée", detail="validée pour l'ERP"),
        )

    def mark_sent(self, erp_reference: str, *, at: datetime) -> OrderReview:
        if self.stage is Stage.SENT and self.erp_reference == erp_reference:
            return self  # déjà fait (reprise après un arrêt) : rien à changer
        if self.stage is not Stage.VALIDATED:
            raise ReviewError("seule une commande validée peut être envoyée")
        return self._next(
            stage=Stage.SENT,
            erp_reference=erp_reference,
            event=ReviewEvent(at=at, by="erp", action="envoyée", detail=f"n° ERP {erp_reference}"),
        )

    # --- Détails ----------------------------------------------------------------------------

    def _require_draft(self, action: str) -> None:
        if self.stage is not Stage.DRAFT:
            raise ReviewError(f"impossible de {action} : commande déjà {self.stage.value}")

    def _next(self, *, event: ReviewEvent, **changes: object) -> OrderReview:
        return self.model_copy(
            update=changes | {"events": (*self.events, event), "version": self.version + 1}
        )

    def _current_text(self, field: str, order: PurchaseOrder | None = None) -> str:
        order = order or self.order
        if match := _LINE_FIELD.fullmatch(field):
            line = next((x for x in order.lines if x.line_number == int(match[1])), None)
            value = getattr(line, match[2], None)
        else:
            value = getattr(order, field, None)
        return "" if value is None else str(value)

    def _with_value(self, field: str, text: str) -> PurchaseOrder:
        """Une copie de la commande avec ``field`` = ``text`` converti (vide = None)."""
        if match := _LINE_FIELD.fullmatch(field):
            number, name = int(match[1]), match[2]
            if name not in _LINE_TEXT_FIELDS | _LINE_NUMBER_FIELDS:
                raise ReviewError(f"champ non modifiable : {field}")
            if not any(line.line_number == number for line in self.order.lines):
                raise ReviewError(f"ligne {number} inexistante")
            value = _number(text, field) if name in _LINE_NUMBER_FIELDS else (text or None)
            lines = tuple(
                line.model_copy(update={name: value}) if line.line_number == number else line
                for line in self.order.lines
            )
            return self.order.model_copy(update={"lines": lines})

        value_: object
        if field in _TEXT_FIELDS:
            value_ = text or None
        elif field in _DATE_FIELDS:
            value_ = _date(text, field)
        elif field in _MONEY_FIELDS:
            value_ = _number(text, field)
        else:
            raise ReviewError(f"champ non modifiable : {field}")
        return self.order.model_copy(update={field: value_})


def _number(text: str, field: str) -> Decimal | None:
    if not text:
        return None
    value = parse_decimal(text)
    if value is None:
        raise ReviewError(f"{field} : « {text} » n'est pas un nombre")
    return value


def _date(text: str, field: str) -> date | None:
    if not text:
        return None
    value = parse_date(text)
    if value is None:
        raise ReviewError(f"{field} : « {text} » n'est pas une date (ex. 02/11/2026)")
    return value
