"""Les règles de la revue ADV (domaine pur : ni base, ni web, ni LLM)."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from app.domain.errors import ReviewError
from app.domain.models import Anomaly, PurchaseOrder, Severity
from app.domain.review import OrderReview, Stage, Status
from tests.fixtures.orders import make_line, make_order

AT = datetime(2026, 11, 28, 9, 0, tzinfo=UTC)
INJECTION = Anomaly(
    code="INSTRUCTIONS_TO_AI",
    severity=Severity.BLOCKING,
    message="Le document contient un texte qui s'adresse à l'IA.",
    field="document",
)


def review_of(order: PurchaseOrder | None = None, *anomalies: Anomaly) -> OrderReview:
    return OrderReview.receive(
        id="r1",
        source="commande.pdf",
        order=order or make_order(),
        extraction_anomalies=anomalies,
        by="adv",
        at=AT,
    )


def test_a_correct_order_is_ready_and_can_be_validated() -> None:
    review = review_of()

    validated = review.approve(by="nouha", at=AT)

    assert review.status() is Status.READY
    assert validated.status() is Status.VALIDATED
    assert validated.events[-1].action == "validée"
    assert validated.events[-1].by == "nouha"
    assert validated.version == review.version + 1


def test_an_order_with_a_blocking_anomaly_cannot_be_validated() -> None:
    review = review_of(make_order(make_line(quantity=None, line_total=None), total_ht=None))

    assert review.status() is Status.TO_FIX
    with pytest.raises(ReviewError, match="bloquante"):
        review.approve(by="adv", at=AT)


def test_an_order_cannot_be_validated_twice() -> None:
    validated = review_of().approve(by="adv", at=AT)

    with pytest.raises(ReviewError, match="déjà validée"):
        validated.approve(by="adv", at=AT)


def test_a_correction_fixes_the_order_and_is_written_in_the_journal() -> None:
    wrong = make_order(make_line(line_total="190.00"), total_ht="190.00", total_ttc=None)
    review = review_of(wrong)
    assert review.status() is Status.TO_FIX  # 100 × 1,85 = 185,00, pas 190,00

    fixed = review.correct("lines[1].line_total", "185,00 €", by="nouha", at=AT).correct(
        "total_ht", "185,00", by="nouha", at=AT
    )

    assert fixed.order.lines[0].line_total == Decimal("185.00")
    assert fixed.status() is Status.READY
    assert [e.detail for e in fixed.events[1:]] == [
        "lines[1].line_total : « 190.00 » → « 185.00 »",
        "total_ht : « 190.00 » → « 185.00 »",
    ]


def test_an_unchanged_value_is_not_a_correction() -> None:
    review = review_of()

    assert review.correct("customer_name", "Épicerie Martin", by="adv", at=AT) is review


def test_correcting_a_field_clears_its_reading_anomaly() -> None:
    not_found = Anomaly(
        code="VALUE_NOT_IN_DOCUMENT",
        severity=Severity.BLOCKING,
        message="« 0 € » est introuvable dans le document",
        field="lines[1].line_total",
        line_number=1,
    )
    # Le modèle a lu 0 € (piège o05) ; le document dit 185,00 €.
    read = make_order(make_line(line_total="0"), total_ht="185.00", total_ttc=None)
    review = review_of(read, not_found)
    assert review.status() is Status.TO_FIX

    fixed = review.correct("lines[1].line_total", "185.00", by="adv", at=AT)

    assert fixed.extraction_anomalies == ()
    assert fixed.status() is Status.READY


def test_saving_the_form_without_changing_a_value_keeps_its_alert() -> None:
    # Le formulaire renvoie TOUS les champs : un champ non modifié ne doit pas effacer son
    # alerte en silence. Pour une valeur juste, l'ADV clique « J'ai vérifié ».
    not_found = Anomaly(
        code="VALUE_NOT_IN_DOCUMENT",
        severity=Severity.BLOCKING,
        message="« 185.00 » est introuvable dans le document",
        field="lines[1].line_total",
        line_number=1,
    )
    review = review_of(make_order(make_line(), total_ht="185.00", total_ttc=None), not_found)

    same = review.correct("lines[1].line_total", "185.00", by="adv", at=AT)

    assert same.extraction_anomalies == (not_found,)


def test_a_document_alert_must_be_acknowledged_before_validating() -> None:
    review = review_of(make_order(), INJECTION)
    with pytest.raises(ReviewError):
        review.approve(by="adv", at=AT)

    checked = review.acknowledge(0, by="nouha", at=AT)

    assert checked.status() is Status.READY
    assert checked.events[-1].action == "vérifiée"
    assert "INSTRUCTIONS_TO_AI" in checked.events[-1].detail


@pytest.mark.parametrize(
    ("field", "text", "message"),
    [
        ("lines[1].quantity", "beaucoup", "n'est pas un nombre"),
        ("order_date", "demain", "n'est pas une date"),
        ("lines[9].quantity", "1", "ligne 9 inexistante"),
        ("currency", "USD", "non modifiable"),
    ],
)
def test_invalid_corrections_are_refused(field: str, text: str, message: str) -> None:
    with pytest.raises(ReviewError, match=message):
        review_of().correct(field, text, by="adv", at=AT)


def test_a_validated_order_can_no_longer_be_changed() -> None:
    validated = review_of().approve(by="adv", at=AT)

    with pytest.raises(ReviewError, match="déjà validée"):
        validated.correct("customer_name", "Autre", by="adv", at=AT)


def test_only_a_validated_order_can_be_sent_and_sending_twice_changes_nothing() -> None:
    review = review_of()
    with pytest.raises(ReviewError, match="validée"):
        review.mark_sent("ERP-000001", at=AT)

    sent = review.approve(by="adv", at=AT).mark_sent("ERP-000001", at=AT)

    assert (sent.stage, sent.erp_reference) == (Stage.SENT, "ERP-000001")
    assert sent.mark_sent("ERP-000001", at=AT) is sent
