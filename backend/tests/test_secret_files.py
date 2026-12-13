"""Secrets from files (`<NAME>_FILE`) and the previous signing key of a rotation (SPEC §4, §13)."""

import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from psycopg.conninfo import conninfo_to_dict
from pydantic import SecretStr

from app.core.security import (
    LoginFlow,
    TokenError,
    create_flow_token,
    create_service_token,
    create_user_token,
    decode_flow_token,
    decode_service_token,
    decode_user_token,
)
from app.core.settings import SECRET_FIELDS, Settings
from tests.factories import ENGINEER

_STRONG = "f1" * 32
_OLD = "0a" * 32
_NEW = "b7" * 32
_BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    for field in SECRET_FIELDS:
        monkeypatch.delenv(field.upper(), raising=False)
        monkeypatch.delenv(f"{field.upper()}_FILE", raising=False)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DATABASE_URL_SYNC", raising=False)
    monkeypatch.delenv("PUBLIC_DEMO", raising=False)
    monkeypatch.delenv("AUTH_MODE", raising=False)
    monkeypatch.setenv("APP_ENV", "dev")


def _load() -> Settings:
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


def _file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str, content: str) -> Path:
    path = tmp_path / name.lower()
    path.write_text(content, encoding="utf-8")
    monkeypatch.setenv(f"{name}_FILE", str(path))
    return path


def test_values_come_from_files(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _file(monkeypatch, tmp_path, "JWT_SECRET", f"{_STRONG}\n")
    _file(monkeypatch, tmp_path, "ANTHROPIC_API_KEY", "not-a-real-key")
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("PUBLIC_DEMO", "true")
    monkeypatch.setenv("AUTH_MODE", "demo")
    # An empty variable beside the file is not "set both ways" (compose blanks them).
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    settings = _load()
    assert settings.jwt_secret.get_secret_value() == _STRONG
    assert settings.anthropic_api_key is not None
    assert settings.anthropic_api_key.get_secret_value() == "not-a-real-key"


@pytest.mark.parametrize("field", SECRET_FIELDS)
def test_a_value_given_both_ways_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, field: str
) -> None:
    name = field.upper()
    _file(monkeypatch, tmp_path, name, "file-value-that-must-not-print")
    monkeypatch.setenv(name, "env-value-that-must-not-print")
    with pytest.raises(ValueError, match=f"{name} and {name}_FILE are both set") as refused:
        _load()
    assert "must-not-print" not in str(refused.value)


def test_a_file_that_cannot_be_read_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("JWT_SECRET_FILE", str(tmp_path / "gone"))
    with pytest.raises(ValueError, match="JWT_SECRET_FILE cannot be read"):
        _load()


