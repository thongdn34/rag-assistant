"""Application settings from environment variables (see .env.example); secrets also from files (SPEC §13)."""

import logging
import os
import uuid
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import SplitResult, urlsplit

from psycopg.conninfo import make_conninfo
from pydantic import AwareDatetime, Field, SecretStr, field_validator, model_validator
from pydantic.fields import FieldInfo
from pydantic_settings import (
    BaseSettings,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)
from sqlalchemy.engine import URL, make_url

# Repo checkout layout: backend/app/core/settings.py → repo root is three levels above `app/`.
_REPO_SEED_DIR = Path(__file__).resolve().parents[3] / "data" / "seed"

# Placeholders shipped in this repo; anyone can sign a token with them.
_PLACEHOLDER_SECRET_MARKER = "change-me"
_MIN_JWT_SECRET_LENGTH = 32
_MIN_ADMIN_PASSWORD_LENGTH = 12
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_ENTRA_ISSUER = "https://login.microsoftonline.com/{tenant}/v2.0"
_CALLBACK_PATH = "/auth/oidc/callback"
_MIN_AUDIT_DAYS = 90
_ROTATION_MARGIN = timedelta(minutes=60)
"""How much later than one token lifetime the previous signing key may still be accepted."""

SECRET_FIELDS: tuple[str, ...] = (
    "jwt_secret",
    "jwt_secret_previous",
    "jwt_secret_previous_expires_at",
    "anthropic_api_key",
    "admin_password",
    "alert_webhook_url",
    "langfuse_secret_key",
    "browser_service_key",
    "teams_app_password",
    "oidc_client_secret",
    "database_password",
)
"""Settings that may also come from the file named by `<NAME>_FILE` (Compose file secrets)."""


class SecretFileSource(PydanticBaseSettingsSource):
    """`<NAME>_FILE` for `SECRET_FIELDS`, read from the process environment (not from `.env`).

    Fails closed: a file that cannot be read, or a value given both ways, stops the process. An empty file
    counts as unset, so the validators decide what a missing secret means. Messages name variables only.
    """

    def get_field_value(self, field: FieldInfo, field_name: str) -> tuple[Any, str, bool]:
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        environment = {name.upper(): value for name, value in os.environ.items()}
        values: dict[str, Any] = {}
        for field_name in SECRET_FIELDS:
            name = field_name.upper()
            path = environment.get(f"{name}_FILE")
            if not path:
                continue
            if environment.get(name):
                raise ValueError(f"{name} and {name}_FILE are both set; keep one.")
            try:
                text = Path(path).read_text(encoding="utf-8").strip()
            except (OSError, UnicodeError) as exc:
                raise ValueError(f"{name}_FILE cannot be read ({type(exc).__name__}).") from None
            if text:
                values[field_name] = text
        return values


def _weak_secret(value: str) -> bool:
    return _PLACEHOLDER_SECRET_MARKER in value or len(value) < _MIN_JWT_SECRET_LENGTH


