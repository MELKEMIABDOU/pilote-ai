"""Configuration lue depuis les variables d'environnement (préfixe ``COPILOTE_``) ou ``.env``."""

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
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
    # Temps pendant lequel Ollama garde le modèle chargé entre deux commandes (« 0 » = libérer
    # la carte graphique tout de suite).
    llm_keep_alive: str = "30m"
    # Cœurs du processeur utilisés par l'IA (Ollama, et le modèle d'embeddings du RAG).
    # None = tous. Sur un portable qui chauffe ou s'éteint : 4 (moins de puissance demandée).
    llm_threads: int | None = Field(default=None, ge=1)
    # Repos (secondes) entre deux appels à l'IA d'une même tâche (étapes de l'assistant) :
    # laisse le PC refroidir. 0 = pas de pause.
    llm_pause_seconds: float = Field(default=0.0, ge=0)

    # Revue ADV (page web locale)
    review_db_path: Path = Path("data/reviews.db")
    erp_db_path: Path = Path("data/fake_erp.db")  # faux ERP, en attendant le vrai
    upload_dir: Path = Path("data/uploads")
    inbox_dir: Path = Path("data/inbox")  # boîte de réception : y déposer les mails (.eml)
    # Vraie boîte mail (IMAP). Si imap_user est vide, on utilise le dossier inbox_dir.
    imap_host: str = "imap.gmail.com"
    smtp_host: str = "smtp.gmail.com"  # envoi des réponses aux clients (même compte)
    imap_user: str | None = None
    imap_password: SecretStr | None = None  # Gmail : « mot de passe d'application »
    # Relevé automatique toutes les N minutes (0 = désactivé : bouton seulement).
    mail_poll_minutes: int = Field(default=0, ge=0)
    # Gmail : garder les mails traités dans la boîte de réception (libellé seulement).
    mail_keep_in_inbox: bool = True
    # Expéditeurs acceptés, séparés par des virgules (adresses ou domaines, ex.
    # « achats@epicerie.fr,@client.fr »). Vide = tous, sauf les mails automatiques.
    mail_allowed_senders: str = ""
    # Santé : vérification de l'IA toutes les N secondes (0 = jamais) ; alerte par mail à
    # cette adresse quand un problème dure plus de N minutes (vide = pas d'alerte).
    health_check_seconds: int = Field(default=60, ge=0)
    alert_email: str | None = None
    alert_after_minutes: int = Field(default=10, ge=1)

    @property
    def allowed_senders(self) -> tuple[str, ...]:
        return tuple(s.strip() for s in self.mail_allowed_senders.split(",") if s.strip())

    adv_user: str = "adv"  # nom dans le journal pour les actions sans connexion (CLI)
    users_path: Path = Path("data/users.json")  # comptes ADV (empreintes, jamais en clair)
    session_secret_path: Path = Path("data/session_secret")  # clé de signature des sessions
    # Profils clients (tarif, minimum, blocage). Fichier absent = pas de contrôle de tarif.
    customers_path: Path = Path("config/clients.json")
    # Catalogue fournisseur (produits vendus + TVA). Fichier absent = pas de contrôle.
    catalogue_path: Path = Path("config/catalogue.json")
    # Tri automatique (mode observation) : plafond HT d'une commande « simple ».
    auto_max_total_ht: Decimal = Decimal("1000")
    # Tableau de bord : minutes de saisie MANUELLE d'une commande (pour estimer le temps gagné).
    manual_minutes_per_order: int = Field(default=4, ge=0)

    # Serveur MCP : le SEUL client dont l'agent peut lire les documents (obligatoire pour le
    # lancer). Fixé par la configuration, jamais choisi par l'agent.
    mcp_client_id: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