def test_an_empty_file_counts_as_unset(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name in ("ADMIN_PASSWORD", "ALERT_WEBHOOK_URL", "JWT_SECRET_PREVIOUS", "DATABASE_PASSWORD"):
        _file(monkeypatch, tmp_path, name, "\n")
    _file(monkeypatch, tmp_path, "JWT_SECRET_PREVIOUS_EXPIRES_AT", "")
    settings = _load()
    assert settings.admin_password is None
    assert settings.alert_webhook_url is None
    assert settings.jwt_secret_previous is None
    assert settings.database_password is None


def test_an_empty_jwt_secret_file_is_refused_in_production(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _file(monkeypatch, tmp_path, "JWT_SECRET", "")
    monkeypatch.setenv("APP_ENV", "prod")
    monkeypatch.setenv("PUBLIC_DEMO", "true")
    monkeypatch.setenv("AUTH_MODE", "demo")
    with pytest.raises(ValueError, match="JWT_SECRET is a placeholder or shorter"):
        _load()


def test_a_startup_error_shows_no_secret(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _file(monkeypatch, tmp_path, "JWT_SECRET", "weak-marker-jwt")
    _file(monkeypatch, tmp_path, "ANTHROPIC_API_KEY", "marker-model-key")
    _file(monkeypatch, tmp_path, "DATABASE_PASSWORD", "marker-db-password")
    monkeypatch.setenv("APP_ENV", "prod")
    with pytest.raises(ValueError) as refused:
        _load()
    assert "marker" not in str(refused.value)


def test_the_database_password_goes_into_both_urls(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    password = "p@ss:w/rd '#%?&x"
    _file(monkeypatch, tmp_path, "DATABASE_PASSWORD", password)
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://mhc@db:5432/mhc")
    settings = _load()
    assert settings.db_url.password == password
    assert password not in str(settings.db_url)
    assert conninfo_to_dict(settings.checkpointer_url) == {
        "user": "mhc",
        "password": password,
        "host": "db",
        "port": "5432",
        "dbname": "mhc",
    }
    # With its own checkpointer URL, as compose sets it.
    monkeypatch.setenv("DATABASE_URL_SYNC", "postgresql://mhc@db2:5432/mhc")
    assert conninfo_to_dict(_load().checkpointer_url)["password"] == password


def test_without_a_database_password_the_urls_are_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://u:p@db:5432/x")
    settings = _load()
    assert settings.db_url.render_as_string(hide_password=False) == "postgresql+asyncpg://u:p@db:5432/x"
    assert settings.checkpointer_url == "postgresql://u:p@db:5432/x"


# --- rotation -------------------------------------------------------------------------------------


def _rotating(*, expires_in: timedelta = timedelta(hours=1), **overrides: object) -> Settings:
    values: dict[str, object] = {
        "jwt_secret": SecretStr(_NEW),
        "jwt_secret_previous": SecretStr(_OLD),
        "jwt_secret_previous_expires_at": datetime.now(UTC) + expires_in,
        **overrides,
    }
    return Settings(_env_file=None, **values)  # pyright: ignore[reportCallIssue, reportArgumentType]


def _before() -> Settings:
    return Settings(_env_file=None, jwt_secret=SecretStr(_OLD))  # pyright: ignore[reportCallIssue]


def _after_only() -> Settings:
    return Settings(_env_file=None, jwt_secret=SecretStr(_NEW))  # pyright: ignore[reportCallIssue]


def test_old_tokens_verify_while_the_previous_key_is_accepted() -> None:
    old, rotating = _before(), _rotating()
    run_id = uuid.uuid4()
    assert decode_user_token(create_user_token(ENGINEER, old), rotating) == ENGINEER
    assert decode_service_token(create_service_token(ENGINEER, run_id, old), rotating).run_id == run_id
    flow = LoginFlow("state", "nonce", "verifier")
    assert decode_flow_token(create_flow_token(flow, old), rotating) == flow


def test_new_tokens_are_signed_with_the_new_key_only() -> None:
    token = create_user_token(ENGINEER, _rotating())
    assert decode_user_token(token, _after_only()) == ENGINEER
    with pytest.raises(TokenError):
        decode_user_token(token, _before())


def test_old_tokens_are_refused_without_the_previous_key_or_after_its_end() -> None:
    token = create_user_token(ENGINEER, _before())
    with pytest.raises(TokenError):
        decode_user_token(token, _after_only())
    rotating = _rotating()
    assert decode_user_token(token, rotating) == ENGINEER
    # The clock is read at every verification: a running process stops accepting it without a restart.
    rotating.jwt_secret_previous_expires_at = datetime.now(UTC) - timedelta(seconds=1)
    with pytest.raises(TokenError):
        decode_user_token(token, rotating)


def test_a_third_key_and_other_token_kinds_stay_refused() -> None:
    rotating = _rotating()
    third = Settings(_env_file=None, jwt_secret=SecretStr("c4" * 32))  # pyright: ignore[reportCallIssue]
    with pytest.raises(TokenError):
        decode_user_token(create_user_token(ENGINEER, third), rotating)
    with pytest.raises(TokenError):
        decode_service_token(create_user_token(ENGINEER, _before()), rotating)
    with pytest.raises(TokenError):
        decode_user_token(create_service_token(ENGINEER, uuid.uuid4(), _before()), rotating)


def test_an_expired_token_is_refused_with_either_key() -> None:
    expired = Settings(_env_file=None, jwt_secret=SecretStr(_OLD), jwt_ttl_minutes=-1)  # pyright: ignore[reportCallIssue]
    with pytest.raises(TokenError, match="ExpiredSignatureError"):
        decode_user_token(create_user_token(ENGINEER, expired), _rotating())


def test_the_previous_key_needs_a_near_end_time() -> None:
    with pytest.raises(ValueError, match="needs JWT_SECRET_PREVIOUS_EXPIRES_AT"):
        _rotating(jwt_secret_previous_expires_at=None)
    # One token lifetime (480 minutes) plus an hour is the most.
    _rotating(expires_in=timedelta(minutes=535))
    with pytest.raises(ValueError, match="more than JWT_TTL_MINUTES plus one hour"):
        _rotating(expires_in=timedelta(minutes=545))
    with pytest.raises(ValueError, match="more than JWT_TTL_MINUTES"):
        _rotating(expires_in=timedelta(minutes=200), jwt_ttl_minutes=60)


def test_the_previous_key_must_differ_and_be_strong() -> None:
    with pytest.raises(ValueError, match="same as JWT_SECRET"):
        _rotating(jwt_secret_previous=SecretStr(_NEW))
    with pytest.raises(ValueError, match="JWT_SECRET_PREVIOUS is a placeholder or shorter"):
        _rotating(jwt_secret_previous=SecretStr("short"), app_env="prod", public_demo=True, auth_mode="demo")


def test_an_ended_previous_key_is_ignored_not_refused() -> None:
    """A restart long after a rotation must not fail, whatever the old files hold."""
    for previous in (_OLD, _NEW, "short"):
        settings = _rotating(
            expires_in=timedelta(days=-30),
            jwt_secret_previous=SecretStr(previous),
            app_env="prod",
            public_demo=True,
            auth_mode="demo",
        )
        assert settings.accepted_previous_jwt_secret is None


def test_the_end_time_reads_as_epoch_seconds_from_a_file(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    end = int(datetime.now(UTC).timestamp()) + 3600
    _file(monkeypatch, tmp_path, "JWT_SECRET", _NEW)
    _file(monkeypatch, tmp_path, "JWT_SECRET_PREVIOUS", _OLD)
    _file(monkeypatch, tmp_path, "JWT_SECRET_PREVIOUS_EXPIRES_AT", f"{end}\n")
    settings = _load()
    assert settings.jwt_secret_previous_expires_at == datetime.fromtimestamp(end, UTC)
    assert settings.accepted_previous_jwt_secret == _OLD


def test_an_ended_previous_key_is_reported_on_stderr_not_stdout() -> None:
    """`nightly.sh` and `secrets.sh` read a setting from a one-off process's stdout."""
    environment = {
        "PATH": os.environ["PATH"],
        "APP_ENV": "dev",
        "JWT_SECRET": _NEW,
        "JWT_SECRET_PREVIOUS": _OLD,
        "JWT_SECRET_PREVIOUS_EXPIRES_AT": "1000000000",
    }
    code = "from app.core.settings import get_settings as s; print(s().jwt_ttl_minutes)"
    ran = subprocess.run(
        [sys.executable, "-c", code], cwd=_BACKEND, env=environment, capture_output=True, text=True
    )
    assert ran.returncode == 0, ran.stderr
    assert ran.stdout == "480\n"
    assert "previous_jwt_key_expired" in ran.stderr
