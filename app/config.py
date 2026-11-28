"""Configuration lue depuis les variables d'environnement (préfixe ``COPILOTE_``) ou ``.env``."""

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="COPILOTE_", env_file=".env", extra="ignore")

    app_name: str = "Copilote ADV"
    environment: Literal["dev", "test", "prod"] = "dev"
    log_level: LogLevel = "INFO"

    # RAG
    embedding_model: str = "Qwen/Qwen3-Embedding-0.6B"
    vector_store_path: Path = Path("data/vector_store.db")

    # Lecture des bons de commande (LLM local via Ollama)
    llm_model: str = "qwen3:8b"
    ollama_url: str = "http://127.0.0.1:11434"
    # Couches du modèle sur la carte graphique (None = toutes). À baisser si le PC chauffe ou
    # s'éteint sous la charge : plus lent, mais le GPU tire moins de puissance.
    llm_gpu_layers: int | None = None

    # Revue ADV (page web locale)
    review_db_path: Path = Path("data/reviews.db")
    erp_db_path: Path = Path("data/fake_erp.db")  # faux ERP, en attendant le vrai
    upload_dir: Path = Path("data/uploads")
    inbox_dir: Path = Path("data/inbox")  # boîte de réception : y déposer les mails (.eml)
    adv_user: str = "adv"  # nom inscrit dans le journal (pas encore de connexion)
    # Profils clients (tarif, minimum, blocage). Fichier absent = pas de contrôle de tarif.
    customers_path: Path = Path("config/clients.json")
    # Tri automatique (mode observation) : plafond HT d'une commande « simple ».
    auto_max_total_ht: Decimal = Decimal("1000")

    # Serveur MCP : le SEUL client dont l'agent peut lire les documents (obligatoire pour le
    # lancer). Fixé par la configuration, jamais choisi par l'agent.
    mcp_client_id: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
