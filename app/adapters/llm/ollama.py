"""Adaptateur ``StructuredLLM`` pour Ollama (modèle local : rien ne sort du PC).

API utilisée : ``POST /api/chat`` avec ``format`` = un JSON Schema (sortie structurée : le
modèle est contraint de produire un JSON valide pour ce schéma).
"""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from app.domain.errors import LLMError
from app.ports.llm import LlmStatus

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "qwen3:8b"
DEFAULT_URL = "http://127.0.0.1:11434"
# Durée pendant laquelle Ollama garde le modèle chargé après un appel (« 0 » = le libérer
# tout de suite, pour rendre la mémoire de la carte graphique).
DEFAULT_KEEP_ALIVE = "30m"
# Contexte (prompt + réponse) en tokens. 8192 tient avec qwen3:8b dans 8 Go de VRAM ; au-delà,
# une partie du modèle passe sur le CPU et tout ralentit. Ollama TRONQUE en silence un prompt
# trop long : le cas d'usage limite donc la taille du document envoyé.
DEFAULT_CONTEXT_TOKENS = 8192


class OllamaLLM:
    def __init__(
        self,
        model: str = DEFAULT_MODEL,
        *,
        base_url: str = DEFAULT_URL,
        timeout_seconds: float = 300.0,
        context_tokens: int = DEFAULT_CONTEXT_TOKENS,
        gpu_layers: int | None = None,
        keep_alive: str = DEFAULT_KEEP_ALIVE,
        threads: int | None = None,
        transport: httpx.BaseTransport | None = None,  # injectable pour les tests
    ) -> None:
        """``gpu_layers`` : nombre de couches du modèle sur la carte graphique (``None`` =
        Ollama choisit, en général toutes). Moins de couches = le GPU tire moins de puissance,
        le reste tourne sur le CPU, plus lentement. 0 = tout sur le CPU."""
        if gpu_layers is not None and gpu_layers < 0:
            raise ValueError("gpu_layers doit être >= 0")
        self._model = model
        self._base_url = base_url
        self._context_tokens = context_tokens
        self._gpu_layers = gpu_layers
        self._keep_alive = keep_alive
        self._threads = threads
        self._client = httpx.Client(base_url=base_url, timeout=timeout_seconds, transport=transport)

    @property
    def model_name(self) -> str:
        return self._model

    def generate_json(self, *, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        options: dict[str, Any] = {"temperature": 0, "num_ctx": self._context_tokens}
        if self._gpu_layers is not None:
            options["num_gpu"] = self._gpu_layers
        if self._threads is not None:
            # Les couches qui ne tiennent pas sur la carte graphique tournent sur le CPU, par
            # défaut sur TOUS les cœurs : CPU + GPU à fond en même temps = trop de puissance
            # pour un portable (vu : arrêt brutal pendant l'assistant).
            options["num_thread"] = self._threads
        body = {
            "model": self._model,
            "stream": False,
            # Garder le modèle en mémoire entre deux commandes : sinon Ollama le décharge après
            # 5 min et chaque relevé repaie le chargement (plusieurs secondes).
            "keep_alive": self._keep_alive,
            "format": schema,
            # Extraction = recopier, pas raisonner : le mode « réflexion » de qwen3 ne ferait
            # que ralentir (des centaines de tokens de raisonnement avant la réponse).
            "think": False,
            "options": options,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
        }
        try:
            response = self._client.post("/api/chat", json=body)
        except httpx.ConnectError as exc:
            raise LLMError(
                f"Ollama ne répond pas sur {self._base_url} : lancer l'application Ollama."
            ) from exc
        except httpx.TimeoutException as exc:
            raise LLMError(f"Ollama n'a pas répondu à temps (modèle {self._model}).") from exc
        except httpx.HTTPError as exc:
            # Ex. Ollama s'arrête en pleine réponse (RemoteProtocolError) : message clair
            # plutôt qu'une erreur technique (et une page 500 dans l'interface ADV).
            raise LLMError(
                f"Ollama s'est interrompu pendant la lecture ({type(exc).__name__}) : "
                "relancer Ollama puis réessayer."
            ) from exc

        if response.status_code == httpx.codes.NOT_FOUND:
            raise LLMError(
                f"Modèle {self._model} absent d'Ollama : le télécharger avec "
                f"`ollama pull {self._model}`."
            )
        if response.is_error:
            raise LLMError(f"Ollama a renvoyé l'erreur {response.status_code} : {response.text}")

        payload = response.json()
        logger.info(
            "llm call",
            extra={
                "model": self._model,
                "prompt_tokens": payload.get("prompt_eval_count"),
                "output_tokens": payload.get("eval_count"),
                "seconds": round(payload.get("total_duration", 0) / 1e9, 1),
            },
        )
        try:
            data = json.loads(payload["message"]["content"])
        except (KeyError, TypeError, json.JSONDecodeError) as exc:
            raise LLMError("la réponse d'Ollama n'est pas un JSON valide") from exc
        if not isinstance(data, dict):
            raise LLMError("la réponse d'Ollama n'est pas un objet JSON")
        return data

    def status(self) -> LlmStatus:
        """Ollama répond-il, et le modèle configuré est-il installé ? (page « Santé »)"""
        try:
            installed = self._client.get("/api/tags", timeout=5).json().get("models", [])
            running = self._client.get("/api/ps", timeout=5).json().get("models", [])
        except (httpx.HTTPError, ValueError, AttributeError):
            return LlmStatus(model=self._model, reachable=False, model_available=False)
        names = {str(model.get("name", "")) for model in installed}
        return LlmStatus(
            model=self._model,
            reachable=True,
            model_available=self._model in names or f"{self._model}:latest" in names,
            loaded=tuple(str(model.get("name", "")) for model in running),
        )

    def close(self) -> None:
        self._client.close()
