"""Un VRAI serveur (uvicorn) et un VRAI navigateur (Playwright), avec un faux LLM.

Le faux lecteur choisit la commande selon le CONTENU du fichier envoyé (« scenario:… ») :
chaque parcours client contrôle exactement ce que « lit » le copilote, sans Ollama.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

import pytest
import uvicorn

from app.adapters.erp.fake import FakeERP
from app.adapters.persistence.json_users import JsonUserStore
from app.adapters.persistence.sqlite_reviews import SqliteReviewRepository
from app.application.assistant import ReplyAssistant
from app.application.extract_order import ExtractionOutcome
from app.application.review_order import ReviewService
from app.config import Settings
from app.domain.catalogue import Product
from app.domain.customers import CustomerProfile
from app.domain.models import PurchaseOrder
from app.main import create_app
from tests.fixtures.orders import make_line, make_order
from tests.unit.test_assistant import ScriptedLLM, step
from tests.unit.test_review_service import outcome_for
from tests.unit.test_send_reply import FakeSmtp, sender_with

PASSWORD = "mot-de-passe-solide"

# Ce que le faux LLM « lit », selon le contenu du fichier envoyé.
SCENARIOS: dict[str, PurchaseOrder] = {
    "correcte": make_order(),
    # Total HT écrit 250,00 € au lieu de 244,00 € : à corriger.
    "faux_total": make_order(total_ht="250.00", total_ttc=None),
    # Référence inconnue du catalogue : refusée (peut-être une erreur de lecture).
    "produit_inconnu": make_order(
        make_line(product_code="ARC-904"), total_ht="185.00", total_ttc=None
    ),
}


class Customers:
    def all(self) -> list[CustomerProfile]:
        return [
            CustomerProfile(
                code="C-118",
                name="Épicerie Martin",
                prices={"P006": Decimal("1.85"), "P019": Decimal("5.90")},
            )
        ]


class Catalogue:
    def all(self) -> list[Product]:
        return [
            Product(code="P006", name="Riz 1 kg", vat_rate=Decimal("5.5")),
            Product(code="P019", name="Lessive 2 L", vat_rate=Decimal("20")),
        ]


def read_scenario(path: Path) -> ExtractionOutcome:
    name = path.read_bytes().decode().removeprefix("scenario:").strip()
    return outcome_for(SCENARIOS[name])


@dataclass
class RunningApp:
    url: str
    erp: FakeERP
    smtp: FakeSmtp
    folder: Path

    def document(self, scenario: str, name: str = "commande.pdf") -> Path:
        """Un fichier à envoyer par la page ; son contenu choisit le scénario."""
        path = self.folder / "a_envoyer" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"scenario:{scenario}".encode())
        return path


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


@pytest.fixture
def app_server(tmp_path: Path) -> Iterator[RunningApp]:
    erp, smtp = FakeERP(tmp_path / "erp.db"), FakeSmtp()
    decisions = [
        step("voir_commande"),
        step("rediger", subject="Votre commande", message="Bonjour"),
    ]
    service = ReviewService(
        read=read_scenario,
        repository=SqliteReviewRepository(tmp_path / "reviews.db"),
        erp=erp,
        customers=Customers(),
        catalogue=Catalogue(),
        assistant=ReplyAssistant(ScriptedLLM(*decisions * 10)),
        mail_sender=sender_with(smtp),
    )
    settings = Settings(environment="test", upload_dir=tmp_path / "uploads")
    JsonUserStore(settings.users_path).add("sarah", "Sarah Martin", PASSWORD)
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(create_app(settings, review_service=service), port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("le serveur de test n'a pas démarré")
        time.sleep(0.05)
    yield RunningApp(url=f"http://127.0.0.1:{port}", erp=erp, smtp=smtp, folder=tmp_path)
    server.should_exit = True
    thread.join(timeout=10)
