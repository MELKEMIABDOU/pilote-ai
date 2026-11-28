"""Un FAUX ERP, pour développer sans ERP réel (le vrai remplacera ce seul fichier).

Il fait ce qu'un vrai ERP doit garantir : la clé d'idempotence est UNIQUE en base, donc
envoyer deux fois la même commande ne crée qu'une commande ERP.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from app.domain.models import PurchaseOrder

_SCHEMA = """
CREATE TABLE IF NOT EXISTS erp_orders (
    reference INTEGER PRIMARY KEY AUTOINCREMENT,
    idempotency_key TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    data TEXT NOT NULL
)
"""


class FakeERP:
    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._path, timeout=10)

    def submit(self, order: PurchaseOrder, *, idempotency_key: str) -> str:
        # isolation_level=None + BEGIN IMMEDIATE : on prend le verrou d'écriture AVANT de lire,
        # donc deux envois simultanés de la même clé ne peuvent pas tous les deux « ne rien
        # trouver » puis insérer.
        db = sqlite3.connect(self._path, timeout=10, isolation_level=None)
        try:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute(
                "SELECT reference FROM erp_orders WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            if row is None:  # première fois : on crée la commande
                cursor = db.execute(
                    "INSERT INTO erp_orders (idempotency_key, created_at, data) VALUES (?, ?, ?)",
                    (idempotency_key, datetime.now(UTC).isoformat(), order.model_dump_json()),
                )
                reference = cursor.lastrowid
            else:  # déjà reçue : on renvoie le même n°, sans rien créer
                (reference,) = row
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        finally:
            db.close()
        return f"ERP-{reference:06d}"

    def count(self) -> int:
        """Nombre de commandes dans l'ERP (pour les tests et la démo)."""
        db = self._connect()
        try:
            (total,) = db.execute("SELECT COUNT(*) FROM erp_orders").fetchone()
        finally:
            db.close()
        return int(total)
