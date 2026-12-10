"""Profil client : tarif, minimum de commande, client bloqué."""

import json
from decimal import Decimal
from pathlib import Path

import pytest

from app.adapters.persistence.json_customers import JsonCustomerDirectory
from app.domain.customers import CustomerProfile, find_customer
from app.domain.errors import CopiloteError
from app.domain.models import PurchaseOrder
from app.domain.rules import RuleSettings, check_order
from tests.fixtures.orders import LESSIVE, make_line, make_order

# Tarif du client de make_order() : riz 1,85 €, lessive 5,90 €.
MARTIN = CustomerProfile(
    code="C-118",
    name="Épicerie Martin",
    prices={"P006": Decimal("1.85"), "P019": Decimal("5.90")},
)


def codes(order: PurchaseOrder, profile: CustomerProfile | None, known: bool = True) -> list[str]:
    settings = RuleSettings(customer=profile, customers_known=known)
    return [a.code for a in check_order(order, settings).anomalies]


def test_an_order_at_the_agreed_prices_is_fine() -> None:
    assert codes(make_order(), MARTIN) == []


def test_a_price_different_from_the_tariff_blocks_the_order() -> None:
    order = make_order(
        make_line(unit_price="1.95", line_total="195.00"), total_ht="195.00", total_ttc=None
    )

    check = check_order(order, RuleSettings(customer=MARTIN, customers_known=True))

    [anomaly] = check.anomalies
    assert anomaly.code == "PRICE_NOT_TARIFF"
    assert anomaly.message == "Ligne 1 (Riz 1 kg) : prix 1,95 € ≠ tarif du client 1,85 €."
    assert not check.is_ready


def test_a_product_missing_from_the_tariff_is_a_warning() -> None:
    order = make_order(
        make_line(product_code="P999", unit_price="1.85"), total_ht="185.00", total_ttc=None
    )

    assert codes(order, MARTIN) == ["NOT_IN_TARIFF"]


def test_an_order_below_the_minimum_is_a_warning() -> None:
    profile = MARTIN.model_copy(update={"min_order_ht": Decimal("300")})

    assert codes(make_order(), profile) == ["BELOW_MINIMUM_ORDER"]  # 244,00 € < 300,00 €


def test_a_blocked_customer_blocks_the_order() -> None:
    profile = MARTIN.model_copy(update={"blocked": "impayés"})

    assert codes(make_order(), profile) == ["CUSTOMER_BLOCKED"]


def test_an_unknown_customer_is_a_warning_only_when_a_customer_file_exists() -> None:
    assert codes(make_order(), None, known=True) == ["UNKNOWN_CUSTOMER"]
    assert codes(make_order(), None, known=False) == []  # pas de fichier clients : rien


def test_the_customer_is_found_by_code_then_by_name() -> None:
    other = CustomerProfile(code="C-201", name="Épicerie du Quartier")
    by_name = make_order(customer_name="EPICERIE DU QUARTIER (Client Pro)")
    by_code = make_order().model_copy(update={"customer_code": "c-118"})

    assert find_customer([MARTIN, other], by_name) == other  # sans accents, nom plus long
    assert find_customer([MARTIN, other], by_code) == MARTIN
    assert find_customer([MARTIN, other], make_order(customer_name="Inconnu")) is None


def test_the_customer_file_is_read_with_exact_prices(tmp_path: Path) -> None:
    path = tmp_path / "clients.json"
    path.write_text(
        json.dumps([{"code": "C-118", "name": "Épicerie Martin", "prices": {"P006": "1.85"}}]),
        encoding="utf-8",
    )

    [profile] = JsonCustomerDirectory(path).all()

    assert profile.prices["P006"] == Decimal("1.85")
    assert JsonCustomerDirectory(tmp_path / "absent.json").all() == []


def test_an_invalid_customer_file_gives_a_clear_error(tmp_path: Path) -> None:
    path = tmp_path / "clients.json"
    path.write_text('[{"code": "C-1"}]', encoding="utf-8")  # « name » manquant

    with pytest.raises(CopiloteError, match="fichier clients invalide"):
        JsonCustomerDirectory(path).all()


def test_the_demo_customer_file_is_valid() -> None:
    profiles = JsonCustomerDirectory(Path("config/clients.json")).all()

    assert {p.code for p in profiles} >= {"C-201", "C-118"}


def test_lessive_fixture_matches_the_demo_tariff() -> None:
    # Garde-fou : le tarif de démo d'Épicerie Martin correspond aux commandes de test.
    [martin] = [
        p for p in JsonCustomerDirectory(Path("config/clients.json")).all() if p.code == "C-118"
    ]
    assert martin.prices["P019"] == Decimal(LESSIVE["unit_price"])


def test_a_short_profile_name_no_longer_matches_every_customer() -> None:
    # Audit E2 : avant, un profil « Épicerie » correspondait à toutes les épiceries.
    short = CustomerProfile(code="C-1", name="Épicerie")
    martin = CustomerProfile(code="C-2", name="Épicerie Martin")

    assert find_customer([short], make_order(customer_name="Superette Épicerie Dupont")) is None
    assert find_customer([short, martin], make_order(customer_name="Épicerie Martin")) == martin


def test_the_most_precise_profile_wins() -> None:
    martin = CustomerProfile(code="C-2", name="Épicerie Martin")
    martin_fils = CustomerProfile(code="C-3", name="Épicerie Martin Fils")

    order = make_order(customer_name="Épicerie Martin Fils (siège)")

    assert find_customer([martin, martin_fils], order) == martin_fils


def test_two_profiles_with_the_same_name_make_the_customer_ambiguous() -> None:
    first = CustomerProfile(code="C-2", name="Épicerie Martin")
    second = CustomerProfile(code="C-9", name="EPICERIE MARTIN")

    assert find_customer([first, second], make_order(customer_name="Épicerie Martin")) is None


def test_a_name_that_only_starts_like_a_profile_is_not_that_customer() -> None:
    profile = CustomerProfile(code="C-2", name="Épicerie Mart")

    assert find_customer([profile], make_order(customer_name="Épicerie Martin")) is None
