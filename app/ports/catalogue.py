"""Contrat du catalogue fournisseur (fichier aujourd'hui, ERP plus tard)."""

from __future__ import annotations

from typing import Protocol

from app.domain.catalogue import Product


class Catalogue(Protocol):
    def all(self) -> list[Product]:
        """Tous les produits vendus ; liste vide si aucun catalogue n'est configuré."""
        ...
