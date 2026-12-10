"""Tableau de bord ADV : les chiffres qui montrent ce que le copilote apporte.

Tout est calculé à partir des commandes enregistrées et de leur journal : rien n'est stocké
en plus, donc les chiffres sont toujours à jour. Le « temps gagné » est une ESTIMATION,
affichée comme telle : (minutes de saisie manuelle par commande) × commandes envoyées.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from datetime import date, timedelta

from pydantic import BaseModel, ConfigDict

from app.domain.review import OrderReview, Status
from app.domain.rules import OrderCheck
from app.domain.triage import ObservationStats, observation_stats

# Anomalies qui sont de vraies ERREURS DU CLIENT rattrapées avant l'ERP (pas des oublis de
# lecture) : c'est ce que l'ADV aurait pu laisser passer en saisissant à la main.
CAUGHT_ERRORS = {
    "LINE_TOTAL_MISMATCH",
    "ORDER_TOTAL_HT_MISMATCH",
    "ORDER_TOTAL_TTC_MISMATCH",
    "PRICE_NOT_TARIFF",
    "UNKNOWN_VAT_RATE",
    "CUSTOMER_BLOCKED",
    "DUPLICATE_PRODUCT_CODE",
    "INSTRUCTIONS_TO_AI",
    "UNKNOWN_PRODUCT",
    "VAT_NOT_CATALOGUE",
    "DUPLICATE_ORDER",
}


class Dashboard(BaseModel):
    model_config = ConfigDict(frozen=True)

    total: int
    today: int
    last_7_days: int
    by_status: dict[str, int]  # « à corriger » → 3, …
    orders_with_issues: int  # erreur repérée (prix, total, TVA, piège…) OU corrigée par l'ADV
    top_anomalies: list[tuple[str, int]]  # (code, nombre de commandes), les 5 plus fréquentes
    corrections: int  # nombre total de corrections faites par l'ADV
    replies_prepared: int  # brouillons de mail préparés par l'assistant
    sent: int
    estimated_minutes_saved: int
    observation: ObservationStats
    # Pour chaque champ : part des commandes où l'ADV a dû le corriger (la vraie mesure de la
    # lecture en production). (libellé, nombre de commandes, part), le plus corrigé d'abord.
    corrected_fields: list[tuple[str, int, float]] = []


def build_dashboard(
    rows: Iterable[tuple[OrderReview, Status, OrderCheck]],
    *,
    today: date,
    manual_minutes_per_order: int,
) -> Dashboard:
    rows = list(rows)
    received = [review.events[0].at.date() for review, _, _ in rows if review.events]
    statuses = Counter(status.value for _, status, _ in rows)
    # Une commande compte une fois par type d'anomalie (10 lignes sans TVA = 1 commande).
    anomaly_orders = Counter(
        code for _, _, check in rows for code in {a.code for a in check.anomalies}
    )
    # Erreurs rattrapées : au moment de la RÉCEPTION, donc aussi sur les commandes depuis
    # corrigées (le journal garde la trace de la correction).
    caught = sum(
        1
        for review, _, check in rows
        if {a.code for a in (*review.extraction_anomalies, *check.anomalies)} & CAUGHT_ERRORS
        or any(e.action == "correction" for e in review.events)
    )
    events = [event for review, _, _ in rows for event in review.events]
    sent = statuses.get(Status.SENT.value, 0)
    return Dashboard(
        total=len(rows),
        today=sum(day == today for day in received),
        last_7_days=sum(day > today - timedelta(days=7) for day in received),
        by_status={status.value: statuses.get(status.value, 0) for status in Status},
        orders_with_issues=caught,
        top_anomalies=anomaly_orders.most_common(5),
        corrections=sum(event.action == "correction" for event in events),
        replies_prepared=sum(event.action == "réponse préparée" for event in events),
        sent=sent,
        estimated_minutes_saved=sent * manual_minutes_per_order,
        observation=observation_stats(review for review, _, _ in rows),
        corrected_fields=corrected_fields(review for review, _, _ in rows),
    )


_FIELD_LABELS = {
    "customer_name": "client",
    "customer_code": "code client",
    "document_number": "n° de commande",
    "order_date": "date de commande",
    "requested_delivery_date": "date de livraison",
    "total_ht": "total HT",
    "total_ttc": "total TTC",
    "product_code": "référence",
    "description": "désignation",
    "quantity": "quantité",
    "unit_price": "prix unitaire",
    "vat_rate": "TVA",
    "line_total": "total de ligne",
}
_LINE_PREFIX = re.compile(r"^lines\[\d+\]\.")


def corrected_fields(reviews: Iterable[OrderReview]) -> list[tuple[str, int, float]]:
    """Une commande compte une fois par champ, même si 10 lignes ont été corrigées."""
    reviews = list(reviews)
    counts: Counter[str] = Counter()
    for review in reviews:
        fields = {
            _LINE_PREFIX.sub("", event.detail.split(" : ", 1)[0])
            for event in review.events
            if event.action == "correction"
        }
        counts.update(fields)
    total = len(reviews) or 1
    return [
        (_FIELD_LABELS.get(name, name), count, round(count / total, 3))
        for name, count in counts.most_common()
    ]
