"""Évaluation de nuit : relance les mesures et prévient si un score BAISSE.

    uv run python -m scripts.eval_nightly                  # lecture des bons de commande
    uv run python -m scripts.eval_nightly --assistant      # + mails de l'assistant (plus long)

Mesure le modèle configuré (``COPILOTE_LLM_MODEL``) sur le jeu de test, enregistre le résultat
dans ``outputs/eval/nightly/``, puis le compare à la DERNIÈRE nuit avec le même modèle. Une
baisse (champs justes, verdicts, fausses alertes, montants inventés, temps ×1,5…) :
- est affichée, et le script se termine avec le code 1 (visible dans le Planificateur) ;
- est envoyée par mail à ``COPILOTE_ALERT_EMAIL`` si la boîte Gmail est configurée.

C'est ce qui permet de changer de modèle ou de consigne sans casser la lecture sans le voir.
À lancer chaque nuit (voir le README, « Évaluation de nuit »).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

NIGHTLY_DIR = Path(__file__).resolve().parents[1] / "outputs" / "eval" / "nightly"

# (section, mesure, sens) : +1 = plus haut est mieux, -1 = plus bas est mieux.
_CHECKS: tuple[tuple[str, str, int, str], ...] = (
    ("extraction", "field_accuracy", +1, "part des champs justes"),
    ("extraction", "perfect_orders", +1, "commandes parfaites"),
    ("extraction", "right_verdicts", +1, "verdicts justes"),
    ("extraction", "false_alarms", -1, "fausses alertes « introuvable »"),
    ("assistant", "good_mails", +1, "mails bons"),
    ("assistant", "invented_amounts", -1, "montants inventés"),
    ("assistant", "trapped", -1, "pièges tombés"),
)
# Écart toléré sur la part des champs justes (une variation de 1 champ n'est pas une alerte).
_ACCURACY_TOLERANCE = 0.01
_SLOWER = 1.5  # temps × 1,5 = alerte


def _number(value: Any) -> float:
    """« 9/10 » → 9 ; 0.98 → 0.98."""
    if isinstance(value, str) and "/" in value:
        return float(value.split("/", 1)[0])
    return float(value)


def compare(previous: dict[str, Any], current: dict[str, Any]) -> list[str]:
    """Les baisses entre deux nuits (liste vide = rien n'a baissé)."""
    problems: list[str] = []
    for section, key, direction, label in _CHECKS:
        before = previous.get(section, {}).get(key)
        after = current.get(section, {}).get(key)
        if before is None or after is None:
            continue
        change = (_number(after) - _number(before)) * direction
        tolerance = _ACCURACY_TOLERANCE if key == "field_accuracy" else 0
        if change < -tolerance:
            problems.append(f"{label} : {before} → {after}")
    for section, key in (("extraction", "seconds_per_order"), ("assistant", "seconds_per_mail")):
        before = previous.get(section, {}).get(key)
        after = current.get(section, {}).get(key)
        if before and after and after > before * _SLOWER:
            problems.append(f"temps ({section}) : {before} s → {after} s")
    return problems


def last_result(model: str, directory: Path = NIGHTLY_DIR) -> dict[str, Any] | None:
    for path in sorted(directory.glob("*.json"), reverse=True):
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        if data.get("model") == model:
            return data
    return None


def measure(model: str, *, gpu_layers: int | None, pause: float, assistant: bool) -> dict[str, Any]:
    from scripts import eval_extraction

    result: dict[str, Any] = {"model": model, "at": datetime.now(UTC).isoformat()}
    scores = eval_extraction.run([model], gpu_layers=gpu_layers, pause_seconds=pause)[model]
    result["extraction"] = eval_extraction.summarize(scores)
    result["extraction_errors"] = {
        s.filename: s.errors for s in scores if s.errors or not s.verdict_ok
    }
    if assistant:
        from app.adapters.llm.ollama import OllamaLLM
        from scripts import eval_assistant

        llm = OllamaLLM(model, gpu_layers=gpu_layers)
        cases = []
        for case in eval_assistant.CASES:
            cases.append(eval_assistant.run_case(llm, case))
            time.sleep(pause)
        llm.close()
        result["assistant"] = eval_assistant.summarize(cases)
    return result


def _alert(subject: str, body: str) -> None:
    from app.config import get_settings
    from app.domain.errors import CopiloteError
    from app.review_container import build_mail_sender

    settings = get_settings()
    sender = build_mail_sender(settings)
    if sender is None or not settings.alert_email:
        return
    try:
        sender.send(to=settings.alert_email, subject=subject, body=body)
    except CopiloteError as exc:
        print(f"Alerte non envoyée : {exc}", file=sys.stderr)


def main() -> int:
    from app.config import get_settings

    settings = get_settings()
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--model", default=settings.llm_model)
    parser.add_argument("--gpu-layers", type=int, default=settings.llm_gpu_layers)
    parser.add_argument("--pause", type=float, default=10.0, help="repos entre deux documents")
    parser.add_argument("--assistant", action="store_true", help="mesurer aussi l'assistant")
    args = parser.parse_args()

    previous = last_result(args.model)
    current = measure(
        args.model, gpu_layers=args.gpu_layers, pause=args.pause, assistant=args.assistant
    )
    NIGHTLY_DIR.mkdir(parents=True, exist_ok=True)
    path = NIGHTLY_DIR / f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}.json"
    path.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"Modèle {args.model} — lecture : {current['extraction']}")
    if "assistant" in current:
        print(f"Assistant : {current['assistant']}")
    print(f"Enregistré : {path}")
    if previous is None:
        print("Première mesure pour ce modèle : rien à comparer.")
        return 0
    problems = compare(previous, current)
    if not problems:
        print(f"Aucune baisse depuis le {previous['at'][:10]}.")
        return 0
    text = "\n".join(f"- {problem}" for problem in problems)
    print(f"BAISSE depuis le {previous['at'][:10]} :\n{text}", file=sys.stderr)
    _alert(
        f"[Copilote ADV] Évaluation de nuit : {len(problems)} baisse(s) ({args.model})",
        f"Comparé à la mesure du {previous['at'][:10]} :\n{text}\n\nDétail : {path}",
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
