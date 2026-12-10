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
import threading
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


class LoginLimiter:
    """Bloque un identifiant après trop d'échecs de connexion (audit S2 : force brute).

    Clé = identifiant + adresse de l'ordinateur. En mémoire : un redémarrage remet à zéro.
    """

    def __init__(
        self,
        *,
        max_failures: int = 5,
        window_seconds: float = 15 * 60,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max = max_failures
        self._window = window_seconds
        self._clock = clock
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, key: str) -> list[float]:
        now = self._clock()
        recent = [t for t in self._failures.get(key, []) if now - t < self._window]
        self._failures[key] = recent
        return recent

    def wait_seconds(self, key: str) -> int:
        """0 si l'essai est permis, sinon les secondes à attendre."""
        with self._lock:
            recent = self._recent(key)
            if len(recent) < self._max:
                return 0
            return int(self._window - (self._clock() - recent[0])) + 1

    def failure(self, key: str) -> None:
        with self._lock:
            self._recent(key).append(self._clock())

    def success(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)


def install_auth(
    app: FastAPI,
    users: JsonUserStore,
    sessions: Sessions,
    limiter: LoginLimiter | None = None,
) -> None:
    app.state.users = users
    app.state.sessions = sessions
    app.state.login_limiter = limiter or LoginLimiter()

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
