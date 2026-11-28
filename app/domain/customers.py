"""Le profil d'un client : son tarif et ses conditions (les « chiffres » des règles).

La LOGIQUE des contrôles est dans ``rules.py`` ; ici, seulement les données propres à chaque
client, lues depuis la configuration (``config/clients.json``).
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from app.domain.models import PurchaseOrder


class CustomerProfile(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str  # code client, ex. "C-201"
    name: str  # raison sociale, ex. "Épicerie du Quartier"
    prices: dict[str, Decimal] = Field(default_factory=dict)  # référence → prix HT convenu
    min_order_ht: Decimal | None = None  # minimum de commande HT
    blocked: str | None = None  # motif si le client est bloqué (ex. impayés), sinon None


def _simple(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    return " ".join("".join(c for c in text if not unicodedata.combining(c)).casefold().split())


def find_customer(
    profiles: Iterable[CustomerProfile], order: PurchaseOrder
) -> CustomerProfile | None:
    """Le profil du client de la commande : par code client, sinon par nom.

    Le nom est comparé sans accents ni majuscules, et peut être plus long sur la commande :
    « Épicerie du Quartier (Client Pro) » correspond au profil « Épicerie du Quartier ».
    """
    profiles = list(profiles)
    if order.customer_code:
        for profile in profiles:
            if _simple(profile.code) == _simple(order.customer_code):
                return profile
    if order.customer_name:
        for profile in profiles:
            if _simple(profile.name) in _simple(order.customer_name):
                return profile
    return None
