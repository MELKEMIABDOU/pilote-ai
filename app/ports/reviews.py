"""Contrats du stockage des revues et de l'ERP."""

from __future__ import annotations

from typing import Protocol

from app.domain.models import PurchaseOrder
from app.domain.review import OrderReview


class ReviewRepository(Protocol):
    def add(self, review: OrderReview) -> None:
        """Enregistre une NOUVELLE revue."""
        ...

    def get(self, review_id: str) -> OrderReview | None: ...

    def save(self, review: OrderReview, *, expected_version: int) -> None:
        """Remplace la revue SI personne ne l'a modifiée depuis ``expected_version``.

        Sinon ``ConflictError`` : c'est ce qui empêche deux validations simultanées
        (double clic, deux onglets) de passer toutes les deux.
        """
        ...

    def all(self) -> list[OrderReview]:
        """Toutes les revues, les plus récentes d'abord."""
        ...


class ERP(Protocol):
    def submit(self, order: PurchaseOrder, *, idempotency_key: str) -> str:
        """Crée la commande dans l'ERP et renvoie son n° ERP.

        IDEMPOTENT : rappeler avec la même clé ne crée PAS une 2ᵉ commande, cela renvoie le
        même n°. C'est ce qui permet de réessayer sans risque après une panne.
        """
        ...
