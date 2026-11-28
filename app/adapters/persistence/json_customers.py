"""Les profils clients dans un fichier JSON (``config/clients.json``).

Simple à modifier à la main. Relu à chaque appel : une modification du tarif est prise en
compte sans redémarrer. Plus tard, le vrai ERP pourra fournir les tarifs à la place.
"""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from app.domain.customers import CustomerProfile
from app.domain.errors import CopiloteError

_PROFILES = TypeAdapter(list[CustomerProfile])


class JsonCustomerDirectory:
    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    def all(self) -> list[CustomerProfile]:
        if not self._path.is_file():
            return []
        try:
            return _PROFILES.validate_python(json.loads(self._path.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, ValidationError) as exc:
            raise CopiloteError(f"fichier clients invalide ({self._path}) : {exc}") from exc
