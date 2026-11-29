"""Connexion des ADV : cookie de session signé + contrôle d'accès sur TOUTES les pages.

- Le cookie contient « identifiant | expiration | signature HMAC » : impossible à fabriquer
  ou à modifier sans la clé secrète (``data/session_secret``, créée au premier lancement).
- ``HttpOnly`` : illisible par JavaScript. ``SameSite=Lax`` : un autre site ne peut pas
  envoyer de formulaire avec la session de l'ADV.
- Le contrôle est un middleware : une page ajoutée plus tard est protégée d'office.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from collections.abc import Awaitable, Callable
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import RedirectResponse

from app.adapters.persistence.json_users import JsonUserStore, User

COOKIE = "copilote_session"
PUBLIC_PATHS = {"/connexion", "/health"}


def load_secret(path: Path) -> bytes:
    """La clé de signature des sessions, créée une fois (les sessions survivent au redémarrage)."""
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_hex(32), encoding="utf-8")
    return bytes.fromhex(path.read_text(encoding="utf-8").strip())


class Sessions:
    def __init__(self, secret: bytes, *, hours: int = 12) -> None:
        self._secret = secret
        self._seconds = hours * 3600

    def _sign(self, payload: str) -> str:
        return hmac.new(self._secret, payload.encode(), hashlib.sha256).hexdigest()

    def create(self, username: str) -> str:
        payload = f"{username}|{int(time.time()) + self._seconds}"
        return f"{payload}|{self._sign(payload)}"

    def read(self, cookie: str | None) -> str | None:
        """L'identifiant de l'utilisateur, si le cookie est authentique et pas expiré."""
        if not cookie or cookie.count("|") != 2:
            return None
        username, expires, signature = cookie.split("|")
        if not hmac.compare_digest(signature, self._sign(f"{username}|{expires}")):
            return None
        if not expires.isdigit() or int(expires) < time.time():
            return None
        return username


def install_auth(app: FastAPI, users: JsonUserStore, sessions: Sessions) -> None:
    app.state.users = users
    app.state.sessions = sessions

    @app.middleware("http")
    async def require_login(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        username = sessions.read(request.cookies.get(COOKIE))
        user = users.get(username) if username else None  # compte supprimé = déconnecté
        request.state.user = user
        if user is None and request.url.path not in PUBLIC_PATHS:
            return RedirectResponse("/connexion", status_code=303)
        return await call_next(request)


def current_user(request: Request) -> User:
    user: User = request.state.user
    return user
