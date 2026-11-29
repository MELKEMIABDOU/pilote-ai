"""Le catalogue fournisseur dans `config/catalogue.json`, relu à chaque appel."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from app.domain.catalogue import Product
from app.domain.errors import CopiloteError

_PRODUCTS = TypeAdapter(list[Product])


class JsonCatalogue:
    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    def all(self) -> list[Product]:
        if not self._path.is_file():
            return []
        try:
            return _PRODUCTS.validate_python(json.loads(self._path.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, ValidationError) as exc:
            raise CopiloteError(f"catalogue invalide ({self._path}) : {exc}") from exc
