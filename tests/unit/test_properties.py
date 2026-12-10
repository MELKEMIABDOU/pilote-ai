"""Tests de PROPRIÉTÉS (Hypothesis) : des centaines de cas générés, pas quelques exemples.

Une propriété est une règle qui doit être vraie pour TOUTE entrée :
- « formater un montant puis le relire redonne le même montant » ;
- « une commande aux calculs justes n'a aucune anomalie » ;
- « lire un texte quelconque ne plante jamais ».
Hypothesis cherche le contre-exemple et, s'il en trouve un, le réduit au cas le plus simple.
"""

from datetime import date
from decimal import Decimal

from hypothesis import given, settings
from hypothesis import strategies as st

from app.domain.grouping import group_anomalies
from app.domain.models import PurchaseOrder, PurchaseOrderLine, round_money
from app.domain.parsing import find_dates, parse_date, parse_decimal
from app.domain.rules import check_order, format_eur

FAST = settings(max_examples=200, deadline=None)

# Montants au centime, de 0,00 € à 9 999 999,99 €.
money = st.decimals(min_value=0, max_value=Decimal("9999999.99"), places=2)
quantities = st.integers(min_value=1, max_value=5000).map(Decimal)
unit_prices = st.decimals(min_value=Decimal("0.01"), max_value=Decimal("999.99"), places=2)
vat_rates = st.sampled_from([Decimal("20"), Decimal("10"), Decimal("5.5"), Decimal("2.1")])
days = st.dates(min_value=date(2000, 1, 1), max_value=date(2099, 12, 31))

FRENCH_MONTHS = [
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
]  # fmt: skip


# --- Conversions ----------------------------------------------------------------------------


@FAST
@given(money)
def test_a_formatted_amount_reads_back_to_the_same_amount(amount: Decimal) -> None:
    assert parse_decimal(format_eur(amount)) == amount


@FAST
@given(money, st.sampled_from([" ", " ", " ", "."]))
def test_french_thousand_separators_are_understood(amount: Decimal, separator: str) -> None:
    # « 1 234,50 », « 1 234,50 » (insécable), « 1 234,50 » (fine, Word), « 1.234,50 ».
    integer, cents = f"{amount:.2f}".split(".")
    groups = f"{int(integer):,}".replace(",", separator)
    assert parse_decimal(f"{groups},{cents} €") == amount


@FAST
@given(st.text())
def test_reading_any_text_as_a_number_never_crashes(text: str) -> None:
    result = parse_decimal(text)
    assert result is None or isinstance(result, Decimal)


@FAST
@given(days)
def test_dates_are_read_in_every_usual_format(day: date) -> None:
    assert parse_date(day.strftime("%d/%m/%Y")) == day
    assert parse_date(day.isoformat()) == day
    assert parse_date(f"{day.day} {FRENCH_MONTHS[day.month - 1]} {day.year}") == day


@FAST
@given(st.text())
def test_reading_any_text_as_a_date_never_crashes(text: str) -> None:
    result = parse_date(text)
    assert result is None or isinstance(result, date)


@FAST
@given(days, st.text(alphabet=st.characters(categories=["L", "Zs"]), max_size=30))
def test_a_date_inside_a_sentence_is_found(day: date, words: str) -> None:
    assert day in find_dates(f"{words} livraison le {day:%d/%m/%Y} merci")


# --- Règles métier --------------------------------------------------------------------------


@st.composite
def correct_orders(draw: st.DrawFn) -> PurchaseOrder:
    """Une commande dont TOUS les calculs sont justes (totaux de ligne, HT, TTC)."""
    count = draw(st.integers(min_value=1, max_value=8))
    lines = []
    for number in range(1, count + 1):
        quantity, price = draw(quantities), draw(unit_prices)
        lines.append(
            PurchaseOrderLine(
                line_number=number,
                product_code=f"P{number:03d}",  # références distinctes : pas de doublon
                description=f"Produit {number}",
                quantity=quantity,
                unit_price=price,
                vat_rate=draw(vat_rates),
                line_total=round_money(quantity * price),
            )
        )
    order = PurchaseOrder(
        customer_name="Client test",
        document_number="CMD-1",
        order_date=date(2026, 11, 2),
        requested_delivery_date=date(2026, 11, 9),
        lines=tuple(lines),
    )
    return order.model_copy(
        update={"total_ht": order.computed_total_ht, "total_ttc": order.computed_total_ttc}
    )


@FAST
@given(correct_orders())
def test_an_order_with_correct_figures_has_no_anomaly(order: PurchaseOrder) -> None:
    assert check_order(order).anomalies == ()


@FAST
@given(correct_orders(), st.data())
def test_a_wrong_line_total_is_always_caught(order: PurchaseOrder, data: st.DataObject) -> None:
    index = data.draw(st.integers(min_value=0, max_value=len(order.lines) - 1))
    line = order.lines[index]
    assert line.line_total is not None
    wrong = line.model_copy(update={"line_total": line.line_total + Decimal("0.05")})
    lines = order.lines[:index] + (wrong,) + order.lines[index + 1 :]

    codes = [a.code for a in check_order(order.model_copy(update={"lines": lines})).anomalies]

    assert "LINE_TOTAL_MISMATCH" in codes


@FAST
@given(correct_orders())
def test_grouping_never_loses_a_line(order: PurchaseOrder) -> None:
    # Toutes les lignes sans TVA : le regroupement doit garder chaque n° de ligne.
    lines = tuple(line.model_copy(update={"vat_rate": None}) for line in order.lines)
    anomalies = check_order(order.model_copy(update={"lines": lines, "total_ttc": None})).anomalies

    grouped = {n for group in group_anomalies(anomalies) for n in group.line_numbers}

    assert grouped == {a.line_number for a in anomalies if a.line_number is not None}
