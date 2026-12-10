"""Pages web de la revue ADV (HTML rendu côté serveur, formulaires classiques).

Pas de logique métier ici : chaque route appelle ``ReviewService`` et affiche le résultat.
Après chaque action (POST), on redirige vers la page de la commande (« POST → redirect →
GET ») : recharger la page ne renvoie pas le formulaire une 2ᵉ fois.
"""

from __future__ import annotations

import uuid
from datetime import date
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from app.adapters.extraction.order_document import ORDER_FILE_SUFFIXES
from app.adapters.persistence.json_users import JsonUserStore
from app.application.collect_mail import collect_mail
from app.application.review_order import ReviewService
from app.domain.errors import CopiloteError
from app.domain.grouping import group_anomalies
from app.domain.models import Severity
from app.domain.review import OrderReview, Stage, Status
from app.domain.rules import format_eur, format_rate
from app.web.auth import COOKIE, LoginLimiter, Sessions, current_user
from app.web.document_view import read_mail, safe_document

router = APIRouter(tags=["revue ADV"])
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters["eur"] = lambda v: "—" if v is None else format_eur(v)
templates.env.filters["rate"] = lambda v: "—" if v is None else format_rate(v)
templates.env.filters["plain"] = lambda v: "" if v is None else str(v)

ACCEPTED = ORDER_FILE_SUFFIXES
# Images que le navigateur sait afficher (pas le TIFF, ni le BMP partout : téléchargés).
_IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
HEADER_FIELDS = (
    ("customer_name", "Client"),
    ("customer_code", "Code client"),
    ("document_number", "N° de commande"),
    ("order_date", "Date de commande"),
    ("requested_delivery_date", "Livraison souhaitée"),
    ("total_ht", "Total HT écrit"),
    ("total_ttc", "Total TTC écrit"),
)
LINE_FIELDS = ("product_code", "description", "quantity", "unit_price", "vat_rate", "line_total")


def _service(request: Request) -> ReviewService:
    service: ReviewService = request.app.state.reviews
    return service


def _user(request: Request) -> str:
    """Le nom de l'ADV connectée, écrit dans le journal (« validée par Sarah Martin »)."""
    return current_user(request).display_name


# --- Connexion ------------------------------------------------------------------------------


@router.get("/connexion", response_class=HTMLResponse)
def login_page(request: Request, erreur: str | None = None) -> Response:
    users: JsonUserStore = request.app.state.users
    return templates.TemplateResponse(
        request, "login.html", {"error": erreur, "no_account": not users.has_users()}
    )


