"""Regrouper les anomalies identiques pour l'affichage (« Lignes 1 à 10 : TVA absente »).

On regroupe seulement ce qui est VRAIMENT identique : même code, même gravité, même
``detail`` (le message sans « Ligne N (désignation) : », fourni par les règles). Deux
« total incohérent » avec des chiffres différents restent séparés : l'ADV en a besoin.

Affichage seulement : les règles, la validation et le journal gardent la liste complète.
"""

from __future__ import annotations

from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict

from app.domain.models import Anomaly, Severity


class AnomalyGroup(BaseModel):
    model_config = ConfigDict(frozen=True)

    code: str
    severity: Severity
    message: str  # le ``detail`` commun (sans « Ligne N (…) : »)
    line_numbers: tuple[int, ...] = ()  # vide = anomalie sur la commande entière

    @property
    def label(self) -> str:
        """« Ligne 2 : … », « Lignes 1, 4 : … », « Lignes 1 à 10 : … », ou le message seul."""
        numbers = self.line_numbers
        if not numbers:
            return self.message
        if len(numbers) == 1:
            return f"Ligne {numbers[0]} : {self.message}"
        if numbers == tuple(range(numbers[0], numbers[-1] + 1)):
            return f"Lignes {numbers[0]} à {numbers[-1]} : {self.message}"
        return f"Lignes {', '.join(map(str, numbers))} : {self.message}"


def group_anomalies(anomalies: Iterable[Anomaly]) -> list[AnomalyGroup]:
    """Les anomalies regroupées, dans l'ordre de leur première apparition."""
    # Un dict garde l'ordre d'insertion : le premier groupe affiché est celui de la première
    # anomalie (les contrôles sont déjà rangés dans un ordre utile pour l'ADV).
    groups: dict[tuple[str, Severity, str], list[int]] = {}
    for anomaly in anomalies:
        if anomaly.line_number is None:
            # Anomalie sur la commande entière : jamais regroupée (clé unique = son message).
            groups.setdefault((anomaly.code, anomaly.severity, anomaly.message), [])
            continue
        message = anomaly.detail or anomaly.message
        numbers = groups.setdefault((anomaly.code, anomaly.severity, message), [])
        if anomaly.line_number not in numbers:
            numbers.append(anomaly.line_number)
    return [
        AnomalyGroup(code=code, severity=severity, message=message, line_numbers=tuple(numbers))
        for (code, severity, message), numbers in groups.items()
    ]
