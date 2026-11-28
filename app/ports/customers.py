"""Contrat de l'annuaire des clients (où sont rangés les profils : fichier, ERP, base…)."""

from __future__ import annotations

from typing import Protocol

from app.domain.customers import CustomerProfile


class CustomerDirectory(Protocol):
    def all(self) -> list[CustomerProfile]:
        """Tous les profils clients ; liste vide si aucun n'est configuré."""
        ...
