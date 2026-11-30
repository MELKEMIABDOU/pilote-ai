"""Tri automatique en mode observation : verdict à la réception, puis mesure."""

from decimal import Decimal
from pathlib import Path

from app.adapters.persistence.sqlite_reviews import SqliteReviewRepository
from app.application.review_order import ReviewService
from app.domain.customers import CustomerProfile
from app.domain.rules import RuleSettings, check_order
from app.domain.triage import triage
from tests.fixtures.orders import make_line, make_order
from tests.unit.test_review_service import Setup, outcome_for

MARTIN = CustomerProfile(
    code="C-118",
    name="Épicerie Martin",
    prices={"P006": Decimal("1.85"), "P019": Decimal("5.90")},
)
WITH_TARIFF = RuleSettings(customer=MARTIN, customers_known=True)


def test_a_clean_order_of_a_known_customer_is_simple() -> None:
    verdict = triage(check_order(make_order(), WITH_TARIFF), WITH_TARIFF)

    assert verdict.simple
    assert verdict.reasons == ()


def test_an_order_is_not_simple_when_the_customer_has_no_tariff() -> None:
    verdict = triage(check_order(make_order()), RuleSettings())

    assert not verdict.simple
    assert verdict.reasons == ("client sans tarif connu",)


def test_a_single_warning_is_enough_to_need_the_adv() -> None:
    order = make_order(document_number=None)  # n° de commande absent : avertissement

    verdict = triage(check_order(order, WITH_TARIFF), WITH_TARIFF)

    assert verdict.reasons == ("1 anomalie(s)",)


def test_an_order_above_the_cap_is_not_simple() -> None:
    verdict = triage(
        check_order(make_order(), WITH_TARIFF), WITH_TARIFF, max_total_ht=Decimal("200")
    )

    assert verdict.reasons == ("montant 244,00 € > plafond 200,00 €",)


class Directory:
    def all(self) -> list[CustomerProfile]:
        return [MARTIN]


def service_for(setup: Setup) -> ReviewService:
    # Un n° de commande différent par fichier (« a.pdf » → « CMD-a ») : sinon les commandes
    # suivantes seraient (à raison) signalées comme doublons.
    return ReviewService(
        read=lambda path: outcome_for(
            setup.order.model_copy(update={"document_number": f"CMD-{path.stem}"})
        ),
        repository=SqliteReviewRepository(setup.tmp_path / "reviews.db"),
        erp=setup.erp,
        customers=Directory(),
    )


def test_the_verdict_is_written_at_reception(tmp_path: Path) -> None:
    service = service_for(Setup(tmp_path))

    review = service.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")

    assert review.triage is not None
    assert review.triage.simple
    assert service.get(review.id).triage == review.triage  # enregistré en base


def test_the_observation_counts_when_the_adv_agreed(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    service = service_for(setup)
    # 1) jugée simple, validée telle quelle : le copilote avait raison.
    first = service.receive(tmp_path / "a.pdf", source="a.pdf", by="adv")
    service.validate_and_send(first.id, by="adv", version=first.version)
    # 2) jugée simple, mais l'ADV corrige avant de valider : il se serait trompé.
    second = service.receive(tmp_path / "b.pdf", source="b.pdf", by="adv")
    corrected = service.correct(
        second.id, {"lines[1].description": "Riz long 1 kg"}, by="adv", version=second.version
    )
    service.validate_and_send(second.id, by="adv", version=corrected.version)
    # 3) jugée simple mais pas encore validée : pas comptée.
    service.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")

    stats = service.observation()

    assert (stats.judged_simple, stats.confirmed, stats.corrected) == (2, 1, 1)
    assert stats.agreement == 0.5


def test_an_order_with_a_wrong_price_is_never_judged_simple(tmp_path: Path) -> None:
    wrong_price = make_order(
        make_line(unit_price="1.95", line_total="195.00"), total_ht="195.00", total_ttc=None
    )
    service = service_for(Setup(tmp_path, wrong_price))

    review = service.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")

    assert review.triage is not None
    assert not review.triage.simple
