import pytest

from app.core.settings import Settings


def test_defaults_are_offline_safe(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("LLM_PROVIDER", "EMBEDDINGS_PROVIDER", "ANTHROPIC_API_KEY", "LLM_MODEL", "EMBEDDING_DIM"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert settings.llm_provider == "mock"
    assert settings.anthropic_api_key is None
    assert settings.llm_model == "claude-sonnet-5-5"
    assert settings.llm_light_model == "claude-haiku-5-5"
    assert settings.embedding_dim == 1024
    assert settings.service_jwt_ttl_seconds == 60


def test_env_parsing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/x")
    monkeypatch.delenv("DATABASE_URL_SYNC", raising=False)
    monkeypatch.setenv("CORS_ORIGINS", "http://a.test, http://b.test")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.setenv("EMBEDDINGS_PROVIDER", "hash")
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert settings.checkpointer_url == "postgresql://u:p@db:5432/x"
    assert settings.cors_origins == ["http://a.test", "http://b.test"]
    assert settings.anthropic_api_key is None
    assert settings.embeddings_provider == "hash"


@pytest.mark.parametrize("secret", ["change-me-local-dev-only-use-at-least-32-bytes", "short"])
def test_weak_jwt_secret_is_refused_outside_dev(monkeypatch: pytest.MonkeyPatch, secret: str) -> None:
    monkeypatch.setenv("JWT_SECRET", secret)
    monkeypatch.setenv("APP_ENV", "prod")
    with pytest.raises(ValueError, match="JWT_SECRET"):
        Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    monkeypatch.setenv("APP_ENV", "dev")
    settings = Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
    assert settings.jwt_secret.get_secret_value() == secret


def test_app_env_defaults_to_prod(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("JWT_SECRET", "a" * 64)
    assert Settings(_env_file=None).app_env == "prod"  # pyright: ignore[reportCallIssue]


def test_invalid_provider_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    with pytest.raises(ValueError):
        Settings(_env_file=None)  # pyright: ignore[reportCallIssue]
