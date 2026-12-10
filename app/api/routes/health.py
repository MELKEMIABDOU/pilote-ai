"""``/health`` : pour un outil de surveillance (Uptime Kuma…), sans connexion.

200 + ``{"status": "ok"}`` quand tout va bien ; 503 + les codes des problèmes sinon. Aucun
détail (adresse, message d'erreur) : la page n'est pas protégée par mot de passe.
"""

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter(tags=["health"])


@router.get("/health")
def health(request: Request) -> JSONResponse:
    monitor = getattr(request.app.state, "health", None)
    if monitor is None:
        return JSONResponse({"status": "ok"})
    snapshot = monitor.snapshot()
    if snapshot.ok:
        return JSONResponse({"status": "ok"})
    return JSONResponse(
        {"status": "degraded", "problems": [problem.code for problem in snapshot.problems]},
        status_code=503,
    )
