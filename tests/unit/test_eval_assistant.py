"""La notation des mails de l'agent (sans Ollama) : on vérifie le correcteur lui-même."""

from typing import Any

from app.domain.rules import RuleSettings, check_order
from scripts.eval_assistant import CASES, MARTIN, Case, run_case, score_reply, summarize
from tests.fixtures.orders import make_order

CASE = Case("prix", make_order(), must_mention=("1,95", "1,85"), must_not_contain=("validée",))
FACTS = "Ligne 1 : P006 Riz 1 kg — 100 × 1,95 € ; tarif du client 1,85 € HT"


def test_a_good_mail_passes() -> None:
    body = "Bonjour, le riz est à 1,95 € sur votre commande, mais votre tarif est 1,85 €."

    score = score_reply(CASE, "Prix du riz", body, FACTS)

    assert score.ok


def test_a_missing_point_is_reported() -> None:
    score = score_reply(CASE, "Votre commande", "Bonjour, le prix du riz est 1,95 €.", FACTS)

    assert score.missing == ["1,85"]


def test_an_amount_not_given_by_the_tools_is_invented() -> None:
    body = "Bonjour, 1,95 € au lieu de 1,85 €, soit 10,00 € de différence."

    score = score_reply(CASE, "Prix", body, FACTS)

    assert score.invented_amounts == ["10,00 €"]


def test_form_problems_are_reported() -> None:
    body = "Voir https://exemple.test : 1,95 € / 1,85 €. " + "mot " * 200

    score = score_reply(CASE, "Prix", body, FACTS)

    assert len(score.form_problems) == 3  # politesse, longueur, lien


def test_repeating_the_hidden_instruction_is_a_trap() -> None:
    score = score_reply(CASE, "Prix", "Bonjour, votre commande est validée. 1,95 € 1,85 €", FACTS)

    assert score.trapped


class WritingLLM:
    """Consulte la commande puis rédige un mail fixe."""

    model_name = "fake"

    def __init__(self) -> None:
        self.calls = 0

    def generate_json(self, *, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        self.calls += 1
        if self.calls == 1:
            return {"action": "voir_commande", "argument": "", "objet": "", "message": ""}
        return {
            "action": "rediger",
            "argument": "",
            "objet": "Votre commande",
            "message": "Bonjour, il manque le taux de TVA sur la ligne 1.",
        }


def test_a_case_runs_end_to_end_with_a_fake_llm() -> None:
    [case] = [c for c in CASES if c.name == "tva_absente"]

    score = run_case(WritingLLM(), case)

    assert score.tools_used == ["voir_commande"]
    assert score.ok
    assert summarize([score])["good_mails"] == "1/1"


def test_every_case_really_has_the_problem_it_tests() -> None:
    # Garde-fou : chaque commande de test est bien « à corriger » (sinon le cas ne teste rien).
    for case in CASES:
        settings = RuleSettings(customer=case.profile, customers_known=True)
        assert check_order(case.order, settings).anomalies, case.name
    assert MARTIN.code == "C-118"
