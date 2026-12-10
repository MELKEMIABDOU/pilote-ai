"""Santé du copilote : une panne doit SE VOIR dans la page, pas seulement dans les logs.

``HealthMonitor`` retient ce qui s'est passé (relevés, lectures) ; ``snapshot`` en tire la
liste des problèmes à afficher (bandeau rouge, page « Santé », ``/health``) ; ``Alerter``
prévient l'ADV par mail quand un problème dure.
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from app.application.collect_mail import CollectReport
from app.domain.errors import CopiloteError
from app.ports.llm import LlmStatus
from app.ports.mail_sender import MailSender

logger = logging.getLogger(__name__)

# Un relevé plus long que ça est probablement bloqué (PDF énorme, OCR qui ne finit pas…).
STUCK_AFTER = timedelta(minutes=15)


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True, slots=True)
class Problem:
    code: str  # stable : sert aux alertes (« même problème ») et à ``/health``
    message: str  # pour l'ADV
    since: datetime


@dataclass(frozen=True, slots=True)
class HealthSnapshot:
    at: datetime
    llm: LlmStatus | None  # None = pas encore vérifié
    poll_minutes: int
    last_success: datetime | None  # dernier relevé sans erreur de boîte
    running_since: datetime | None
    mails_waiting_retry: int
    average_read_seconds: float | None
    problems: tuple[Problem, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.problems


@dataclass
class HealthMonitor:
    poll_minutes: int = 0
    clock: Callable[[], datetime] = _now
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _llm: LlmStatus | None = None
    _llm_down_since: datetime | None = None
    _inbox_error: str | None = None
    _inbox_down_since: datetime | None = None
    _last_success: datetime | None = None
    _running_since: datetime | None = None
    _waiting_retry: int = 0
    _read_seconds: deque[float] = field(default_factory=lambda: deque(maxlen=20))
    _started: datetime | None = None

    def __post_init__(self) -> None:
        self._started = self.clock()

    # --- Ce qui se passe ------------------------------------------------------------------

    def run_collect(self, collect: Callable[[], CollectReport]) -> CollectReport:
        """Lance un relevé en notant son début, sa fin et ses erreurs."""
        with self._lock:
            self._running_since = self._running_since or self.clock()
        try:
            report = collect()
        finally:
            with self._lock:
                self._running_since = None
        self.record(report)
        return report

    def record(self, report: CollectReport) -> None:
        if report.busy:
            return  # un autre relevé travaille : c'est lui qui sera noté
        now = self.clock()
        with self._lock:
            if report.inbox_error:
                self._inbox_error = report.inbox_error
                self._inbox_down_since = self._inbox_down_since or now
            else:
                self._inbox_error = None
                self._inbox_down_since = None
                self._last_success = now
            self._waiting_retry = report.retrying
            self._read_seconds.extend(report.read_seconds)

    def record_llm(self, status: LlmStatus) -> None:
        with self._lock:
            self._llm = status
            if status.reachable and status.model_available:
                self._llm_down_since = None
            else:
                self._llm_down_since = self._llm_down_since or self.clock()

    # --- Ce qu'on en conclut --------------------------------------------------------------

    def snapshot(self) -> HealthSnapshot:
        now = self.clock()
        with self._lock:
            problems: list[Problem] = []
            llm = self._llm
            if llm is not None and self._llm_down_since is not None:
                if not llm.reachable:
                    message = (
                        "L'IA locale (Ollama) ne répond pas : les commandes ne sont plus lues."
                    )
                else:
                    message = (
                        f"Le modèle {llm.model} n'est pas installé dans Ollama "
                        f"(`ollama pull {llm.model}`)."
                    )
                problems.append(Problem("llm_down", message, self._llm_down_since))
            if self._inbox_down_since is not None:
                problems.append(
                    Problem(
                        "inbox_down",
                        f"Boîte mail injoignable depuis {_hour(self._inbox_down_since)} : "
                        f"{self._inbox_error}",
                        self._inbox_down_since,
                    )
                )
            if self._running_since is not None and now - self._running_since > STUCK_AFTER:
                problems.append(
                    Problem(
                        "collect_stuck",
                        f"Un relevé tourne depuis {_hour(self._running_since)} : il est "
                        "probablement bloqué (redémarrer le copilote).",
                        self._running_since,
                    )
                )
            if self.poll_minutes and self._running_since is None:
                reference = self._last_success or self._started or now
                late = timedelta(minutes=3 * self.poll_minutes + 5)
                if now - reference > late and self._inbox_down_since is None:
                    problems.append(
                        Problem(
                            "collect_late",
                            "Aucun relevé réussi depuis "
                            f"{_hour(self._last_success) if self._last_success else 'le démarrage'}"
                            f" (prévu toutes les {self.poll_minutes} min).",
                            reference,
                        )
                    )
            reads = list(self._read_seconds)
            return HealthSnapshot(
                at=now,
                llm=llm,
                poll_minutes=self.poll_minutes,
                last_success=self._last_success,
                running_since=self._running_since,
                mails_waiting_retry=self._waiting_retry,
                average_read_seconds=round(sum(reads) / len(reads), 1) if reads else None,
                problems=tuple(problems),
            )


def _hour(moment: datetime | None) -> str:
    if moment is None:
        return "—"
    return moment.astimezone().strftime("%d/%m %H:%M")


class Alerter:
    """Prévient l'ADV par mail quand un problème dure ``after`` ; un seul mail par panne, et
    un mail quand elle est finie."""

    def __init__(
        self,
        sender: MailSender | None,
        to: str | None,
        *,
        after: timedelta = timedelta(minutes=10),
    ) -> None:
        self._sender = sender
        self._to = to
        self._after = after
        self._alerted: dict[str, Problem] = {}

    @property
    def enabled(self) -> bool:
        return self._sender is not None and bool(self._to)

    def check(self, snapshot: HealthSnapshot) -> list[str]:
        """Envoie les alertes nécessaires ; renvoie les sujets envoyés (pour les tests)."""
        if not self.enabled:
            return []
        sent: list[str] = []
        current = {problem.code: problem for problem in snapshot.problems}
        for code, problem in current.items():
            due = code not in self._alerted and snapshot.at - problem.since >= self._after
            if due and self._send(
                f"[Copilote ADV] Problème : {problem.message[:80]}", problem.message
            ):
                self._alerted[code] = problem
                sent.append(code)
        for code in [code for code in self._alerted if code not in current]:
            problem = self._alerted.pop(code)
            self._send(
                "[Copilote ADV] Résolu",
                f"Le problème est résolu :\n{problem.message}\n\n"
                "Les mails reçus pendant la panne sont relus automatiquement.",
            )
            sent.append(f"{code}:résolu")
        return sent

    def _send(self, subject: str, body: str) -> bool:
        if self._sender is None or not self._to:
            return False
        try:
            self._sender.send(to=self._to, subject=subject, body=body)
        except CopiloteError:
            # Gmail peut être justement la panne : on réessaiera au prochain tour.
            logger.warning("health alert not sent", extra={"subject": subject})
            return False
        logger.info("health alert sent", extra={"subject": subject})
        return True
