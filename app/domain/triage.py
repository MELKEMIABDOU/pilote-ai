"""Tri automatique, en MODE OBSERVATION : « cette commande aurait pu passer seule ».

Le copilote donne son verdict à la RÉCEPTION de la commande, mais n'envoie rien : l'ADV
valide tout, comme avant. On compare ensuite son verdict à ce que l'ADV a fait. Quand les
commandes jugées « simples » sont validées sans aucune correction presque à chaque fois, on
pourra activer l'envoi automatique pour elles.

Une commande est « simple » si TOUT est vrai :
- aucune anomalie, même pas un avertissement ;
- le client est connu (son tarif a été vérifié) ;
- le total HT calculé est sous le plafond.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from app.domain.rules import OrderCheck, RuleSettings, format_eur

if TYPE_CHECKING:
    from app.domain.review import OrderReview

DEFAULT_MAX_TOTAL_HT = Decimal("1000")


class Triage(BaseModel):
    model_config = ConfigDict(frozen=True)

    simple: bool
    reasons: tuple[str, ...] = ()  # pourquoi elle n'est PAS simple (vide si simple)


def triage(
    check: OrderCheck, settings: RuleSettings, *, max_total_ht: Decimal = DEFAULT_MAX_TOTAL_HT
) -> Triage:
    reasons = []
    if check.anomalies:
        reasons.append(f"{len(check.anomalies)} anomalie(s)")
    if settings.customer is None:
        reasons.append("client sans tarif connu")
    total = check.order.computed_total_ht
    if total is None:
        reasons.append("total non calculable")
    elif total > max_total_ht:
        reasons.append(f"montant {format_eur(total)} > plafond {format_eur(max_total_ht)}")
    return Triage(simple=not reasons, reasons=tuple(reasons))


class ObservationStats(BaseModel):
    """Le copilote avait-il raison ? (sur les commandes déjà validées par l'ADV)"""

    model_config = ConfigDict(frozen=True)

    judged_simple: int = 0  # validées, et jugées « simples » à la réception
    confirmed: int = 0  # … validées par l'ADV SANS aucune correction : le copilote avait raison
    corrected: int = 0  # … que l'ADV a dû corriger : le copilote se serait trompé ⚠️

    @property
    def agreement(self) -> float | None:
        """Part des commandes « simples » validées sans correction (None : pas encore de donnée)."""
        return self.confirmed / self.judged_simple if self.judged_simple else None


def observation_stats(reviews: Iterable[OrderReview]) -> ObservationStats:
    judged_simple = confirmed = 0
    for review in reviews:
        if review.triage is None or not review.triage.simple:
            continue
        if not review.decided:
            continue  # pas encore validée par l'ADV
        judged_simple += 1
        if not any(event.action in {"correction", "vérifiée"} for event in review.events):
            confirmed += 1
    return ObservationStats(
        judged_simple=judged_simple, confirmed=confirmed, corrected=judged_simple - confirmed
    )
