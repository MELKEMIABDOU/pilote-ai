"""Parcours CLIENT dans un vrai navigateur : ce que l'ADV fait, clic par clic.

Chaque test correspond à un critère de recette (docs/plan_de_test.md, colonne « Preuve »).
Lancer : uv run pytest -m e2e   (ajouter --headed pour voir le navigateur)
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.conftest import PASSWORD, RunningApp

pytestmark = pytest.mark.e2e


def login(page: Page, app: RunningApp) -> None:
    page.goto(app.url)
    page.get_by_label("Identifiant").fill("sarah")
    page.get_by_label("Mot de passe").fill(PASSWORD)
    page.get_by_role("button", name="Se connecter").click()
    expect(page.get_by_text("Sarah Martin")).to_be_visible()


def upload(page: Page, app: RunningApp, scenario: str, name: str = "commande.pdf") -> None:
    page.goto(app.url)
    page.locator("input[name=document]").set_input_files(app.document(scenario, name))
    page.get_by_role("button", name="Lire la commande").click()
    expect(page.get_by_role("heading", name=re.compile(name))).to_be_visible()


def test_r01_without_login_nothing_is_visible(page: Page, app_server: RunningApp) -> None:
    page.goto(f"{app_server.url}/tableau-de-bord")

    expect(page.get_by_role("button", name="Se connecter")).to_be_visible()


def test_r02_the_adv_fixes_a_wrong_total_then_the_order_reaches_the_erp(
    page: Page, app_server: RunningApp
) -> None:
    login(page, app_server)
    upload(page, app_server, "faux_total")
    expect(page.get_by_text("à corriger").first).to_be_visible()
    expect(page.get_by_role("button", name="Valider et envoyer à l'ERP")).to_be_disabled()

    page.locator("input[name='f:total_ht']").fill("244,00")
    page.get_by_role("button", name="Enregistrer les corrections").click()
    expect(page.get_by_text("prête").first).to_be_visible()
    page.get_by_role("button", name="Valider et envoyer à l'ERP").click()

    expect(page.get_by_text("ERP-000001", exact=True)).to_be_visible()
    expect(page.get_by_role("cell", name="Sarah Martin").first).to_be_visible()  # journal
    assert app_server.erp.count() == 1


def test_r03_a_misread_reference_can_be_fixed_on_a_refused_order(
    page: Page, app_server: RunningApp
) -> None:
    login(page, app_server)
    upload(page, app_server, "produit_inconnu")
    expect(page.get_by_text("Commande refusée")).to_be_visible()

    page.locator("input[name='f:lines[1].product_code']").fill("P006")
    page.get_by_role("button", name="Enregistrer les corrections").click()

    expect(page.get_by_text("Commande refusée")).to_be_hidden()
    expect(page.get_by_role("button", name="Valider et envoyer à l'ERP")).to_be_enabled()


def test_r04_the_same_order_twice_never_reaches_the_erp_twice(
    page: Page, app_server: RunningApp
) -> None:
    login(page, app_server)
    upload(page, app_server, "correcte", "mail.pdf")
    page.get_by_role("button", name="Valider et envoyer à l'ERP").click()
    expect(page.get_by_text("ERP-000001", exact=True)).to_be_visible()

    upload(page, app_server, "correcte", "bon_de_commande.pdf")

    expect(page.get_by_text("Doublon possible")).to_be_visible()
    expect(page.get_by_role("button", name="Valider et envoyer à l'ERP")).to_be_disabled()
    assert app_server.erp.count() == 1


def test_r05_the_adv_reviews_the_assistant_draft_and_sends_it(
    page: Page, app_server: RunningApp
) -> None:
    login(page, app_server)
    upload(page, app_server, "faux_total")
    page.get_by_role("button", name="Préparer la réponse au client").click()
    page.get_by_label("Destinataire").fill("achats@epicerie-martin.fr")
    page.get_by_label("Message").fill("Bonjour, le total HT écrit ne correspond pas.")
    page.once("dialog", lambda dialog: dialog.accept())  # « Envoyer ce mail au client ? »

    page.get_by_role("button", name="Envoyer au client").click()

    expect(page.locator(".alert-success")).to_contain_text("Envoyée à achats@epicerie-martin.fr")
    [mail] = app_server.smtp.sent
    assert mail["To"] == "achats@epicerie-martin.fr"
    assert "ne correspond pas" in mail.get_content()  # le texte RELU par l'ADV


def test_r06_a_deleted_order_disappears_and_cannot_be_reopened(
    page: Page, app_server: RunningApp
) -> None:
    login(page, app_server)
    upload(page, app_server, "faux_total")
    order_url = page.url
    page.once("dialog", lambda dialog: dialog.accept())  # « Supprimer cette commande ? »
    page.get_by_role("button", name="Supprimer cette commande").click()
    expect(page.get_by_text("Commande supprimée")).to_be_visible()

    page.goto(order_url)

    expect(page.get_by_text("cette commande a été supprimée")).to_be_visible()


def test_r07_the_document_is_shown_next_to_the_reading(page: Page, app_server: RunningApp) -> None:
    login(page, app_server)
    upload(page, app_server, "correcte")

    expect(page.get_by_text("Document reçu")).to_be_visible()
    expect(page.locator("iframe[title='Document reçu']")).to_be_attached()
