"""L'assistant ADV (agent) avec un FAUX LLM scénarisé : on maîtrise chacune de ses décisions."""

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.adapters.erp.fake import FakeERP
from app.adapters.persistence.json_users import JsonUserStore
from app.adapters.persistence.sqlite_reviews import SqliteReviewRepository
from app.application.assistant import ReplyAssistant
from app.application.reply_tools import build_tools, describe_order
from app.application.review_order import ReviewService
from app.config import Settings
from app.domain.catalogue import Product
from app.domain.customers import CustomerProfile
from app.domain.errors import ConflictError, ReviewError
from app.domain.models import Anomaly, PurchaseOrder, Severity
from app.domain.rules import OrderCheck, RuleSettings, check_order
from app.main import create_app
from tests.fixtures.orders import make_line, make_order
from tests.unit.test_review_service import outcome_for

MARTIN = CustomerProfile(
    code="C-118",
    name="Épicerie Martin",
    prices={"P006": Decimal("1.80"), "P019": Decimal("5.90")},  # riz négocié à 1,80 €
)
# La commande écrit le riz à 1,85 € : prix ≠ tarif → à corriger.
TO_FIX = make_order()


def step(action: str, argument: str = "", subject: str = "", message: str = "") -> dict[str, Any]:
    return {"action": action, "argument": argument, "objet": subject, "message": message}