@router.post("/connexion")
def login(
    request: Request,
    identifiant: Annotated[str, Form()],
    mot_de_passe: Annotated[str, Form()],
) -> Response:
    users: JsonUserStore = request.app.state.users
    sessions: Sessions = request.app.state.sessions
    limiter: LoginLimiter = request.app.state.login_limiter
    key = f"{identifiant.strip().lower()}|{request.client.host if request.client else '?'}"
    if wait := limiter.wait_seconds(key):
        minutes = max(1, wait // 60)
        return RedirectResponse(
            f"/connexion?erreur={quote(f'trop d’essais : réessayez dans {minutes} min')}", 303
        )
    user = users.authenticate(identifiant, mot_de_passe)
    if user is None:
        limiter.failure(key)
        # Même message dans les deux cas : on ne dit pas si l'identifiant existe.
        return RedirectResponse(
            f"/connexion?erreur={quote('identifiant ou mot de passe incorrect')}", 303
        )
    limiter.success(key)
    response = RedirectResponse("/", status_code=303)
    response.set_cookie(
        COOKIE, sessions.create(user.username), httponly=True, samesite="lax", max_age=12 * 3600
    )
    return response


@router.post("/deconnexion")
def logout() -> Response:
    response = RedirectResponse("/connexion", status_code=303)
    response.delete_cookie(COOKIE)
    return response


def _back(review_id: str, error: str | None = None) -> RedirectResponse:
    url = f"/commandes/{review_id}" + (f"?erreur={quote(error)}" if error else "")
    return RedirectResponse(url, status_code=303)


@router.get("/", response_class=HTMLResponse)
def home(request: Request, erreur: str | None = None, info: str | None = None) -> Response:
    reviews = _service(request).all()
    return templates.TemplateResponse(
        request,
        "index.html",
        {
            # (revue, statut) : le statut tient compte du tarif du client.
            "rows": [(review, _service(request).status(review)) for review in reviews],
            "error": erreur,
            "info": info,
            "inbox_dir": request.app.state.inbox_dir_label,
            "poll_minutes": request.app.state.mail_poll_minutes,
            "accepted": ACCEPTED,
            "observation": _service(request).observation(),
        },
    )


@router.post("/commandes")
def upload(request: Request, document: Annotated[UploadFile, File()]) -> Response:
    name = Path(document.filename or "document").name  # jamais de chemin venant du client
    suffix = Path(name).suffix.lower()
    if suffix not in ACCEPTED:
        return RedirectResponse(f"/?erreur={quote(f'format {suffix or "?"} non accepté')}", 303)
    content = document.file.read(MAX_UPLOAD_BYTES + 1)
    if len(content) > MAX_UPLOAD_BYTES:
        return RedirectResponse(f"/?erreur={quote('fichier trop gros (10 Mo max)')}", 303)

    upload_dir: Path = request.app.state.upload_dir
    upload_dir.mkdir(parents=True, exist_ok=True)
    stored = upload_dir / f"{uuid.uuid4().hex}{suffix}"  # nom généré : pas d'écrasement
    stored.write_bytes(content)
    try:
        # Un mail (.eml) envoyé à la main : on garde aussi l'adresse du client pour lui répondre.
        mail = read_mail(stored) if suffix == ".eml" else None
        review = _service(request).receive(
            stored,
            source=name,
            by=_user(request),
            customer_email=mail.sender_address or None if mail else None,
            mail_message_id=mail.message_id or None if mail else None,
        )
    except CopiloteError as exc:
        return RedirectResponse(f"/?erreur={quote(f'{name} : {exc}')}", 303)
    return _back(review.id)


@router.get("/sante", response_class=HTMLResponse)
def health_page(request: Request) -> Response:
    """État du copilote : IA, boîte mail, relevés, alertes."""
    return templates.TemplateResponse(
        request,
        "health.html",
        {
            "snapshot": request.app.state.health.snapshot(),
            "alert_email": request.app.state.alert_email,
            "alert_after": request.app.state.alert_after_minutes,
        },
    )


@router.get("/tableau-de-bord", response_class=HTMLResponse)
def dashboard(request: Request) -> Response:
    stats = _service(request).dashboard(
        today=date.today(), manual_minutes_per_order=request.app.state.manual_minutes_per_order
    )
    return templates.TemplateResponse(
        request,
        "dashboard.html",
        {"stats": stats, "minutes_per_order": request.app.state.manual_minutes_per_order},
    )


@router.post("/boite")
def collect(request: Request) -> Response:
    """Relève la boîte mail : chaque mail devient une ou plusieurs commandes à revoir."""
    report = request.app.state.health.run_collect(
        lambda: collect_mail(
            request.app.state.inbox,
            _service(request),
            allowed_senders=request.app.state.allowed_senders,
            attempts=request.app.state.mail_attempts,
        )
    )
    message = report.summary + "".join(
        f" — {problem}" for problem in (*report.skipped, *report.failed)
    )
    return RedirectResponse(f"/?info={quote(message)}", status_code=303)


@router.get("/commandes/{review_id}", response_class=HTMLResponse)
def show(request: Request, review_id: str, erreur: str | None = None) -> Response:
    try:
        review = _service(request).get(review_id)
    except CopiloteError as exc:
        return RedirectResponse(f"/?erreur={quote(str(exc))}", 303)
    return templates.TemplateResponse(
        request, "review.html", _context(_service(request), review, erreur)
    )


@router.get("/commandes/{review_id}/document")
def document(request: Request, review_id: str) -> Response:
    """Le document original (PDF, mail…), affiché à côté de la lecture du copilote."""
    try:
        review = _service(request).get(review_id)
    except CopiloteError:
        return Response("commande introuvable", status_code=404)
    path = safe_document(review.document_path, request.app.state.upload_dir)
    if path is None:
        return Response("document non disponible", status_code=404)
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return FileResponse(
            path,
            media_type="application/pdf",
            filename=review.source.split(" — ")[0],
            content_disposition_type="inline",  # affiché dans la page, pas téléchargé
        )
    if suffix == ".eml":
        return templates.TemplateResponse(request, "mail_view.html", {"mail": read_mail(path)})
    if suffix in {".txt", ".md"}:
        return FileResponse(path, media_type="text/plain; charset=utf-8")
    if suffix in _IMAGE_TYPES:  # photo ou scan du bon : affichée à côté de la lecture
        return FileResponse(
            path, media_type=_IMAGE_TYPES[suffix], content_disposition_type="inline"
        )
    # Excel, Word, HTML : téléchargement (un HTML reçu n'est jamais exécuté dans la page).
    return FileResponse(path, filename=review.source.split(" — ")[0])


@router.post("/commandes/{review_id}/corriger")
async def correct(request: Request, review_id: str) -> Response:
    form = await request.form()
    version = int(str(form.get("version", "0")))
    corrections = {
        key.removeprefix("f:"): str(value) for key, value in form.items() if key.startswith("f:")
    }
    try:
        _service(request).correct(review_id, corrections, by=_user(request), version=version)
    except CopiloteError as exc:
        return _back(review_id, str(exc))
    return _back(review_id)


@router.post("/commandes/{review_id}/verifier")
def acknowledge(
    request: Request,
    review_id: str,
    index: Annotated[int, Form()],
    version: Annotated[int, Form()],
) -> Response:
    try:
        _service(request).acknowledge(review_id, index, by=_user(request), version=version)
    except CopiloteError as exc:
        return _back(review_id, str(exc))
    return _back(review_id)


@router.post("/commandes/{review_id}/valider")
def validate(request: Request, review_id: str, version: Annotated[int, Form()]) -> Response:
    try:
        _service(request).validate_and_send(review_id, by=_user(request), version=version)
    except CopiloteError as exc:
        return _back(review_id, str(exc))
    return _back(review_id)


@router.post("/commandes/{review_id}/supprimer")
def delete(request: Request, review_id: str, version: Annotated[int, Form()]) -> Response:
    try:
        review = _service(request).delete(review_id, by=_user(request), version=version)
    except CopiloteError as exc:
        return _back(review_id, str(exc))
    return RedirectResponse(f"/?info={quote(f'Commande supprimée : {review.source}')}", 303)


@router.post("/commandes/{review_id}/envoyer")
def send_reply(
    request: Request,
    review_id: str,
    destinataire: Annotated[str, Form()],
    objet: Annotated[str, Form()],
    message: Annotated[str, Form()],
    version: Annotated[int, Form()],
) -> Response:
    """Envoie au client le mail relu par l'ADV (clic humain obligatoire)."""
    try:
        _service(request).send_reply(
            review_id,
            to=destinataire,
            subject=objet,
            body=message,
            by=_user(request),
            version=version,
        )
    except CopiloteError as exc:
        return _back(review_id, str(exc))
    return _back(review_id)


@router.post("/commandes/{review_id}/reponse")
def prepare_reply(request: Request, review_id: str, version: Annotated[int, Form()]) -> Response:
    """L'assistant (agent) prépare le mail au client ; rien n'est envoyé."""
    try:
        _service(request).prepare_reply(review_id, by=_user(request), version=version)
    except CopiloteError as exc:  # dont LLMError : Ollama arrêté
        return _back(review_id, str(exc))
    return _back(review_id)


def _context(service: ReviewService, review: OrderReview, error: str | None) -> dict[str, object]:
    check = service.check(review)
    status = service.status(review)
    return {
        "review": review,
        "check": check,
        "status": status,
        "can_prepare_reply": service.has_assistant and status in {Status.TO_FIX, Status.REFUSED},
        "refused": status is Status.REFUSED,
        "has_document": bool(review.document_path),
        "mail_sender": service.mail_sender_address,
        "document_kind": (review.document_path or "").rsplit(".", 1)[-1].lower(),
        # Une commande refusée reste corrigeable : la référence peut être une erreur de
        # lecture ou une faute de frappe (audit E1). La validation, elle, reste bloquée.
        "editable": review.stage is Stage.DRAFT,
        "error": error,
        "header_fields": HEADER_FIELDS,
        "line_fields": LINE_FIELDS,
        # check.anomalies = anomalies de lecture (une par une : chacune a son bouton
        # « J'ai vérifié ») PUIS contrôles, regroupés (« Lignes 1 à 10 : TVA absente »).
        "rule_anomalies": group_anomalies(check.anomalies[len(review.extraction_anomalies) :]),
        "blocking": Severity.BLOCKING,
    }
