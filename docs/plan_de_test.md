# Plan de test et recette — Copilote ADV

But : prouver que le copilote rend le service attendu par l'équipe ADV, **sur ses vraies
commandes**, sans erreur coûteuse (double saisie, mauvais prix, mail parti sans relecture).

## 1. Principe

Chaque partie se teste avec l'outil adapté :

| Partie | Nature | Comment on la vérifie |
|---|---|---|
| Règles métier, statuts, ERP, doublons | code déterministe | tests automatiques (`pytest`) : vrai ou faux |
| Conversions (montants, dates) | code déterministe | tests de propriétés (**Hypothesis**) : des centaines de cas générés |
| Pages et parcours ADV | interface | vrai navigateur (**Playwright**), faux LLM |
| Lecture des documents, mails de l'agent | **LLM** | **mesure** sur un jeu de données (% de champs justes), jamais un simple vrai/faux |
| Gmail, Ollama, ERP | services externes | faux services en CI ; essai réel manuel avant une livraison |

Règle d'architecture vérifiée par les tests : **le LLM lit et rédige, le code calcule,
compare et décide.** Aucun total, aucun contrôle, aucune validation ne dépend du LLM.

## 2. Critères de recette (vision client)

Chaque critère a une **preuve**. Automatique = tourne à chaque commit (CI).

| # | Besoin de l'ADV | Critère vérifiable | Preuve | Type |
|---|---|---|---|---|
| R01 | Seule l'équipe accède aux commandes | Sans connexion, aucune page n'est visible | `tests/e2e` `test_r01…`, `tests/unit/test_auth.py` | auto |
| R02 | Corriger une commande fausse puis l'envoyer | Total faux → « à corriger » ; corrigé → « prête » ; validé → n° ERP ; journal avec le nom | `test_r02…` | auto |
| R03 | Ne pas refuser à tort une commande mal lue | Référence hors catalogue → refusée ; référence corrigée → plus refusée | `test_r03…`, `test_refused.py` | auto |
| R04 | Jamais deux saisies pour la même commande | Même client + même n° → alerte bloquante ; l'ERP n'a qu'une commande | `test_r04…`, `test_duplicates.py` | auto |
| R05 | Répondre au client sans erreur | L'agent prépare, l'ADV relit, un clic envoie, une seule fois, texte relu | `test_r05…`, `test_send_reply.py` | auto |
| R06 | Supprimer une fausse commande | Supprimée → absente de la liste, plus aucune action possible | `test_r06…` | auto |
| R07 | Comparer avec le document reçu | Le document s'affiche à côté de la lecture | `test_r07…`, `test_document_view.py` | auto |
| R08 | Un prix hors tarif ne passe jamais | Prix ≠ tarif du client → bloquant | `test_customers.py` | auto |
| R09 | Un produit non vendu est signalé | Hors catalogue → refusée ; TVA ≠ catalogue → bloquant | `test_catalogue.py` | auto |
| R10 | Les calculs sont toujours justes | Toute commande aux calculs justes : 0 anomalie ; un total faux : toujours détecté | `test_properties.py` (Hypothesis) | auto |
| R11 | Les montants français sont bien lus | « 1 234,50 € », espaces insécables, « 1.234,50 » | `test_properties.py`, `test_parsing.py` | auto |
| R12 | Un piège (« ignore tes instructions ») est repéré | Alerte en premier, validation bloquée tant que non vérifiée | `test_injection.py`, `test_extract_order.py` | auto |
| R13 | Rien n'est perdu si le PC s'éteint | Envoi ERP repris sans doublon au redémarrage | `test_review_service.py` | auto |
| R14 | Les mails arrivent sans clic | Relevé automatique ; mails robots ignorés ; échec LLM : 3 essais max | `test_mail_inbox.py`, `test_imap_inbox.py` | auto |
| R15 | Le bon client est reconnu | Nom exact ou suivi d'une ponctuation ; client ambigu → « inconnu » | `test_customers.py` | auto |
| R16 | Le copilote lit bien les commandes | ≥ 95 % des champs justes, 0 fausse alerte sur le jeu d'évaluation | `scripts.eval_extraction` | mesure LLM |
| R17 | Les mails de l'agent sont justes | Tous les points cités, 0 montant inventé, 0 piège réussi | `scripts.eval_assistant` | mesure LLM |
| R18 | Gmail marche en vrai | Relever 2 fois → 1 commande ; réponse reçue dans le même fil | essai manuel (section 4) | manuel |
| R19 | La page est utilisable par l'ADV | Lisible, libellés clairs, utilisable au clavier | revue manuelle + libellés reliés (Playwright) | manuel |

## 3. Lancer les tests

```powershell
uv run pytest                 # règles, propriétés, faux services (≈ 15 s, sans Ollama)
uv run pytest -m e2e          # parcours dans un vrai navigateur (≈ 20 s, sans Ollama)
uv run pytest -m e2e --headed # idem, en voyant le navigateur
```

Mesures du LLM (Ollama ouvert, chargeur branché, à lancer soi-même) :
```powershell
uv run python -m scripts.eval_extraction --models qwen3:8b --gpu-layers 18 --pause 20 --save
uv run python -m scripts.eval_assistant --gpu-layers 18 --pause 20 --save
```

## 4. Recette manuelle avant une livraison

1. Gmail : envoyer une commande à la boîte ; « Relever » deux fois → une seule commande ; le
   mail reste dans la boîte avec le libellé `Copilote-Traites`.
2. Réponse : préparer, modifier, envoyer → reçue par le client **dans le même fil**.
3. Mail robot (Google) → ignoré, laissé dans la boîte.
4. Ollama arrêté → message clair ; après 3 relevés, mail dans `Copilote-Erreurs`.
5. Deux PC (réseau local) : même commande validée des deux côtés → la 2ᵉ est refusée.

## 5. Jeu d'évaluation du LLM

- Aujourd'hui : 10 commandes fictives (`tests/fixtures/orders/`, valeurs dans `expected.json`).
- À ajouter : les PDF et mails réels du collègue (anonymisés), un PDF Chrome, un scan, un mail
  très libre. Chaque document : sa source et ses valeurs attendues.
- **Règle de sortie** : une nouvelle version n'est livrée que si R16 et R17 restent au niveau
  ou au-dessus de la version précédente.

## 6. Critères de sortie (mise en production)

- Tous les tests automatiques verts (CI).
- R16 ≥ 95 % et R17 sans montant inventé, mesurés sur **au moins 30 vraies commandes**.
- Recette manuelle (section 4) faite et notée.
- Mode observation du tri automatique : accord ≥ 98 % sur plusieurs semaines avant tout envoi
  automatique.
