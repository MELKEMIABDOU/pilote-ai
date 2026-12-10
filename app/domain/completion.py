"""Compléter une commande avec ce que le fournisseur SAIT déjà (catalogue, tarif du client).

Fait par le CODE, jamais par le LLM : c'est une recherche dans une table, sans invention
possible. Règles :
- on ne remplit que les cases VIDES : une valeur écrite par le client n'est jamais remplacée
  (un prix différent du tarif reste une anomalie, voir ``rules.py``) ;
- chaque valeur remplie est notée (``FilledValue``) : l'écran affiche « du catalogue » ou
  « du tarif » à côté, l'ADV sait ce qui ne vient pas du document ;
- la QUANTITÉ n'est jamais devinée ;
- une désignation qui correspond à PLUSIEURS produits (« café ») n'est pas tranchée : c'est
  une anomalie bloquante, il faut demander au client.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict

from app.domain.catalogue import Product
from app.domain.models import Anomaly, PurchaseOrder, PurchaseOrderLine, Severity
from app.domain.rules import RuleSettings

CATALOGUE = "catalogue"
TARIFF = "tarif"


class FilledValue(BaseModel):
    """Une valeur absente du document, remplie par le copilote."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    field: str  # ex. "lines[2].vat_rate"
    source: str  # CATALOGUE ou TARIFF


@dataclass(frozen=True, slots=True)
class Completion:
    order: PurchaseOrder
    filled: tuple[FilledValue, ...]
    anomalies: tuple[Anomaly, ...]  # référence ambiguë, ou déduite à vérifier


def complete_order(order: PurchaseOrder, settings: RuleSettings) -> Completion:
    products = list((settings.catalogue or {}).values())
    prices = settings.customer.prices if settings.customer else {}
    filled: list[FilledValue] = []
    anomalies: list[Anomaly] = []
    lines = []
    for line in order.lines:
        prefix = f"lines[{line.line_number}]"
        changes: dict[str, object] = {}

        code = line.product_code
        if not code and line.description:
            candidates = matching_products(line.description, products)
            if len(candidates) == 1:
                code = candidates[0].code
                changes["product_code"] = code
                filled.append(FilledValue(field=f"{prefix}.product_code", source=CATALOGUE))
                anomalies.append(
                    _anomaly(
                        line,
                        "PRODUCT_CODE_DEDUCED",
                        Severity.WARNING,
                        "product_code",
                        f"référence {code} déduite de la désignation « {line.description} » "
                        f"({candidates[0].name}) : à vérifier.",
                    )
                )
            elif len(candidates) > 1:
                choices = ", ".join(f"{p.code} {p.name}" for p in candidates[:5])
                anomalies.append(
                    _anomaly(
                        line,
                        "AMBIGUOUS_PRODUCT",
                        Severity.BLOCKING,
                        "product_code",
                        f"« {line.description} » correspond à plusieurs produits ({choices}) : "
                        "demander au client la référence.",
                    )
                )

        product = (settings.catalogue or {}).get(code) if code else None
        if product is not None:
            if not line.description:
                changes["description"] = product.name
                filled.append(FilledValue(field=f"{prefix}.description", source=CATALOGUE))
            if line.vat_rate is None:
                changes["vat_rate"] = product.vat_rate
                filled.append(FilledValue(field=f"{prefix}.vat_rate", source=CATALOGUE))
        if code and line.unit_price is None and code in prices:
            changes["unit_price"] = prices[code]
            filled.append(FilledValue(field=f"{prefix}.unit_price", source=TARIFF))

        lines.append(line.model_copy(update=changes) if changes else line)
    return Completion(
        order=order.model_copy(update={"lines": tuple(lines)}),
        filled=tuple(filled),
        anomalies=tuple(anomalies),
    )


# --- Rapprocher une désignation d'un produit du catalogue -----------------------------------

# Mots qui ne disent rien du produit.
_NOISE = frozenset({"de", "du", "des", "la", "le", "les", "en", "et", "x", "a", "au", "aux"})


def _words(text: str) -> frozenset[str]:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    text = re.sub(r"(\d)([a-z])", r"\1 \2", text)  # « 250g » → « 250 g »
    text = re.sub(r"(\d),(\d)", r"\1.\2", text)  # « 1,5 l » et « 1.5 l » : même mot
    return frozenset(w for w in re.findall(r"[a-z0-9.]+", text) if w not in _NOISE)


def matching_products(description: str, products: Iterable[Product]) -> list[Product]:
    """Les produits que cette désignation peut désigner.

    1. Tous les mots de la désignation sont dans le nom du produit : « café » → tous les
       cafés ; « café 250 g » → le seul café de 250 g.
    2. Sinon, tous les mots du nom du produit sont dans la désignation : « café moulu 250g »
       → « Café 250 g ».
    """
    wanted = _words(description)
    if not wanted:
        return []
    products = list(products)
    named = [(product, _words(product.name)) for product in products]
    found = [product for product, words in named if wanted <= words]
    if not found:
        found = [product for product, words in named if words and words <= wanted]
    return found


def _anomaly(
    line: PurchaseOrderLine, code: str, severity: Severity, name: str, detail: str
) -> Anomaly:
    return Anomaly(
        code=code,
        severity=severity,
        message=f"Ligne {line.line_number} : {detail}",
        field=f"lines[{line.line_number}].{name}",
        line_number=line.line_number,
        detail=detail,
    )
