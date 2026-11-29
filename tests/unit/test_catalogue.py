"""Catalogue fournisseur : produit inconnu (bloquant), TVA différente du catalogue."""

from decimal import Decimal
from pathlib import Path

from app.adapters.persistence.json_catalogue import JsonCatalogue
from app.adapters.persistence.json_customers import JsonCustomerDirectory
from app.application.rule_settings import rule_settings_for
from app.domain.catalogue import Product
from app.domain.customers import CustomerProfile
from app.domain.models import PurchaseOrder
from app.domain.rules import RuleSettings, check_order
from tests.fixtures.orders import make_line, make_order

CATALOGUE = {
    "P006": Product(code="P006", name="Riz 1 kg", vat_rate=Decimal("5.5")),
    "P019": Product(code="P019", name="Lessive 2 L", vat_rate=Decimal("20")),
}


def codes(order: PurchaseOrder, customer: CustomerProfile | None = None) -> list[str]:
    rules = RuleSettings(
        catalogue=CATALOGUE, customer=customer, customers_known=customer is not None
    )
    return [a.code for a in check_order(order, rules).anomalies]


def test_products_of_the_catalogue_with_the_right_vat_are_fine() -> None:
    assert codes(make_order()) == []


def test_a_product_that_the_supplier_does_not_sell_blocks_the_order() -> None:
    # Le bon de commande « glace millénaire » généré par IA.
    order = make_order(make_line(product_code="ARC-904"), total_ht="185.00", total_ttc=None)

    check = check_order(order, RuleSettings(catalogue=CATALOGUE))

    [anomaly] = check.anomalies
    assert anomaly.code == "UNKNOWN_PRODUCT"
    assert anomaly.message == (
        "Ligne 1 (Riz 1 kg) : produit ARC-904 pas vendu par le magasin (absent du catalogue)."
    )
    assert not check.is_ready


def test_a_vat_rate_different_from_the_catalogue_blocks_the_order() -> None:
    order = make_order(make_line(vat_rate="20"), total_ht="185.00", total_ttc=None)

    assert codes(order) == ["VAT_NOT_CATALOGUE"]  # le riz est à 5,5 %


def test_an_unknown_vat_rate_is_reported_once() -> None:
    order = make_order(make_line(vat_rate="19.6"), total_ht="185.00", total_ttc=None)

    assert codes(order) == ["UNKNOWN_VAT_RATE"]  # pas en plus « ≠ catalogue »


def test_an_unknown_product_is_not_reported_twice_with_the_tariff() -> None:
    profile = CustomerProfile(code="C-118", name="Épicerie Martin", prices={})
    order = make_order(make_line(product_code="ARC-904"), total_ht="185.00", total_ttc=None)

    assert codes(order, customer=profile) == ["UNKNOWN_PRODUCT"]


def test_without_a_catalogue_file_there_is_no_catalogue_check(tmp_path: Path) -> None:
    settings = rule_settings_for(make_order(), None, JsonCatalogue(tmp_path / "absent.json"))

    assert settings.catalogue is None


def test_the_demo_catalogue_matches_the_tariffs() -> None:
    products = {p.code for p in JsonCatalogue(Path("config/catalogue.json")).all()}
    priced = {
        code
        for profile in JsonCustomerDirectory(Path("config/clients.json")).all()
        for code in profile.prices
    }

    assert len(products) == 20
    assert priced <= products  # aucun prix client pour un produit qui n'existe pas
