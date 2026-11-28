"""Stockage des revues de commande dans SQLite (survit à un arrêt du PC).

Une revue = une ligne : son JSON complet + sa ``version``. La mise à jour ne passe que si la
version en base est celle qu'on a lue (« verrouillage optimiste ») : deux validations en
même temps → une seule réussit, l'autre reçoit ``ConflictError``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.domain.errors import ConflictError
from app.domain.review import OrderReview

_SCHEMA = """
CREATE TABLE IF NOT EXISTS reviews (
    id TEXT PRIMARY KEY,
    version INTEGER NOT NULL,
    received_at TEXT NOT NULL,
    data TEXT NOT NULL
)
"""


class SqliteReviewRepository:
    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(_SCHEMA)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        # Une connexion par opération : simple et sûr quand FastAPI appelle depuis plusieurs
        # threads. « with db » valide la transaction (ou l'annule en cas d'erreur).
        db = sqlite3.connect(self._path, timeout=10)
        try:
            with db:
                yield db
        finally:
            db.close()

    def add(self, review: OrderReview) -> None:
        received_at = review.events[0].at.isoformat() if review.events else ""
        with self._connect() as db:
            db.execute(
                "INSERT INTO reviews (id, version, received_at, data) VALUES (?, ?, ?, ?)",
                (review.id, review.version, received_at, review.model_dump_json()),
            )

    def get(self, review_id: str) -> OrderReview | None:
        with self._connect() as db:
            row = db.execute("SELECT data FROM reviews WHERE id = ?", (review_id,)).fetchone()
        return None if row is None else OrderReview.model_validate_json(row[0])

    def save(self, review: OrderReview, *, expected_version: int) -> None:
        with self._connect() as db:
            updated = db.execute(
                "UPDATE reviews SET version = ?, data = ? WHERE id = ? AND version = ?",
                (review.version, review.model_dump_json(), review.id, expected_version),
            ).rowcount
        if updated != 1:
            raise ConflictError(
                "la commande a été modifiée entre-temps (autre onglet ou double clic) : "
                "recharger la page"
            )

    def all(self) -> list[OrderReview]:
        with self._connect() as db:
            rows = db.execute("SELECT data FROM reviews ORDER BY received_at DESC").fetchall()
        return [OrderReview.model_validate_json(row[0]) for row in rows]
