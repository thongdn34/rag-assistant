"""Application settings from environment variables (see .env.example)."""

import uuid
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# Repo checkout layout: backend/app/core/settings.py → repo root is three levels above `app/`.
_REPO_SEED_DIR = Path(__file__).resolve().parents[3] / "data" / "seed"

# Placeholders shipped in this repo; anyone can sign a token with them.
_PLACEHOLDER_SECRET_MARKER = "change-me"
_MIN_JWT_SECRET_LENGTH = 32
_MIN_ADMIN_PASSWORD_LENGTH = 12


class Settings(BaseSettings):
    # A refused setting must not print the other values: they include secrets.
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    # Database: async SQLAlchemy URL (asyncpg). The psycopg URL for the LangGraph checkpointer is derived.
    database_url: str = "postgresql+asyncpg://mhc:mhc@localhost:5432/mhc"
    database_url_sync: str | None = None

    # "dev" accepts the placeholder JWT secret; anything else must bring its own.
    app_env: Literal["dev", "prod"] = "prod"

    # Auth
    jwt_secret: SecretStr = SecretStr("change-me-in-env")
    jwt_ttl_minutes: int = 480
    service_jwt_ttl_seconds: int = 60

    # Request limits per minute (per client IP for login, per user for the rest); 0 turns a limit off.
    rate_limit_login: int = 30
    rate_limit_chat: int = 30
    rate_limit_upload: int = 20

    # Public demo (SPEC §7): admin needs a password, uploads are limited, API docs are off.
    public_demo: bool = False
    admin_password: SecretStr | None = None
    demo_max_upload_mb: int = 5
    demo_max_pages: int = 10
    demo_max_uploads: int = 20
    demo_max_audio_seconds: int = 180

    # Model tokens per day across all users (0 = no limit) and an optional webhook for 50/80/100 % alerts.
    daily_token_budget: int = 0
    alert_webhook_url: SecretStr | None = None

    # Optional Langfuse tracing (on when both keys are set). Content is redacted unless capture is on.
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_host: str = "https://cloud.langfuse.com"
    langfuse_capture_content: bool = False

    # Microsoft Teams adapter (SPEC §7, deploy/teams/). Off unless enabled; then all of it is required.
    teams_enabled: bool = False
    teams_app_id: str | None = None
    teams_app_password: SecretStr | None = None
    teams_tenant_id: str | None = None
    teams_user_map: Annotated[dict[str, str], NoDecode] = Field(default_factory=dict[str, str])
    """Entra object id (lowercase) → app username: the only way a Teams user reaches the assistant."""
    teams_service_url_hosts: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["smba.trafficmanager.net"]
    )

    # LLM
    llm_provider: Literal["anthropic", "mock"] = "mock"
    anthropic_api_key: SecretStr | None = None
    llm_model: str = "claude-sonnet-5-5"
    llm_light_model: str = "claude-haiku-5-5"

    # Embeddings
    embeddings_provider: Literal["bge", "hash"] = "bge"
    embedder_url: str = "http://localhost:8200"
    embedding_dim: int = 1024

    # Meeting recordings (SPEC §7): `whisper` calls the optional transcriber service, `mock` is offline.
    transcriber_provider: Literal["mock", "whisper"] = "mock"
    transcriber_url: str = "http://localhost:8300"
    meeting_max_seconds: int = 3600

    # Learning loop: minimum cosine similarity between the question and an approved skill/experience
    # for it to be injected into the prompt (0.55 suits bge-m3; hash embeddings need a lower value).
    skill_min_similarity: float = 0.55
    skill_eval_required: bool = False
    """Approve a skill only after it passed a replay on the current real model (`app/learning/gate.py`).
    Off by default: it needs a paid model, and the scripted mock never counts."""

    # Services and storage
    mcp_base_url: str = "http://localhost:8100"
    # Browser agent (SPEC §7): the mcp process signs one-use grants for the browser service with this key.
    # Without it the `erp` tools answer that the ERP is not configured.
    browser_url: str = "http://localhost:8500"
    browser_service_key: SecretStr | None = None
    data_dir: Path = Path("./data")
    # Seed documents + manifest.yaml (compose mounts data/seed read-only at /seed).
    seed_dir: Path = _REPO_SEED_DIR
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["http://localhost:3000"])

    @field_validator(
        "anthropic_api_key",
        "admin_password",
        "alert_webhook_url",
        "langfuse_public_key",
        "langfuse_secret_key",
        "browser_service_key",
        "teams_app_id",
        "teams_app_password",
        "teams_tenant_id",
        mode="before",
    )
    @classmethod
    def _empty_key_is_none(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("teams_user_map", mode="before")
    @classmethod
    def _parse_teams_user_map(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        mapping: dict[str, str] = {}
        for entry in filter(None, (part.strip() for part in value.split(","))):
            object_id, separator, username = (part.strip() for part in entry.partition("="))
            if not separator or not username:
                raise ValueError("TEAMS_USER_MAP entries are <Entra object id>=<username>.")
            key = str(uuid.UUID(object_id))
            if key in mapping:
                raise ValueError("TEAMS_USER_MAP lists an object id twice.")
            mapping[key] = username
        return mapping

    @field_validator("cors_origins", "teams_service_url_hosts", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @model_validator(mode="after")
    def _require_real_secret_outside_dev(self) -> "Settings":
        secret = self.jwt_secret.get_secret_value()
        weak = _PLACEHOLDER_SECRET_MARKER in secret or len(secret) < _MIN_JWT_SECRET_LENGTH
        if self.app_env != "dev" and weak:
            raise ValueError(
                "JWT_SECRET is a placeholder or shorter than 32 characters. Set a random one "
                "(openssl rand -hex 32), or APP_ENV=dev for local development."
            )
        return self

    @model_validator(mode="after")
    def _require_real_browser_key_outside_dev(self) -> "Settings":
        key = self.browser_service_key
        if self.app_env == "dev" or key is None:
            return self
        value = key.get_secret_value()
        if _PLACEHOLDER_SECRET_MARKER in value or len(value) < _MIN_JWT_SECRET_LENGTH:
            raise ValueError(
                "BROWSER_SERVICE_KEY is a placeholder or shorter than 32 characters (openssl rand -hex 32)."
            )
        return self

    @model_validator(mode="after")
    def _require_long_admin_password_in_public_demo(self) -> "Settings":
        password = self.admin_password
        if self.public_demo and password and len(password.get_secret_value()) < _MIN_ADMIN_PASSWORD_LENGTH:
            raise ValueError("ADMIN_PASSWORD must have at least 12 characters in a public demo.")
        return self

    @model_validator(mode="after")
    def _require_complete_teams_setup(self) -> "Settings":
        if not self.teams_enabled:
            return self
        for name, value in (("TEAMS_APP_ID", self.teams_app_id), ("TEAMS_TENANT_ID", self.teams_tenant_id)):
            try:
                uuid.UUID(value or "")
            except ValueError:
                raise ValueError(f"TEAMS_ENABLED needs {name} (a GUID).") from None
        if self.teams_app_password is None:
            raise ValueError("TEAMS_ENABLED needs TEAMS_APP_PASSWORD (the bot's client secret).")
        if not self.teams_user_map:
            raise ValueError("TEAMS_ENABLED needs TEAMS_USER_MAP: without it nobody may use the bot.")
        return self

    @property
    def checkpointer_url(self) -> str:
        """Plain libpq URL for psycopg3 (LangGraph Postgres checkpointer)."""
        if self.database_url_sync:
            return self.database_url_sync
        return self.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)


@lru_cache
def get_settings() -> Settings:
    return Settings()
