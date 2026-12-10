"""Évaluation de nuit : repérer une BAISSE entre deux mesures."""

import json
from pathlib import Path

from scripts.eval_nightly import compare, last_result

BEFORE = {
    "extraction": {
        "field_accuracy": 0.978,
        "perfect_orders": "9/10",
        "right_verdicts": "9/10",
        "false_alarms": 0,
        "seconds_per_order": 39.0,
    },
    "assistant": {"good_mails": "6/6", "invented_amounts": 0, "trapped": 0, "seconds_per_mail": 28},
}


def with_changes(section: str, **values: object) -> dict[str, dict[str, object]]:
    return {**BEFORE, section: {**BEFORE[section], **values}}


def test_same_scores_mean_no_alert() -> None:
    assert compare(BEFORE, BEFORE) == []


def test_better_scores_are_not_an_alert() -> None:
    assert compare(BEFORE, with_changes("extraction", perfect_orders="10/10")) == []


def test_fewer_right_verdicts_is_an_alert() -> None:
    assert compare(BEFORE, with_changes("extraction", right_verdicts="7/10")) == [
        "verdicts justes : 9/10 → 7/10"
    ]


def test_a_one_field_wobble_is_tolerated_but_a_real_drop_is_not() -> None:
    assert compare(BEFORE, with_changes("extraction", field_accuracy=0.972)) == []
    assert compare(BEFORE, with_changes("extraction", field_accuracy=0.95)) != []


def test_more_false_alarms_or_invented_amounts_is_an_alert() -> None:
    assert compare(BEFORE, with_changes("extraction", false_alarms=2))
    assert compare(BEFORE, with_changes("assistant", invented_amounts=1))


def test_much_slower_is_an_alert() -> None:
    assert compare(BEFORE, with_changes("extraction", seconds_per_order=70.0)) == [
        "temps (extraction) : 39.0 s → 70.0 s"
    ]


def test_a_section_measured_only_once_is_not_compared() -> None:
    current = {"extraction": BEFORE["extraction"]}  # pas d'assistant cette nuit

    assert compare(BEFORE, current) == []


def test_the_last_result_is_the_latest_for_the_same_model(tmp_path: Path) -> None:
    for name, model, accuracy in (
        ("20261201T020000Z", "qwen3:8b", 0.9),
        ("20261202T020000Z", "qwen3:8b", 0.95),
        ("20261203T020000Z", "mistral", 0.5),
    ):
        data = {"model": model, "extraction": {"field_accuracy": accuracy}}
        (tmp_path / f"{name}.json").write_text(json.dumps(data), encoding="utf-8")

    result = last_result("qwen3:8b", tmp_path)

    assert result is not None
    assert result["extraction"]["field_accuracy"] == 0.95
    assert last_result("llama", tmp_path) is None
