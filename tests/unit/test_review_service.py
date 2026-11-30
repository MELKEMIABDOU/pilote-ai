"""Le cas d'usage complet avec les VRAIS adaptateurs SQLite (bases temporaires) et un faux LLM.

C'est ici qu'on prouve les garanties : pas de double envoi, reprise après un arrêt.
"""

from decimal import Decimal
from pathlib import Path

import pytest

from app.adapters.erp.fake import FakeERP
from app.adapters.persistence.sqlite_reviews import SqliteReviewRepository
from app.application.extract_order import ExtractionOutcome, OrderDraft
from app.application.review_order import ReviewService
from app.domain.customers import CustomerProfile
from app.domain.errors import ConflictError, ReviewError
from app.domain.models import PurchaseOrder
from app.domain.review import Stage, Status
from tests.fixtures.orders import make_order


def outcome_for(order: PurchaseOrder) -> ExtractionOutcome:
    empty = OrderDraft.model_validate(dict.fromkeys(OrderDraft.model_fields, None) | {"lines": []})
    return ExtractionOutcome(order, (), empty, "fake-llm", 0.1)


class Setup:
    def __init__(self, tmp_path: Path, order: PurchaseOrder | None = None) -> None:
        self.tmp_path = tmp_path
        self.erp = FakeERP(tmp_path / "erp.db")
        self.order = order or make_order()
        self.service = self.new_service()

    def new_service(self) -> ReviewService:
        """Un service « neuf » sur les MÊMES fichiers : comme après un redémarrage du PC."""
        return ReviewService(
            read=lambda path: outcome_for(self.order),
            repository=SqliteReviewRepository(self.tmp_path / "reviews.db"),
            erp=self.erp,
        )


def test_an_order_goes_from_document_to_erp(tmp_path: Path) -> None:
    setup = Setup(tmp_path)

    review = setup.service.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")
    sent = setup.service.validate_and_send(review.id, by="nouha", version=review.version)

    assert sent.stage is Stage.SENT
    assert sent.erp_reference == "ERP-000001"
    assert setup.erp.count() == 1
    assert [e.action for e in setup.service.get(review.id).events] == [
        "reçue",
        "validée",
        "envoyée",
    ]


def test_a_double_click_on_validate_sends_only_one_order(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    review = setup.service.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")

    setup.service.validate_and_send(review.id, by="adv", version=review.version)
    # 2ᵉ clic : la page envoie la MÊME version, devenue périmée.
    with pytest.raises(ConflictError):
        setup.service.validate_and_send(review.id, by="adv", version=review.version)

    assert setup.erp.count() == 1


def test_the_erp_never_creates_two_orders_for_the_same_key(tmp_path: Path) -> None:
    erp = FakeERP(tmp_path / "erp.db")

    first = erp.submit(make_order(), idempotency_key="r1")
    again = erp.submit(make_order(), idempotency_key="r1")
    other = erp.submit(make_order(), idempotency_key="r2")

    assert first == again == "ERP-000001"
    assert other == "ERP-000002"
    assert erp.count() == 2


class CrashingERP:
    """Un ERP qui reçoit la commande… puis le PC s'éteint avant qu'on enregistre « envoyée »."""

    def __init__(self, real: FakeERP) -> None:
        self.real = real

    def submit(self, order: PurchaseOrder, *, idempotency_key: str) -> str:
        self.real.submit(order, idempotency_key=idempotency_key)
        raise KeyboardInterrupt("coupure de courant")


def test_after_a_crash_during_sending_the_order_is_resumed_without_duplicate(
    tmp_path: Path,
) -> None:
    setup = Setup(tmp_path)
    review = setup.service.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")
    crashing = ReviewService(
        read=lambda path: outcome_for(setup.order),
        repository=SqliteReviewRepository(tmp_path / "reviews.db"),
        erp=CrashingERP(setup.erp),
    )
    with pytest.raises(KeyboardInterrupt):
        crashing.validate_and_send(review.id, by="adv", version=review.version)
    assert setup.service.get(review.id).stage is Stage.VALIDATED  # « validée », pas envoyée

    # Redémarrage : le service neuf reprend les envois en attente.
    [resumed] = setup.new_service().resume_pending()

    assert resumed.stage is Stage.SENT
    assert resumed.erp_reference == "ERP-000001"
    assert setup.erp.count() == 1  # l'ERP avait déjà la commande : pas de doublon


def test_reviews_survive_a_restart(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    review = setup.service.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")
    setup.service.correct(
        review.id, {"customer_name": "Épicerie Martin SARL"}, by="adv", version=review.version
    )

    reloaded = setup.new_service().get(review.id)

    assert reloaded.order.customer_name == "Épicerie Martin SARL"
    assert reloaded.order == setup.service.get(review.id).order  # Decimal et dates intacts


def test_the_customer_tariff_is_applied_in_the_review(tmp_path: Path) -> None:
    class Directory:
        def all(self) -> list[CustomerProfile]:
            # Tarif négocié : riz à 1,80 € (la commande dit 1,85 €).
            return [
                CustomerProfile(
                    code="C-118",
                    name="Épicerie Martin",
                    prices={"P006": Decimal("1.80"), "P019": Decimal("5.90")},
                )
            ]

    setup = Setup(tmp_path)
    service = ReviewService(
        read=lambda path: outcome_for(setup.order),
        repository=SqliteReviewRepository(tmp_path / "reviews.db"),
        erp=setup.erp,
        customers=Directory(),
    )
    review = service.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")

    assert service.status(review) is Status.TO_FIX
    assert "PRICE_NOT_TARIFF" in [a.code for a in service.check(review).anomalies]
    with pytest.raises(ReviewError, match="bloquante"):
        service.validate_and_send(review.id, by="adv", version=review.version)
    assert setup.erp.count() == 0


def test_a_wrong_order_can_be_deleted_from_the_list(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    review = setup.service.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")

    deleted = setup.service.delete(review.id, by="Sarah Martin", version=review.version)

    assert setup.service.all() == []  # plus dans la liste
    assert deleted.events[-1].action == "supprimée"  # mais tracée
    assert deleted.events[-1].by == "Sarah Martin"
    stored = SqliteReviewRepository(tmp_path / "reviews.db").get(review.id)
    assert stored is not None
    assert stored.deleted  # toujours en base, pour la trace


def test_a_deleted_order_can_no_longer_be_used(tmp_path: Path) -> None:
    # Audit E3 : avant, une commande supprimée restait validable par son adresse.
    setup = Setup(tmp_path)
    review = setup.service.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")
    deleted = setup.service.delete(review.id, by="adv", version=review.version)

    with pytest.raises(ReviewError, match="supprimée"):
        setup.service.validate_and_send(review.id, by="adv", version=deleted.version)
    with pytest.raises(ReviewError, match="supprimée"):
        setup.service.correct(review.id, {"customer_name": "X"}, by="adv", version=deleted.version)
    with pytest.raises(ReviewError, match="supprimée"):
        setup.service.get(review.id)
    assert setup.erp.count() == 0


def test_a_sent_order_cannot_be_deleted(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    review = setup.service.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")
    sent = setup.service.validate_and_send(review.id, by="adv", version=review.version)

    with pytest.raises(ReviewError, match="supprimer"):
        setup.service.delete(review.id, by="adv", version=sent.version)
