"""Le catalogue du fournisseur : les produits qu'il VEND (et leur taux de TVA).

Différent du tarif d'un client (``customers.py``) : un produit peut être au catalogue sans
prix négocié pour un client donné. Un produit absent du catalogue, lui, n'existe pas chez
le fournisseur : la commande ne peut pas être saisie telle quelle.
"""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, ConfigDict


class Product(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str  # référence, ex. "P006"
    name: str  # désignation, ex. "Riz 1 kg"
    category: str = ""
    vat_rate: Decimal  # en %, ex. Decimal("5.5")
