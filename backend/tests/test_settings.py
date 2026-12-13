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


# --- sign-on modes (SPEC §7) ----------------------------------------------------------------------

_TENANT = "11111111-1111-4111-8111-111111111111"
_SSO = {
    "APP_ENV": "prod",
    "AUTH_MODE": "oidc",
    "JWT_SECRET": "a" * 64,
    "OIDC_TENANT_ID": _TENANT,
    "OIDC_CLIENT_ID": "client",
    "OIDC_CLIENT_SECRET": "not-a-real-secret",
    "OIDC_REDIRECT_URI": "https://agent.example.com/api/auth/oidc/callback",
    "WEB_BASE_URL": "https://agent.example.com",
    "DIRECTORY_MAP_FILE": "/config/directory-map.yml",
    "CORS_ORIGINS": "https://agent.example.com",
}
_TEAMS = {
    "TEAMS_ENABLED": "true",
    "TEAMS_APP_ID": "11111111-2222-3333-4444-555555555555",
    "TEAMS_APP_PASSWORD": "not-a-real-bot-secret",
    "TEAMS_TENANT_ID": _TENANT,
}


def _settings_from(monkeypatch: pytest.MonkeyPatch, env: dict[str, str]) -> Settings:
    for name in (*_SSO, *_TEAMS, "PUBLIC_DEMO", "OIDC_ISSUER", "TEAMS_USER_MAP"):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


@pytest.mark.parametrize(
    ("env", "mode"),
    [
        ({"APP_ENV": "dev"}, "demo"),
        ({"APP_ENV": "prod", "JWT_SECRET": "a" * 64}, "oidc"),
        ({"APP_ENV": "dev", "AUTH_MODE": "oidc"}, "oidc"),
        ({"APP_ENV": "prod", "JWT_SECRET": "a" * 64, "AUTH_MODE": "demo", "PUBLIC_DEMO": "true"}, "demo"),
        ({"APP_ENV": "dev", "AUTH_MODE": ""}, "demo"),
    ],
)
def test_sign_on_mode(monkeypatch: pytest.MonkeyPatch, env: dict[str, str], mode: str) -> None:
    assert _settings_from(monkeypatch, env).sign_on == mode


def test_demo_sign_on_in_production_is_for_the_public_demo_only(monkeypatch: pytest.MonkeyPatch) -> None:
    env = {"APP_ENV": "prod", "JWT_SECRET": "a" * 64, "AUTH_MODE": "demo"}
    for extra in ({}, {"PUBLIC_DEMO": "false"}):
        with pytest.raises(ValueError, match="needs PUBLIC_DEMO=true"):
            _settings_from(monkeypatch, env | extra)
    with pytest.raises(ValueError, match="exclude each other"):
        _settings_from(monkeypatch, _SSO | {"PUBLIC_DEMO": "true"})


def test_a_complete_sso_setup_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings_from(monkeypatch, _SSO)
    settings.require_sso()
    assert settings.issuer == f"https://login.microsoftonline.com/{_TENANT}/v2.0"
    assert settings.web_origin == "https://agent.example.com"
    assert settings.sso_session_minutes == 60
    ported = _settings_from(monkeypatch, _SSO | {"WEB_BASE_URL": "https://Agent.Example.com:443/"})
    assert ported.web_origin == "https://agent.example.com"
    ported = _settings_from(monkeypatch, _SSO | {"WEB_BASE_URL": "https://agent.example.com:8443"})
    assert ported.web_origin == "https://agent.example.com:8443"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"OIDC_TENANT_ID": ""}, "needs OIDC_TENANT_ID"),
        ({"OIDC_CLIENT_ID": ""}, "needs OIDC_CLIENT_ID"),
        ({"OIDC_CLIENT_SECRET": ""}, "needs OIDC_CLIENT_SECRET"),
        ({"OIDC_REDIRECT_URI": ""}, "needs OIDC_REDIRECT_URI"),
        ({"WEB_BASE_URL": ""}, "needs WEB_BASE_URL"),
        ({"DIRECTORY_MAP_FILE": ""}, "needs DIRECTORY_MAP_FILE"),
        ({"OIDC_TENANT_ID": "common"}, "tenant's GUID"),
        ({"OIDC_ISSUER": "https://evil.example/v2.0"}, "OIDC_ISSUER"),
        ({"OIDC_ISSUER": "http://localhost:8600"}, "OIDC_ISSUER"),  # not in production
        ({"OIDC_ISSUER": "https://evil.example/v2.0", "APP_ENV": "dev"}, "OIDC_ISSUER"),
        ({"OIDC_REDIRECT_URI": "http://agent.example.com/api/auth/oidc/callback"}, "https"),
        ({"OIDC_REDIRECT_URI": "http://localhost:8000/auth/oidc/callback"}, "https"),
        ({"OIDC_REDIRECT_URI": "https://agent.example.com/elsewhere"}, "must end in"),
        ({"WEB_BASE_URL": "http://agent.example.com"}, "https"),
        ({"WEB_BASE_URL": "http://agent.example.com", "APP_ENV": "dev"}, "https"),
        ({"WEB_BASE_URL": "https://agent.example.com/portal"}, "without a path"),
        ({"WEB_BASE_URL": "https://user@agent.example.com"}, "user info"),
        ({"CORS_ORIGINS": "*"}, "CORS_ORIGINS"),
    ],
)
def test_an_incomplete_or_unsafe_sso_setup_is_refused(
    monkeypatch: pytest.MonkeyPatch, change: dict[str, str], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        _settings_from(monkeypatch, _SSO | change).require_sso()


def test_the_mock_provider_is_allowed_on_this_machine_in_development(monkeypatch: pytest.MonkeyPatch) -> None:
    local = _SSO | {
        "APP_ENV": "dev",
        "OIDC_ISSUER": "http://localhost:8600",
        "OIDC_REDIRECT_URI": "http://localhost:8000/auth/oidc/callback",
        "WEB_BASE_URL": "http://localhost:3000",
    }
    settings = _settings_from(monkeypatch, local)
    settings.require_sso()
    assert settings.issuer == "http://localhost:8600"
    assert settings.web_origin == "http://localhost:3000"


def test_teams_with_sso_takes_no_user_map_and_the_same_tenant(monkeypatch: pytest.MonkeyPatch) -> None:
    _settings_from(monkeypatch, _SSO | _TEAMS).require_sso()
    mapped = _TEAMS | {"TEAMS_USER_MAP": "aaaaaaaa-0000-0000-0000-000000000001=an.nguyen"}
    with pytest.raises(ValueError, match="TEAMS_USER_MAP must be empty"):
        _settings_from(monkeypatch, _SSO | mapped).require_sso()
    other = _TEAMS | {"TEAMS_TENANT_ID": "22222222-2222-4222-8222-222222222222"}
    with pytest.raises(ValueError, match="must equal OIDC_TENANT_ID"):
        _settings_from(monkeypatch, _SSO | other).require_sso()
    with pytest.raises(ValueError, match="needs TEAMS_USER_MAP"):
        _settings_from(monkeypatch, _TEAMS | {"APP_ENV": "dev"})
