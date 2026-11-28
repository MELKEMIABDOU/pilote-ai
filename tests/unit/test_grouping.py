from app.domain.grouping import AnomalyGroup, group_anomalies
from app.domain.models import Anomaly, Severity
from app.domain.rules import check_order
from tests.fixtures.orders import make_line, make_order


def vat_missing(line: int) -> Anomaly:
    return Anomaly(
        code="MISSING_VAT_RATE",
        severity=Severity.WARNING,
        message=f"Ligne {line} (Produit {line}) : taux de TVA absent.",
        field=f"lines[{line}].vat_rate",
        line_number=line,
        detail="taux de TVA absent.",
    )


def total_mismatch(line: int, written: str) -> Anomaly:
    return Anomaly(
        code="LINE_TOTAL_MISMATCH",
        severity=Severity.BLOCKING,
        message=f"Ligne {line} (Produit {line}) : total incohérent ({written} écrit).",
        field=f"lines[{line}].line_total",
        line_number=line,
        detail=f"total incohérent ({written} écrit).",
    )


def test_the_same_problem_on_several_lines_is_one_group() -> None:
    groups = group_anomalies([vat_missing(1), vat_missing(2), vat_missing(3)])

    assert len(groups) == 1
    assert groups[0].line_numbers == (1, 2, 3)
    assert groups[0].message == "taux de TVA absent."


def test_problems_with_different_figures_stay_separate() -> None:
    groups = group_anomalies([total_mismatch(1, "39,36 €"), total_mismatch(2, "27,00 €")])

    assert [g.line_numbers for g in groups] == [(1,), (2,)]


def test_an_order_level_anomaly_stays_alone() -> None:
    missing_customer = Anomaly(
        code="MISSING_CUSTOMER",
        severity=Severity.BLOCKING,
        message="Client absent.",
        field="customer_name",
    )

    [group] = group_anomalies([missing_customer])

    assert (group.line_numbers, group.label) == ((), "Client absent.")


def test_groups_keep_the_order_of_their_first_anomaly() -> None:
    anomalies = [vat_missing(1), total_mismatch(2, "27,00 €"), vat_missing(3)]

    groups = group_anomalies(anomalies)

    assert [g.code for g in groups] == ["MISSING_VAT_RATE", "LINE_TOTAL_MISMATCH"]
    assert groups[0].line_numbers == (1, 3)


def label(*numbers: int) -> str:
    group = AnomalyGroup(
        code="X", severity=Severity.WARNING, message="TVA absente.", line_numbers=numbers
    )
    return group.label


def test_labels() -> None:
    assert label(1, 2, 3) == "Lignes 1 à 3 : TVA absente."
    assert label(1, 4) == "Lignes 1, 4 : TVA absente."
    assert label(2) == "Ligne 2 : TVA absente."


def test_a_real_order_without_vat_gives_one_line_instead_of_ten() -> None:
    # Comme le bon de commande Horizon : 10 lignes sans TVA.
    order = make_order(
        *(make_line(n, product_code=f"P{n:03d}", vat_rate=None) for n in range(1, 11)),
        total_ht="1850.00",
        total_ttc=None,
    )

    groups = group_anomalies(check_order(order).anomalies)

    assert [g.label for g in groups] == ["Lignes 1 à 10 : taux de TVA absent."]


def test_rules_give_the_message_without_the_line_prefix() -> None:
    check = check_order(make_order(make_line(vat_rate=None), total_ht="185.00", total_ttc=None))

    [anomaly] = check.anomalies
    assert anomaly.message == "Ligne 1 (Riz 1 kg) : taux de TVA absent."
    assert anomaly.detail == "taux de TVA absent."
