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

    Par nom (sans accents ni majuscules), le nom de la commande doit être ÉGAL au nom du
    profil, ou COMMENCER par lui suivi d'une ponctuation ou d'un espace : « Épicerie du
    Quartier (Client Pro) » → profil « Épicerie du Quartier ». Un profil « Épicerie » ne
    correspond donc plus à toutes les épiceries (audit E2).

    Plusieurs profils possibles : le nom le plus long gagne (le plus précis). Égalité entre
    deux profils : client ambigu → None (« client inconnu » : l'ADV vérifie).
    """
    profiles = list(profiles)
    if order.customer_code:
        for profile in profiles:
            if _simple(profile.code) == _simple(order.customer_code):
                return profile
    if not order.customer_name:
        return None
    name = _simple(order.customer_name)
    candidates = [p for p in profiles if _same_customer_name(_simple(p.name), name)]
    if not candidates:
        return None
    longest = max(len(_simple(p.name)) for p in candidates)
    best = [p for p in candidates if len(_simple(p.name)) == longest]
    return best[0] if len(best) == 1 else None


def _same_customer_name(profile_name: str, order_name: str) -> bool:
    if not profile_name:
        return False
    if order_name == profile_name:
        return True
    # « épicerie du quartier (client pro) » commence par « épicerie du quartier » + « ( ».
    return order_name.startswith(profile_name) and not order_name[len(profile_name)].isalnum()
