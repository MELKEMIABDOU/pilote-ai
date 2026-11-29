"""Comptes des utilisateurs ADV, dans ``data/users.json`` (jamais versionné).

Les mots de passe ne sont JAMAIS stockés : seulement une empreinte ``scrypt`` (lente exprès,
avec un sel aléatoire par compte), comparée en temps constant.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from app.domain.errors import CopiloteError

_SCRYPT = {"n": 2**14, "r": 8, "p": 1}
_USERNAME = re.compile(r"^[a-z0-9._-]{2,32}$")
MIN_PASSWORD_LENGTH = 10


@dataclass(frozen=True, slots=True)
class User:
    username: str  # identifiant de connexion, ex. « sarah »
    display_name: str  # nom écrit dans le journal, ex. « Sarah Martin »


def hash_password(password: str, *, salt: bytes | None = None) -> str:
    salt = salt or os.urandom(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **_SCRYPT)
    return f"scrypt${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        _, salt, _ = stored.split("$")
    except ValueError:
        return False
    return hmac.compare_digest(hash_password(password, salt=bytes.fromhex(salt)), stored)


class JsonUserStore:
    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)

    def _load(self) -> dict[str, dict[str, str]]:
        if not self._path.is_file():
            return {}
        data: dict[str, dict[str, str]] = json.loads(self._path.read_text(encoding="utf-8"))
        return data

    def has_users(self) -> bool:
        return bool(self._load())

    def add(self, username: str, display_name: str, password: str) -> User:
        username = username.strip().lower()
        if not _USERNAME.match(username):
            raise CopiloteError("identifiant : 2 à 32 caractères a-z, 0-9, « . », « - », « _ »")
        if len(password) < MIN_PASSWORD_LENGTH:
            raise CopiloteError(f"mot de passe trop court ({MIN_PASSWORD_LENGTH} caractères min.)")
        users = self._load()
        users[username] = {
            "display_name": display_name.strip(),
            "password": hash_password(password),
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(users, ensure_ascii=False, indent=2), encoding="utf-8")
        return User(username, display_name.strip())

    def get(self, username: str) -> User | None:
        entry = self._load().get(username.strip().lower())
        return None if entry is None else User(username.strip().lower(), entry["display_name"])

    def authenticate(self, username: str, password: str) -> User | None:
        entry = self._load().get(username.strip().lower())
        if entry is None:
            check_password(password, hash_password("leurre"))  # même durée : ne révèle rien
            return None
        if not check_password(password, entry["password"]):
            return None
        return User(username.strip().lower(), entry["display_name"])
