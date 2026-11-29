"""Boîte de réception = un DOSSIER de fichiers .eml (``data/inbox/``).

Pour tester et faire une démo sans internet : on y dépose les emails (Outlook et Thunderbird
savent « enregistrer sous .eml »). Après traitement : le mail part dans ``traités/`` ; en cas
d'erreur dans ``erreurs/``, avec un fichier ``.txt`` qui explique pourquoi.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from app.adapters.mail.parsing import parse_mail
from app.ports.inbox import IncomingMail


class FolderInbox:
    def __init__(self, inbox_dir: str | Path, work_dir: str | Path) -> None:
        self._inbox = Path(inbox_dir)
        self._work = Path(work_dir)  # où les pièces jointes sont enregistrées pour être lues

    def fetch(self) -> list[IncomingMail]:
        self._inbox.mkdir(parents=True, exist_ok=True)
        return [
            parse_mail(path.read_bytes(), work_dir=self._work, ref=str(path), name=path.name)
            for path in sorted(self._inbox.glob("*.eml"))
        ]

    def mark_done(self, mail: IncomingMail) -> None:
        self._move(mail, "traités")

    def mark_failed(self, mail: IncomingMail, reason: str) -> None:
        target = self._move(mail, "erreurs")
        target.with_suffix(".txt").write_text(reason, encoding="utf-8")

    def _move(self, mail: IncomingMail, folder: str) -> Path:
        source = Path(mail.ref)
        target_dir = self._inbox / folder
        target_dir.mkdir(exist_ok=True)
        target = target_dir / source.name
        shutil.move(source, target)
        return target
