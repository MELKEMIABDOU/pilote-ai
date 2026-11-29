"""Les outils de l'assistant ADV : de simples fonctions qui décrivent les faits en texte.

Ils ne MODIFIENT rien (lecture seule) : l'agent peut s'en servir sans risque.
"""

from __future__ import annotations

from collections.abc import Callable

from app.application.assistant import Tool
from app.domain.customers import CustomerProfile
from app.domain.grouping import group_anomalies
from app.domain.models import Severity
from app.domain.rules import OrderCheck, format_eur, format_rate

# (question, client_id) → passages trouvés, en texte (branché sur le RAG par le container).
DocumentSearch = Callable[[str, str], str]


# Anomalies qui regardent l'entreprise, pas le client : l'agent ne doit pas les lui écrire.
INTERNAL_CODES = frozenset(
    {
        "UNKNOWN_CUSTOMER",
        "CUSTOMER_BLOCKED",
        "INSTRUCTIONS_TO_AI",
        # Problèmes de LECTURE (le copilote a mal lu) : l'ADV vérifie le document elle-même,
        # on ne demande pas au client de confirmer ce qu'il a écrit (vu à l'essai réel).
        "VALUE_NOT_IN_DOCUMENT",
        "LINE_NOT_IN_DOCUMENT",
        "UNREADABLE_VALUE",
        "DOCUMENT_TRUNCATED",
    }
)
# Ce qu'il faut DEMANDER au client à la place, quand le problème est interne.
CLIENT_WORDING = {
    "UNKNOWN_CUSTOMER": "prix non vérifiables : faire confirmer le prix unitaire de chaque ligne",
}
# Ce qu'il faut DIRE au client, en mots simples (ajouté au point concerné).
CLIENT_HINTS = {
    "UNKNOWN_PRODUCT": "dire simplement au client que nous ne vendons pas ce produit et lui "
    "demander s'il veut le retirer ou le remplacer par un produit de notre catalogue",
}


def describe_order(check: OrderCheck) -> str:
    order = check.order
    lines = [
        f"Client : {order.customer_name or '?'} | n° de commande : {order.document_number or '?'}"
    ]
    for line in order.lines:
        price = format_eur(line.unit_price) if line.unit_price is not None else "prix ?"
        vat = format_rate(line.vat_rate) if line.vat_rate is not None else "TVA ?"
        lines.append(
            f"Ligne {line.line_number} : {line.product_code or 'réf. ?'} {line.description or ''}"
            f" — {line.quantity if line.quantity is not None else 'qté ?'} × {price} ({vat})"
        )
    groups = group_anomalies(check.anomalies)
    # Un point interne qui a une formulation « client » est demandé avec CETTE formulation.
    to_ask = [g for g in groups if g.code not in INTERNAL_CODES or g.code in CLIENT_WORDING]
    internal = [g for g in groups if g.code in INTERNAL_CODES]
    lines.append("Points à faire confirmer ou corriger par le client :")
    for group in to_ask:
        mark = "BLOQUANT" if group.severity is Severity.BLOCKING else "à vérifier"
        hint = f" → {CLIENT_HINTS[group.code]}" if group.code in CLIENT_HINTS else ""
        lines.append(f"- [{mark}] {CLIENT_WORDING.get(group.code, group.label)}{hint}")
    if not to_ask:
        lines.append("- aucun")
    if internal:
        # Vu à l'évaluation : sans cette séparation, le mail disait au client « votre client
        # n'apparaît pas dans notre fichier clients ».
        lines.append("Points INTERNES (ne jamais en parler au client) :")
        lines += [f"- {group.label}" for group in internal]
    return "\n".join(lines)


def describe_tariff(profile: CustomerProfile | None) -> str:
    if profile is None:
        return "Client absent du fichier clients : aucun tarif connu."
    text = [f"Client {profile.name} (code {profile.code})"]
    text += [f"- {code} : {format_eur(price)} HT" for code, price in profile.prices.items()]
    if profile.min_order_ht is not None:
        text.append(f"Minimum de commande : {format_eur(profile.min_order_ht)} HT")
    if profile.blocked:
        text.append(f"Client bloqué : {profile.blocked}")
    return "\n".join(text)


def build_tools(
    check: OrderCheck, profile: CustomerProfile | None, search: DocumentSearch | None
) -> dict[str, Tool]:
    tools: dict[str, Tool] = {
        "voir_commande": lambda _: describe_order(check),
        "voir_tarif_client": lambda _: describe_tariff(profile),
    }
    if search is not None and profile is not None:
        # Les documents sont rangés par client : l'agent ne peut lire QUE ceux de ce client.
        client_id = profile.code
        tools["chercher_documents"] = lambda question: search(
            question or "conditions de vente", client_id
        )
    return tools
