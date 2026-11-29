"""Les réglages des règles pour UNE commande : tarif de son client + catalogue fournisseur.

Un seul endroit, utilisé par la page ADV et par la commande ``controler`` : les deux
appliquent exactement les mêmes contrôles.
"""

from __future__ import annotations

from app.domain.customers import find_customer
from app.domain.models import PurchaseOrder
from app.domain.rules import RuleSettings
from app.ports.catalogue import Catalogue
from app.ports.customers import CustomerDirectory


def rule_settings_for(
    order: PurchaseOrder,
    customers: CustomerDirectory | None,
    catalogue: Catalogue | None,
) -> RuleSettings:
    profiles = customers.all() if customers else []
    products = catalogue.all() if catalogue else []
    return RuleSettings(
        customer=find_customer(profiles, order),
        customers_known=bool(profiles),
        # Catalogue vide ou absent : pas de contrôle (sinon tout serait « inconnu »).
        catalogue={product.code: product for product in products} or None,
    )
