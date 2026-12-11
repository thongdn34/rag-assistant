"""Application settings from environment variables (see .env.example)."""

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

# Repo checkout layout: backend/app/core/settings.py → repo root is three levels above `app/`.
_REPO_SEED_DIR = Path(__file__).resolve().parents[3] / "data" / "seed"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Database: async SQLAlchemy URL (asyncpg). The psycopg URL for the LangGraph checkpointer is derived.
    database_url: str = "postgresql+asyncpg://mhc:mhc@localhost:5432/mhc"
    database_url_sync: str | None = None

    # Auth
    jwt_secret: SecretStr = SecretStr("change-me-in-env")
    jwt_ttl_minutes: int = 480
    service_jwt_ttl_seconds: int = 60

    # LLM
    llm_provider: Literal["anthropic", "mock"] = "mock"
    anthropic_api_key: SecretStr | None = None
    llm_model: str = "claude-sonnet-5-5"
    llm_light_model: str = "claude-haiku-5-5"

    # Embeddings
    embeddings_provider: Literal["bge", "hash"] = "bge"
    embedder_url: str = "http://localhost:8200"
    embedding_dim: int = 1024

    # Learning loop: minimum cosine similarity between the question and an approved skill/experience
    # for it to be injected into the prompt (0.55 suits bge-m3; hash embeddings need a lower value).
    skill_min_similarity: float = 0.55

    # Services and storage
    mcp_base_url: str = "http://localhost:8100"
    data_dir: Path = Path("./data")
    # Seed documents + manifest.yaml (compose mounts data/seed read-only at /seed).
    seed_dir: Path = _REPO_SEED_DIR
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["http://localhost:3000"])

    @field_validator("anthropic_api_key", mode="before")
    @classmethod
    def _empty_key_is_none(cls, value: object) -> object:
        return None if value == "" else value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value

    @property
    def checkpointer_url(self) -> str:
        """Plain libpq URL for psycopg3 (LangGraph Postgres checkpointer)."""
        if self.database_url_sync:
            return self.database_url_sync
        return self.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)


@lru_cache
def get_settings() -> Settings:
    return Settings()
