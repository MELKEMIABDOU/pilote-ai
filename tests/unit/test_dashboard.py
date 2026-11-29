"""Tableau de bord : chiffres calculés depuis les commandes et leur journal."""

from datetime import UTC, date, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from app.adapters.persistence.json_users import JsonUserStore
from app.application.dashboard import build_dashboard
from app.config import Settings
from app.domain.models import PurchaseOrder
from app.domain.review import OrderReview, Status
from app.domain.rules import OrderCheck
from app.main import create_app
from tests.fixtures.orders import make_line, make_order
from tests.unit.test_review_service import Setup

TODAY = date(2026, 11, 29)


def review(n: int, day: date, order: PurchaseOrder | None = None) -> OrderReview:
    return OrderReview.receive(
        id=f"r{n}",
        source=f"c{n}.pdf",
        order=order or make_order(),
        extraction_anomalies=(),
        by="adv",
        at=datetime(day.year, day.month, day.day, 9, tzinfo=UTC),
    )


def row(r: OrderReview) -> tuple[OrderReview, Status, OrderCheck]:
    return r, r.status(), r.check()


def test_the_dashboard_counts_orders_statuses_and_errors() -> None:
    wrong_total = make_order(make_line(line_total="190.00"), total_ht="190.00", total_ttc=None)
    at = datetime(2026, 11, 29, 10, tzinfo=UTC)
    sent = review(1, TODAY).approve(by="adv", at=at).mark_sent("ERP-000001", at=at)
    corrected = review(2, TODAY, wrong_total).correct(
        "lines[1].line_total", "185.00", by="adv", at=at
    )
    old = review(3, date(2026, 11, 1))

    stats = build_dashboard(
        [row(sent), row(corrected), row(old)],
        today=TODAY,
        manual_minutes_per_order=4,
    )

    assert (stats.total, stats.today, stats.last_7_days) == (3, 2, 2)
    assert stats.by_status["envoyée"] == 1
    assert stats.sent == 1
    assert stats.estimated_minutes_saved == 4
    assert stats.corrections == 1
    assert stats.orders_with_issues == 1  # la commande corrigée


def test_an_anomaly_counts_once_per_order() -> None:
    no_vat = make_order(
        *(make_line(n, product_code=f"P{n:03d}", vat_rate=None) for n in range(1, 4)),
        total_ht="555.00",
        total_ttc=None,
    )

    stats = build_dashboard(
        [row(review(1, TODAY, no_vat))],
        today=TODAY,
        manual_minutes_per_order=4,
    )

    assert stats.top_anomalies == [("MISSING_VAT_RATE", 1)]  # 3 lignes, mais 1 commande


def test_the_dashboard_page_needs_a_login_and_shows_the_figures(tmp_path: Path) -> None:
    setup = Setup(tmp_path)
    setup.service.receive(tmp_path / "c.pdf", source="c.pdf", by="adv")
    settings = Settings(environment="test", upload_dir=tmp_path / "uploads")
    JsonUserStore(settings.users_path).add("sarah", "Sarah Martin", "mot-de-passe-solide")
    with TestClient(create_app(settings, review_service=setup.service)) as client:
        assert client.get("/tableau-de-bord", follow_redirects=False).status_code == 303
        client.post(
            "/connexion", data={"identifiant": "sarah", "mot_de_passe": "mot-de-passe-solide"}
        )

        page = client.get("/tableau-de-bord").text

        assert "Commandes reçues" in page
        assert "Temps gagné (estimation)" in page
