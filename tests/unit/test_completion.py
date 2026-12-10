"""Compléter les cases vides depuis le catalogue et le tarif (par le code, jamais le LLM)."""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from app.adapters.persistence.sqlite_reviews import SqliteReviewRepository
from app.application.review_order import ReviewService
from app.domain.catalogue import Product
from app.domain.completion import CATALOGUE, TARIFF, complete_order, matching_products
from app.domain.customers import CustomerProfile
from app.domain.rules import RuleSettings
from tests.fixtures.orders import make_line, make_order
from tests.unit.test_review_service import Setup, outcome_for

PRODUCTS = {
    p.code: p
    for p in (
        Product(code="P004", name="Café 250 g", vat_rate=Decimal("5.5")),
        Product(code="P012", name="Café grains 1 kg", vat_rate=Decimal("5.5")),
        Product(code="P019", name="Lessive 2 L", vat_rate=Decimal("20")),
        Product(code="P002", name="Eau 1,5 L", vat_rate=Decimal("5.5")),
    )
}
CUSTOMER = CustomerProfile(code="C-1", name="Épicerie Martin", prices={"P019": Decimal("3.20")})
SETTINGS = RuleSettings(catalogue=PRODUCTS, customer=CUSTOMER, customers_known=True)


def line(**values: str | None):  # type: ignore[no-untyped-def]
    base: dict[str, str | None] = {
        "product_code": None,
        "description": None,
        "quantity": "10",
        "unit_price": None,
        "vat_rate": None,
        "line_total": None,
    }
    return make_line(1, **(base | values))  # type: ignore[arg-type]


def complete(*lines):  # type: ignore[no-untyped-def]
    return complete_order(make_order(*lines), SETTINGS)


def test_missing_vat_comes_from_the_catalogue_and_is_labelled() -> None:
    result = complete(line(product_code="P019", unit_price="3.20"))

    assert result.order.lines[0].vat_rate == Decimal("20")
    assert ("lines[1].vat_rate", CATALOGUE) in [(f.field, f.source) for f in result.filled]


def test_missing_price_comes_from_the_customer_tariff() -> None:
    result = complete(line(product_code="P019"))

    assert result.order.lines[0].unit_price == Decimal("3.20")
    assert ("lines[1].unit_price", TARIFF) in [(f.field, f.source) for f in result.filled]


def test_a_value_written_by_the_customer_is_never_replaced() -> None:
    result = complete(
        line(product_code="P019", description="Lessive", unit_price="9.99", vat_rate="5.5")
    )

    assert result.order.lines[0].unit_price == Decimal("9.99")  # ≠ tarif : les règles jugent
    assert result.order.lines[0].vat_rate == Decimal("5.5")
    assert result.filled == ()


def test_the_quantity_is_never_guessed() -> None:
    result = complete(line(product_code="P019", quantity=None))

    assert result.order.lines[0].quantity is None


def test_a_designation_matching_one_product_gives_its_reference_to_check() -> None:
    result = complete(line(description="café moulu 250g"))

    assert result.order.lines[0].product_code == "P004"
    assert result.order.lines[0].vat_rate == Decimal("5.5")
    [anomaly] = result.anomalies
    assert anomaly.code == "PRODUCT_CODE_DEDUCED"
    assert anomaly.severity.value == "avertissement"


def test_a_designation_matching_several_products_must_be_asked_to_the_customer() -> None:
    result = complete(line(description="Café"))

    assert result.order.lines[0].product_code is None
    [anomaly] = result.anomalies
    assert anomaly.code == "AMBIGUOUS_PRODUCT"
    assert anomaly.severity.value == "bloquant"
    assert "P004" in anomaly.message
    assert "P012" in anomaly.message


def test_an_unknown_designation_is_left_to_the_business_rules() -> None:
    result = complete(line(description="Chocolat noir"))

    assert result.order.lines[0].product_code is None
    assert result.anomalies == ()


def test_matching_ignores_accents_case_and_decimal_separators() -> None:
    assert [p.code for p in matching_products("EAU 1.5 l", PRODUCTS.values())] == ["P002"]


def test_the_review_shows_what_was_filled_and_a_correction_removes_the_label(
    tmp_path: Path,
) -> None:
    class Catalogue:
        def all(self) -> list[Product]:
            return list(PRODUCTS.values())

    setup = Setup(tmp_path)
    order = make_order(
        line(product_code="P019", description="Lessive", unit_price="3.20"),
        customer_name="Inconnu",
    )
    service = ReviewService(
        read=lambda path: outcome_for(order),
        repository=SqliteReviewRepository(tmp_path / "reviews.db"),
        erp=setup.erp,
        catalogue=Catalogue(),
    )

    review = service.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")

    assert review.filled_sources == {"lines[1].vat_rate": CATALOGUE}
    assert "complétée" in review.events[0].detail
    corrected = review.correct(
        "lines[1].vat_rate", "5.5", by="adv", at=datetime(2026, 12, 10, tzinfo=UTC)
    )
    assert corrected.filled == ()
