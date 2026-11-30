"""Commande refusée : elle contient un produit que le magasin ne vend pas."""

from decimal import Decimal
from pathlib import Path

import pytest

from app.adapters.erp.fake import FakeERP
from app.adapters.persistence.sqlite_reviews import SqliteReviewRepository
from app.application.assistant import ReplyAssistant
from app.application.review_order import ReviewService
from app.cli import format_order_check
from app.domain.catalogue import Product
from app.domain.errors import ReviewError
from app.domain.review import Status
from app.domain.rules import RuleSettings, check_order
from tests.fixtures.orders import make_line, make_order
from tests.unit.test_assistant import ScriptedLLM, step
from tests.unit.test_review_service import outcome_for

PRODUCTS = [
    Product(code="P006", name="Riz 1 kg", vat_rate=Decimal("5.5")),
    Product(code="P019", name="Lessive 2 L", vat_rate=Decimal("20")),
]
GLACE = make_order(make_line(product_code="ARC-904"), total_ht="185.00", total_ttc=None)


class Catalogue:
    def all(self) -> list[Product]:
        return PRODUCTS


def service(tmp_path: Path, llm: ScriptedLLM | None = None) -> ReviewService:
    return ReviewService(
        read=lambda path: outcome_for(GLACE),
        repository=SqliteReviewRepository(tmp_path / "reviews.db"),
        erp=FakeERP(tmp_path / "erp.db"),
        catalogue=Catalogue(),
        assistant=ReplyAssistant(llm) if llm else None,
    )


def test_an_order_with_a_product_not_sold_is_refused(tmp_path: Path) -> None:
    svc = service(tmp_path)
    review = svc.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")

    assert svc.status(review) is Status.REFUSED


def test_a_refused_order_cannot_be_validated(tmp_path: Path) -> None:
    svc = service(tmp_path)
    review = svc.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")

    with pytest.raises(ReviewError, match="refusée"):
        svc.validate_and_send(review.id, by="adv", version=review.version)
    assert FakeERP(tmp_path / "erp.db").count() == 0


def test_a_misread_reference_can_be_corrected_and_the_order_is_no_longer_refused(
    tmp_path: Path,
) -> None:
    # Audit E1 : « ARC-904 » peut être une erreur de lecture ou une faute de frappe.
    svc = service(tmp_path)
    review = svc.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")
    assert svc.status(review) is Status.REFUSED

    fixed = svc.correct(
        review.id, {"lines[1].product_code": "P006"}, by="adv", version=review.version
    )

    assert svc.status(fixed) is Status.READY
    sent = svc.validate_and_send(review.id, by="adv", version=fixed.version)
    assert sent.erp_reference == "ERP-000001"


def test_the_assistant_prepares_the_reply_for_a_refused_order(tmp_path: Path) -> None:
    llm = ScriptedLLM(
        step("voir_commande"),
        step("rediger", subject="Votre commande", message="Bonjour, nous ne vendons pas ARC-904."),
    )
    svc = service(tmp_path, llm)
    review = svc.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")

    updated = svc.prepare_reply(review.id, by="adv", version=review.version)

    assert updated.reply is not None
    assert "ARC-904" in updated.reply.body
    assert "nous ne vendons pas ce produit" in llm.prompts[1]  # consigne donnée à l'agent


def test_the_terminal_report_says_refused() -> None:
    catalogue = {product.code: product for product in PRODUCTS}
    check = check_order(GLACE, RuleSettings(catalogue=catalogue))

    report = format_order_check(check, source="c.pdf", model="m", seconds=1)

    assert "⛔ REFUSÉE" in report