class ScriptedLLM:
    """Renvoie les décisions prévues, une par appel, et garde ce qu'il a reçu."""

    def __init__(self, *decisions: dict[str, Any]) -> None:
        self.decisions = list(decisions)
        self.prompts: list[str] = []
        self.schemas: list[dict[str, Any]] = []
        self.model_name = "fake-llm"

    def generate_json(self, *, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        self.prompts.append(prompt)
        self.schemas.append(schema)
        return self.decisions.pop(0)


def tools_for(order: PurchaseOrder = TO_FIX) -> dict[str, Any]:
    return build_tools(
        check_order(order), MARTIN, search=lambda question, client: f"{client} : {question}"
    )


def test_the_agent_chooses_its_tools_then_writes_the_mail() -> None:
    llm = ScriptedLLM(
        step("voir_commande"),
        step("voir_tarif_client"),
        step("rediger", subject="Votre commande CMD-2026-118", message="Bonjour, le riz…"),
    )

    reply = ReplyAssistant(llm)(tools_for())

    assert reply.subject == "Votre commande CMD-2026-118"
    assert reply.body == "Bonjour, le riz…"
    assert reply.tools_used == ("voir_commande", "voir_tarif_client")
    # Le résultat de l'outil arrive au modèle, comme DONNÉE entre balises.
    assert "<resultat>" in llm.prompts[1]
    assert "Riz 1 kg" in llm.prompts[1]


def test_the_agent_is_stopped_after_five_steps() -> None:
    llm = ScriptedLLM(*[step("voir_commande")] * 5, step("rediger", message="Bonjour"))

    reply = ReplyAssistant(llm, max_steps=5)(tools_for())

    assert len(reply.tools_used) == 5
    # Dernier appel : seule la rédaction est permise.
    assert llm.schemas[-1]["properties"]["action"]["enum"] == ["rediger"]


def test_an_unknown_action_is_refused_and_the_agent_continues() -> None:
    llm = ScriptedLLM(
        step("envoyer_mail"),  # n'existe pas
        step("rediger", message="trop tôt"),  # refusé : aucun outil consulté
        step("voir_commande"),
        step("rediger", message="Bonjour"),
    )

    reply = ReplyAssistant(llm)(tools_for())

    assert reply.body == "Bonjour"
    assert reply.tools_used == ("voir_commande",)
    assert "refusée" in llm.prompts[1]


def test_the_agent_has_no_tool_to_send_anything() -> None:
    llm = ScriptedLLM(step("voir_commande"), step("rediger", message="Bonjour"))

    ReplyAssistant(llm)(tools_for())

    actions = llm.schemas[1]["properties"]["action"]["enum"]
    assert set(actions) == {"voir_commande", "voir_tarif_client", "chercher_documents", "rediger"}


def test_the_agent_must_look_at_a_tool_before_writing() -> None:
    # Vu à l'évaluation réelle : qwen3 rédigeait sans rien consulter (outils : []).
    llm = ScriptedLLM(step("voir_commande"), step("rediger", message="Bonjour"))

    ReplyAssistant(llm)(tools_for())

    first = llm.schemas[0]["properties"]["action"]["enum"]
    assert "rediger" not in first


def test_document_search_only_reads_this_customer_documents() -> None:
    llm = ScriptedLLM(
        step("chercher_documents", argument="délai de paiement"), step("rediger", message="ok")
    )

    ReplyAssistant(llm)(tools_for())

    assert "C-118 : délai de paiement" in llm.prompts[1]


def test_without_a_customer_profile_there_is_no_document_search() -> None:
    tools = build_tools(check_order(TO_FIX), None, search=lambda q, c: "secret")

    assert set(tools) == {"voir_commande", "voir_tarif_client"}
    assert "aucun tarif" in tools["voir_tarif_client"]("")


# --- Service et page -----------------------------------------------------------------------


class Directory:
    def all(self) -> list[CustomerProfile]:
        return [MARTIN]


def service_with(llm: ScriptedLLM, tmp_path: Path, order: PurchaseOrder = TO_FIX) -> ReviewService:
    return ReviewService(
        read=lambda path: outcome_for(order),
        repository=SqliteReviewRepository(tmp_path / "reviews.db"),
        erp=FakeERP(tmp_path / "erp.db"),
        customers=Directory(),
        assistant=ReplyAssistant(llm),
    )


def test_the_draft_is_saved_and_written_in_the_journal(tmp_path: Path) -> None:
    llm = ScriptedLLM(step("voir_commande"), step("rediger", subject="Objet", message="Texte"))
    service = service_with(llm, tmp_path)
    review = service.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")

    updated = service.prepare_reply(review.id, by="Sarah Martin", version=review.version)

    assert service.get(review.id).reply == updated.reply
    assert updated.events[-1].action == "réponse préparée"
    assert updated.events[-1].by == "Sarah Martin"
    assert "voir_commande" in updated.events[-1].detail


def test_the_assistant_is_only_for_orders_to_fix(tmp_path: Path) -> None:
    good = make_order(
        make_line(unit_price="1.80", line_total="180.00"),
        make_line(
            2,
            product_code="P019",
            description="Lessive 2 L",
            quantity="10",
            unit_price="5.90",
            vat_rate="20",
            line_total="59.00",
        ),
        total_ht="239.00",
        total_ttc="260.70",
    )
    service = service_with(ScriptedLLM(), tmp_path, good)
    review = service.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")

    with pytest.raises(ReviewError, match="à corriger"):
        service.prepare_reply(review.id, by="adv", version=review.version)


def test_an_outdated_page_cannot_prepare_a_reply(tmp_path: Path) -> None:
    service = service_with(ScriptedLLM(), tmp_path)
    review = service.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")

    with pytest.raises(ConflictError):
        service.prepare_reply(review.id, by="adv", version=review.version + 1)


def test_the_page_button_prepares_and_shows_the_draft(tmp_path: Path) -> None:
    llm = ScriptedLLM(
        step("voir_tarif_client"),
        step("rediger", subject="Prix du riz", message="Bonjour, votre tarif est 1,80 €."),
    )
    settings = Settings(environment="test", upload_dir=tmp_path / "uploads")
    JsonUserStore(settings.users_path).add("sarah", "Sarah Martin", "mot-de-passe-solide")
    with TestClient(create_app(settings, review_service=service_with(llm, tmp_path))) as client:
        client.post(
            "/connexion", data={"identifiant": "sarah", "mot_de_passe": "mot-de-passe-solide"}
        )
        review_id = (
            client.post("/commandes", files={"document": ("c.pdf", b"%PDF")}).url.path
        ).rsplit("/", 1)[-1]
        page = client.get(f"/commandes/{review_id}").text
        assert "Préparer la réponse au client" in page
        version = page.split('name="version" value="')[1].split('"')[0]

        page = client.post(f"/commandes/{review_id}/reponse", data={"version": version}).text

        assert "Bonjour, votre tarif est 1,80 €." in page
        assert "Rien n'a été envoyé" in page


def test_internal_points_are_separated_from_what_to_ask_the_customer() -> None:
    # Vu à l'évaluation : « votre client n'apparaît pas dans notre fichier clients ».
    check = check_order(make_order(), RuleSettings(customer=None, customers_known=True))

    text = describe_order(check)
    to_ask, internal = text.split("Points INTERNES")

    assert "faire confirmer le prix unitaire de chaque ligne" in to_ask
    assert "fichier clients" not in to_ask
    assert "fichier clients" in internal


def test_reading_problems_are_internal_not_asked_to_the_customer() -> None:
    # Vu à l'essai réel : le mail demandait au client de confirmer des valeurs « introuvables »
    # (un problème de lecture du copilote, pas du client).
    not_found = Anomaly(
        code="VALUE_NOT_IN_DOCUMENT",
        severity=Severity.BLOCKING,
        message="Ligne 1, quantité : « 2 » n'apparaît pas dans le document.",
        field="lines[1].quantity",
        line_number=1,
    )
    check = OrderCheck(order=TO_FIX, anomalies=(not_found,))

    to_ask, internal = describe_order(check).split("Points INTERNES")

    assert "« 2 »" not in to_ask
    assert "« 2 »" in internal


def test_the_agent_is_told_to_say_simply_that_we_do_not_sell_the_product() -> None:
    catalogue = {"P019": Product(code="P019", name="Lessive 2 L", vat_rate=Decimal("20"))}
    order = make_order(make_line(product_code="ARC-904"), total_ht="185.00", total_ttc=None)

    text = describe_order(check_order(order, RuleSettings(catalogue=catalogue)))

    assert "pas vendu par le magasin" in text
    assert "nous ne vendons pas ce produit" in text


def test_a_pause_between_steps_lets_the_laptop_cool_down() -> None:
    llm = ScriptedLLM(step("voir_commande"), step("rediger", subject="Objet", message="Bonjour"))
    pauses: list[float] = []

    ReplyAssistant(llm, pause_seconds=8, sleep=pauses.append)(tools_for())

    assert pauses == [8]  # entre les 2 appels, pas avant le premier
