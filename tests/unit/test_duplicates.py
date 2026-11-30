"""Commandes en double (audit M1) : une commande reçue deux fois ne part qu'une fois."""

from pathlib import Path

import pytest

from app.domain.duplicates import DUPLICATE_CODE, is_duplicate
from app.domain.errors import ReviewError
from app.domain.models import PurchaseOrder
from app.domain.review import Status
from tests.fixtures.orders import make_line, make_order
from tests.unit.test_review_service import Setup


def test_same_customer_and_same_order_number_is_a_duplicate() -> None:
    assert is_duplicate(make_order(), make_order())


def test_same_order_number_for_another_customer_is_not_a_duplicate() -> None:
    assert not is_duplicate(make_order(), make_order(customer_name="Autre client"))


def test_same_lines_without_order_number_is_a_duplicate() -> None:
    # Le même mail renvoyé, sans n° de commande.
    assert is_duplicate(make_order(document_number=None), make_order(document_number=None))


def test_the_weekly_order_with_a_new_number_is_not_a_duplicate() -> None:
    # Même client, mêmes produits, mais n° différent : c'est la commande de la semaine.
    assert not is_duplicate(
        make_order(document_number="CMD-1"), make_order(document_number="CMD-2")
    )


def test_different_quantities_without_number_are_not_a_duplicate() -> None:
    other = make_order(make_line(quantity="50", line_total="92.50"), document_number=None)

    assert not is_duplicate(make_order(document_number=None), other)


def setup_with(tmp_path: Path, order: PurchaseOrder) -> Setup:
    return Setup(tmp_path, order)


def test_the_second_copy_is_blocked_and_never_reaches_the_erp(tmp_path: Path) -> None:
    setup = setup_with(tmp_path, make_order())
    first = setup.service.receive(tmp_path / "mail.eml", source="mail.eml", by="adv")
    setup.service.validate_and_send(first.id, by="adv", version=first.version)

    second = setup.service.receive(tmp_path / "bc.pdf", source="bc.pdf", by="adv")

    assert setup.service.status(second) is Status.TO_FIX
    [alert] = [a for a in second.extraction_anomalies if a.code == DUPLICATE_CODE]
    assert "mail.eml" in alert.message
    with pytest.raises(ReviewError, match="bloquante"):
        setup.service.validate_and_send(second.id, by="adv", version=second.version)
    assert setup.erp.count() == 1  # une seule commande dans l'ERP


def test_the_adv_can_confirm_it_is_not_a_duplicate(tmp_path: Path) -> None:
    setup = setup_with(tmp_path, make_order())
    setup.service.receive(tmp_path / "a.pdf", source="a.pdf", by="adv")
    second = setup.service.receive(tmp_path / "b.pdf", source="b.pdf", by="adv")
    index = [a.code for a in second.extraction_anomalies].index(DUPLICATE_CODE)

    checked = setup.service.acknowledge(second.id, index, by="adv", version=second.version)

    assert setup.service.status(checked) is Status.READY


def test_a_deleted_order_does_not_count_as_a_duplicate(tmp_path: Path) -> None:
    setup = setup_with(tmp_path, make_order())
    first = setup.service.receive(tmp_path / "a.pdf", source="a.pdf", by="adv")
    setup.service.delete(first.id, by="adv", version=first.version)

    second = setup.service.receive(tmp_path / "b.pdf", source="b.pdf", by="adv")

    assert DUPLICATE_CODE not in [a.code for a in second.extraction_anomalies]
