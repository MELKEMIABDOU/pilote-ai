"""Repérer une commande déjà reçue (audit M1) : sinon, double saisie dans l'ERP.

Cas courant : le client envoie la même commande par mail, puis en PDF, ou la renvoie le
lendemain « au cas où ». Deux commandes sont un doublon possible si elles ont le même client
ET :
- le même n° de commande du client ; ou
- si l'une des deux n'a PAS de n° : exactement les mêmes lignes (références et quantités).
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable

from app.domain.models import Anomaly, PurchaseOrder, Severity
from app.domain.review import OrderReview

DUPLICATE_CODE = "DUPLICATE_ORDER"


def _simple(text: str | None) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(char for char in text if not unicodedata.combining(char))
    return " ".join(text.casefold().split())


def _customer(order: PurchaseOrder) -> str:
    return _simple(order.customer_code) or _simple(order.customer_name)


def _lines(order: PurchaseOrder) -> tuple[tuple[str, str], ...]:
    return tuple(
        sorted(
            (_simple(line.product_code), str(line.quantity.normalize()))
            for line in order.lines
            if line.product_code and line.quantity is not None
        )
    )


def is_duplicate(order: PurchaseOrder, other: PurchaseOrder) -> bool:
    customer = _customer(order)
    if not customer or customer != _customer(other):
        return False
    number, other_number = _simple(order.document_number), _simple(other.document_number)
    if number and other_number:
        # Deux n° différents = deux commandes, même avec les mêmes lignes (un client
        # recommande souvent la même chose chaque semaine).
        return number == other_number
    lines = _lines(order)
    return bool(lines) and lines == _lines(other)


def duplicate_anomaly(order: PurchaseOrder, others: Iterable[OrderReview]) -> Anomaly | None:
    """Une alerte BLOQUANTE si une commande déjà reçue (non supprimée) ressemble à celle-ci."""
    for other in others:
        if other.deleted or not is_duplicate(order, other.order):
            continue
        received = other.events[0].at.strftime("%d/%m/%Y %H:%M") if other.events else "?"
        return Anomaly(
            code=DUPLICATE_CODE,
            severity=Severity.BLOCKING,
            field="document",
            message=(
                f"Doublon possible : même commande que « {other.source} » reçue le {received}"
                f" (statut : {other.stage.value}). Supprimez celle-ci si c'est un doublon, "
                "sinon cliquez « J'ai vérifié »."
            ),
        )
    return None