class Settings(BaseSettings):
    # A refused setting must not print the other values: they include secrets.
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", hide_input_in_errors=True
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        files = SecretFileSource(settings_cls)
        return init_settings, files, env_settings, dotenv_settings, file_secret_settings

    # Database: async SQLAlchemy URL (asyncpg). The psycopg URL for the LangGraph checkpointer is derived.
    database_url: str = "postgresql+asyncpg://mhc:mhc@localhost:5432/mhc"
    database_url_sync: str | None = None
    database_password: SecretStr | None = None
    """Put into both URLs, which then need none (`DATABASE_PASSWORD_FILE` with the secrets overlay)."""

    # "dev" accepts the placeholder JWT secret; anything else must bring its own.
    app_env: Literal["dev", "prod"] = "prod"

    # Auth
    jwt_secret: SecretStr = SecretStr("change-me-in-env")
    jwt_ttl_minutes: int = 480
    # Key rotation (SPEC §4): the key signed with before, accepted for verification until it expires.
    jwt_secret_previous: SecretStr | None = None
    jwt_secret_previous_expires_at: AwareDatetime | None = None
    service_jwt_ttl_seconds: int = 60

    # Sign-on (SPEC §7). Unset: `demo` when APP_ENV=dev, else `oidc`. Everything below is for `oidc` only and
    # is checked when the api starts (`require_sso`), so the mcp process needs none of it.
    auth_mode: Literal["demo", "oidc"] | None = None
    oidc_tenant_id: str | None = None
    oidc_client_id: str | None = None
    oidc_client_secret: SecretStr | None = None
    oidc_issuer: str | None = None
    """Development only, loopback only (the mock identity provider); unset = the tenant's Entra issuer."""
    oidc_redirect_uri: str | None = None
    oidc_employee_claim: str | None = None
    """ID token claim holding the employee code (`employees.code`); unset = users get no employee record."""
    web_base_url: str | None = None
    directory_map_file: Path | None = None
    sso_session_minutes: int = Field(default=60, ge=1, le=720)
    teams_directory_max_age_hours: int = Field(default=24, ge=1, le=720)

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

    # Retention in days (SPEC §13, `scripts/retention.py`); 0 keeps the data.
    retention_chat_days: int = Field(default=0, ge=0)
    retention_checkpoint_days: int = Field(default=0, ge=0)
    retention_meeting_days: int = Field(default=0, ge=0)
    retention_erp_screenshot_days: int = Field(default=0, ge=0)
    retention_audit_days: int = Field(default=0, ge=0)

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
        "database_url_sync",
        "database_password",
        "jwt_secret_previous",
        "jwt_secret_previous_expires_at",
        "teams_app_id",
        "teams_app_password",
        "teams_tenant_id",
        "auth_mode",
        "oidc_tenant_id",
        "oidc_client_id",
        "oidc_client_secret",
        "oidc_issuer",
        "oidc_redirect_uri",
        "oidc_employee_claim",
        "web_base_url",
        "directory_map_file",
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
        if self.app_env != "dev" and _weak_secret(self.jwt_secret.get_secret_value()):
            raise ValueError(
                "JWT_SECRET is a placeholder or shorter than 32 characters. Set a random one "
                "(openssl rand -hex 32), or APP_ENV=dev for local development."
            )
        return self

    @model_validator(mode="after")
    def _require_bounded_previous_key(self) -> "Settings":
        """A forgotten previous key must end by itself, so it needs an end time that is not far away. One that
        has ended is ignored: a restart long after a rotation must not fail."""
        previous = self.jwt_secret_previous
        if previous is None:
            return self
        expires = self.jwt_secret_previous_expires_at
        if expires is None:
            raise ValueError("JWT_SECRET_PREVIOUS needs JWT_SECRET_PREVIOUS_EXPIRES_AT (epoch seconds).")
        now = datetime.now(UTC)
        if expires > now + timedelta(minutes=self.jwt_ttl_minutes) + _ROTATION_MARGIN:
            raise ValueError(
                "JWT_SECRET_PREVIOUS_EXPIRES_AT is more than JWT_TTL_MINUTES plus one hour from now."
            )
        if expires <= now:
            # The standard logger: a script's answer on stdout (`deploy/*.sh` read it) must stay clean.
            logging.getLogger(__name__).warning("previous_jwt_key_expired: the previous key is ignored")
            return self
        value = previous.get_secret_value()
        if value == self.jwt_secret.get_secret_value():
            raise ValueError("JWT_SECRET_PREVIOUS is the same as JWT_SECRET.")
        if self.app_env != "dev" and _weak_secret(value):
            raise ValueError("JWT_SECRET_PREVIOUS is a placeholder or shorter than 32 characters.")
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
    def _refuse_demo_sign_on_for_private_data(self) -> "Settings":
        """Demo sign-on gives an account to whoever asks, so in production it is for the public demo only."""
        if self.sign_on == "demo" and self.app_env != "dev" and not self.public_demo:
            raise ValueError(
                "APP_ENV=prod with demo sign-on needs PUBLIC_DEMO=true. For real users set AUTH_MODE=oidc "
                "(docker-compose.sso.yml)."
            )
        if self.sign_on == "oidc" and self.public_demo:
            raise ValueError("AUTH_MODE=oidc and PUBLIC_DEMO=true exclude each other.")
        return self

    @field_validator("retention_audit_days")
    @classmethod
    def _keep_audit_long_enough(cls, value: int) -> int:
        if 0 < value < _MIN_AUDIT_DAYS:
            raise ValueError("RETENTION_AUDIT_DAYS is 0 (keep) or at least 90.")
        return value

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
        if self.sign_on == "demo" and not self.teams_user_map:
            raise ValueError("TEAMS_ENABLED needs TEAMS_USER_MAP: without it nobody may use the bot.")
        return self

    @property
    def sign_on(self) -> Literal["demo", "oidc"]:
        """The sign-on mode in force (`AUTH_MODE`, or the default for `APP_ENV`)."""
        return self.auth_mode or ("demo" if self.app_env == "dev" else "oidc")

    @property
    def issuer(self) -> str:
        """The OpenID issuer SSO users come from (only meaningful with `oidc`)."""
        if self.oidc_issuer:
            return self.oidc_issuer
        return _ENTRA_ISSUER.format(tenant=(self.oidc_tenant_id or "").lower())

    @property
    def web_origin(self) -> str:
        """`scheme://host[:port]` of the portal as a browser writes it in `Origin`."""
        parts = urlsplit(self.web_base_url or "")
        host = parts.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        default = {"http": 80, "https": 443}.get(parts.scheme)
        port = "" if parts.port in (None, default) else f":{parts.port}"
        return f"{parts.scheme}://{host}{port}"

    def require_sso(self) -> None:
        """Refuse an incomplete or unsafe SSO setup. Called by the api before it serves anything."""
        missing = [
            name
            for name, value in (
                ("OIDC_TENANT_ID", self.oidc_tenant_id),
                ("OIDC_CLIENT_ID", self.oidc_client_id),
                ("OIDC_CLIENT_SECRET", self.oidc_client_secret),
                ("OIDC_REDIRECT_URI", self.oidc_redirect_uri),
                ("WEB_BASE_URL", self.web_base_url),
                ("DIRECTORY_MAP_FILE", self.directory_map_file),
            )
            if not value
        ]
        if missing:
            raise ValueError(f"AUTH_MODE=oidc needs {', '.join(missing)}.")
        try:
            uuid.UUID(self.oidc_tenant_id or "")
        except ValueError:
            raise ValueError("OIDC_TENANT_ID must be the tenant's GUID (not `common`).") from None
        if self.oidc_issuer:
            issuer = urlsplit(self.oidc_issuer)
            if self.app_env != "dev" or issuer.hostname not in _LOOPBACK_HOSTS:
                raise ValueError("OIDC_ISSUER may only point at this machine, with APP_ENV=dev.")
        redirect = self._public_url("OIDC_REDIRECT_URI", self.oidc_redirect_uri or "")
        if not redirect.path.endswith(_CALLBACK_PATH):
            raise ValueError(f"OIDC_REDIRECT_URI must end in {_CALLBACK_PATH}.")
        web = self._public_url("WEB_BASE_URL", self.web_base_url or "")
        if web.path not in ("", "/"):
            raise ValueError("WEB_BASE_URL is the portal's origin, without a path.")
        if "*" in self.cors_origins:
            raise ValueError("CORS_ORIGINS cannot be * with AUTH_MODE=oidc (requests carry a cookie).")
        if self.teams_enabled:
            if self.teams_user_map:
                raise ValueError("TEAMS_USER_MAP must be empty with AUTH_MODE=oidc (SSO users only).")
            if (self.teams_tenant_id or "").lower() != (self.oidc_tenant_id or "").lower():
                raise ValueError("TEAMS_TENANT_ID must equal OIDC_TENANT_ID.")

    def _public_url(self, name: str, value: str) -> SplitResult:
        """https, or plain http to this machine in development; no user info, query or fragment."""
        parts = urlsplit(value)
        local = self.app_env == "dev" and parts.scheme == "http" and parts.hostname in _LOOPBACK_HOSTS
        if not (parts.scheme == "https" or local) or not parts.hostname:
            raise ValueError(f"{name} must be an https URL.")
        if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
            raise ValueError(f"{name} cannot carry user info, a query or a fragment.")
        return parts

    @property
    def accepted_previous_jwt_secret(self) -> str | None:
        """The previous signing key while it may still verify a token; checked against the clock each time."""
        previous, expires = self.jwt_secret_previous, self.jwt_secret_previous_expires_at
        if previous is None or expires is None or datetime.now(UTC) >= expires:
            return None
        return previous.get_secret_value()

    @property
    def db_url(self) -> URL:
        """The SQLAlchemy URL to connect with (`str()` of it hides the password)."""
        url = make_url(self.database_url)
        if self.database_password is not None:
            url = url.set(password=self.database_password.get_secret_value())
        return url

    @property
    def checkpointer_url(self) -> str:
        """Plain libpq conninfo for psycopg3 (LangGraph Postgres checkpointer). Never log it."""
        url = self.database_url_sync or self.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
        if self.database_password is None:
            return url
        return make_conninfo(url, password=self.database_password.get_secret_value())


@lru_cache
def get_settings() -> Settings:
    return Settings()
