from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def no_real_mailbox(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Les tests ne se connectent JAMAIS à la vraie boîte mail, même si ``.env`` la configure.

    Les variables d'environnement passent avant ``.env`` : vides ici, on reste sur le dossier.
    """
    monkeypatch.setenv("COPILOTE_IMAP_USER", "")
    monkeypatch.setenv("COPILOTE_MAIL_POLL_MINUTES", "0")
    # Ni les vrais comptes ADV, ni la vraie clé de session.
    monkeypatch.setenv("COPILOTE_USERS_PATH", str(tmp_path / "users.json"))
    monkeypatch.setenv("COPILOTE_SESSION_SECRET_PATH", str(tmp_path / "session_secret"))
