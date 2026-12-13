"""`deploy/secrets.sh`: rotating and setting secrets, and the SOPS store they can be rendered from.

Compose is a stand-in that records what it is asked to do. The store tests run the real `sops` (no network):
they are skipped where it is not installed, except in CI.
"""

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]

_COMPOSE_STUB = """#!/usr/bin/env bash
echo "$*" >>"$STUB_LOG"
case "$*" in
  config) echo "${STUB_CONFIG-JWT_SECRET_FILE: /run/secrets/jwt_secret}" ;;
  *psql*)
    sql=$(cat)
    printf '%s\\n' "$sql" | sed 's/^/  sql: /' >>"$STUB_LOG"
    case $sql in
      *"ALTER ROLE"*) exit "${STUB_ALTER_EXIT:-0}" ;;
      *) exit "${STUB_DATABASE_EXIT:-0}" ;;
    esac
    ;;
  *jwt_ttl_minutes*) echo 480 ;;
  *--force-recreate*) exit "${STUB_UP_EXIT:-0}" ;;
esac
"""
_RECREATE = "up -d --no-deps --force-recreate --wait "


@dataclass
class Secrets:
    """A copy of the script beside a compose stand-in, as in a checkout."""

    root: Path
    env: dict[str, str]

    @property
    def log(self) -> Path:
        return self.root / "compose.log"

    @property
    def directory(self) -> Path:
        return self.root / "secrets"

    @property
    def store(self) -> Path:
        return self.root / "secrets.sops.json"

    def run(self, *args: str, value: str = "", **env: str) -> subprocess.CompletedProcess[str]:
        self.log.write_text("")
        return subprocess.run(
            [str(self.root / "deploy" / "secrets.sh"), *args],
            env={**self.env, **env},
            input=value,
            capture_output=True,
            text=True,
        )

    def read(self, name: str) -> str:
        return (self.directory / name).read_text()

    def files(self) -> dict[str, str]:
        return {path.name: path.read_text() for path in self.directory.iterdir()}

    def lines(self) -> list[str]:
        return self.log.read_text().splitlines()

    def recreated(self) -> list[str]:
        return [line.removeprefix(_RECREATE) for line in self.lines() if line.startswith(_RECREATE)]


def _secrets(tmp_path: Path) -> Secrets:
    (tmp_path / "deploy").mkdir()
    shutil.copy(_REPO / "deploy" / "secrets.sh", tmp_path / "deploy" / "secrets.sh")
    compose = tmp_path / "compose-stub"
    compose.write_text(_COMPOSE_STUB)
    compose.chmod(0o755)
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "COMPOSE": str(compose),
        "STUB_LOG": str(tmp_path / "compose.log"),
    }
    return Secrets(tmp_path, env)


def _initialised(tmp_path: Path) -> Secrets:
    secrets = _secrets(tmp_path)
    assert secrets.run("init").returncode == 0
    return secrets


def _printed(result: subprocess.CompletedProcess[str], *values: str) -> list[str]:
    output = result.stdout + result.stderr
    return [value for value in values if value and value in output]


# --- rotation of the secrets the deployment controls -----------------------------------------------


@pytest.mark.parametrize(
    ("name", "services", "length"),
    [
        ("erp_password", ["erp", "browser"], 32),
        ("browser_service_key", ["browser", "mcp"], 64),
        ("admin_password", ["api"], 48),
    ],
)
def test_rotate_replaces_the_value_and_recreates_its_readers(
    tmp_path: Path, name: str, services: list[str], length: int
) -> None:
    secrets = _initialised(tmp_path)
    before = secrets.files()
    result = secrets.run("rotate", name)
    assert result.returncode == 0, result.stderr
    after = secrets.files()
    assert after[name] != before[name] and len(after[name]) == length
    assert {key: value for key, value in after.items() if key != name} == {
        key: value for key, value in before.items() if key != name
    }
    assert secrets.recreated() == services
    assert (secrets.directory / name).stat().st_mode & 0o777 == 0o444
    assert _printed(result, before[name], after[name]) == []
    assert not [line for line in secrets.lines() if before[name] in line or after[name] in line]


def test_rotating_the_database_password_changes_it_in_postgres_before_the_services_restart(
    tmp_path: Path,
) -> None:
    secrets = _initialised(tmp_path)
    old = secrets.read("postgres_password")
    result = secrets.run("rotate", "postgres_password")
    assert result.returncode == 0, result.stderr
    new = secrets.read("postgres_password")
    assert new != old and len(new) == 48
    lines = secrets.lines()
    altered = next(number for number, line in enumerate(lines) if "ALTER ROLE" in line)
    assert lines[altered] == f"  sql: ALTER ROLE CURRENT_USER PASSWORD '{new}';"
    # The server is told not to log the statement before it gets it.
    assert lines[altered - 2 : altered] == [
        "  sql: SET log_statement = 'none';",
        "  sql: SET log_min_error_statement = 'panic';",
    ]
    assert altered < lines.index(f"{_RECREATE}mcp") < lines.index(f"{_RECREATE}api")
    assert secrets.recreated() == ["mcp", "api"]
    # The password reaches psql on stdin only: no command line holds it.
    assert not [line for line in lines if new in line and not line.startswith("  sql: ")]
    assert _printed(result, old, new) == []


def test_rotating_the_database_password_changes_the_applications_role(tmp_path: Path) -> None:
    """After deploy/db-role.sh the superuser has no password; the rotation must not give it one."""
    secrets = _secrets(tmp_path)
    assert secrets.run("init").returncode == 0
    (tmp_path / ".env").write_text("APP_DB_USER=mhc_app\n")
    result = secrets.run("rotate", "postgres_password")
    assert result.returncode == 0, result.stderr
    new = secrets.read("postgres_password")
    assert f"  sql: ALTER ROLE mhc_app PASSWORD '{new}';" in secrets.lines()


def test_a_database_that_refuses_the_password_keeps_the_old_one(tmp_path: Path) -> None:
    secrets = _initialised(tmp_path)
    before = secrets.files()
    result = secrets.run("rotate", "postgres_password", STUB_ALTER_EXIT="3")
    assert result.returncode == 1
    assert "the old one again" in result.stderr
    assert secrets.files() == before
    assert secrets.recreated() == []


def test_nothing_changes_while_the_database_does_not_answer(tmp_path: Path) -> None:
    secrets = _initialised(tmp_path)
    before = secrets.files()
    result = secrets.run("rotate", "postgres_password", STUB_DATABASE_EXIT="2")
    assert result.returncode == 1
    assert secrets.files() == before
    assert not [line for line in secrets.lines() if "ALTER ROLE" in line]


def test_a_service_that_does_not_come_back_is_reported_with_the_command_to_repeat(tmp_path: Path) -> None:
    secrets = _initialised(tmp_path)
    result = secrets.run("rotate", "erp_password", STUB_UP_EXIT="1")
    assert result.returncode == 1
    assert "did not come back healthy" in result.stderr
    assert "up -d --no-deps --force-recreate erp browser" in result.stderr


@pytest.mark.parametrize(
    ("name", "hint"),
    [
        ("anthropic_api_key", "set anthropic_api_key"),
        ("teams_app_password", "set teams_app_password"),
        ("langfuse_secret_key", "set langfuse_secret_key"),
        ("oidc_client_secret", "set oidc_client_secret"),
        ("jwt_secret", "rotate-jwt"),
        ("no_such_secret", "unknown secret"),
    ],
)
def test_rotate_refuses_what_it_cannot_make(tmp_path: Path, name: str, hint: str) -> None:
    secrets = _initialised(tmp_path)
    before = secrets.files()
    result = secrets.run("rotate", name)
    assert result.returncode == 1
    assert hint in result.stderr
    assert secrets.files() == before and secrets.lines() == []


@pytest.mark.parametrize("command", [("rotate", "erp_password"), ("set", "anthropic_api_key")])
def test_nothing_changes_when_compose_does_not_mount_the_files(
    tmp_path: Path, command: tuple[str, str]
) -> None:
    secrets = _initialised(tmp_path)
    before = secrets.files()
    result = secrets.run(*command, value="not-a-real-key", STUB_CONFIG="services: {}")
    assert result.returncode == 1
    assert "does not mount the secret files" in result.stderr
    assert secrets.files() == before


@pytest.mark.parametrize(
    ("name", "services"),
    [
        ("anthropic_api_key", ["mcp", "api"]),
        ("alert_webhook_url", ["mcp", "api"]),
        ("langfuse_secret_key", ["api"]),
        ("teams_app_password", ["api"]),
        ("oidc_client_secret", ["api"]),
    ],
)
def test_set_takes_an_externally_issued_value_from_stdin(
    tmp_path: Path, name: str, services: list[str]
) -> None:
    secrets = _initialised(tmp_path)
    value = 'made-up "value" \\ with = and # in it'
    result = secrets.run("set", name, value=value + "\n")
    assert result.returncode == 0, result.stderr
    assert secrets.read(name) == value
    assert secrets.recreated() == services
    assert _printed(result, value) == []
    assert not [line for line in secrets.lines() if value in line]


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("anthropic_api_key", "two\nlines"),
        ("erp_password", ""),
        ("browser_service_key", "too-short"),
        ("admin_password", "short"),
        ("jwt_secret", "x" * 64),
    ],
)
def test_set_refuses_a_value_that_would_stop_a_service(tmp_path: Path, name: str, value: str) -> None:
    secrets = _initialised(tmp_path)
    before = secrets.files()
    result = secrets.run("set", name, value=value)
    assert result.returncode == 1
    assert secrets.files() == before and secrets.recreated() == []


def test_set_can_leave_the_services_alone_and_records_a_database_password_only(tmp_path: Path) -> None:
    secrets = _initialised(tmp_path)
    assert secrets.run("set", "anthropic_api_key", "--no-restart", value="made-up").returncode == 0
    assert secrets.lines() == []
    result = secrets.run("set", "postgres_password", value="the-one-the-volume-was-made-with")
    assert result.returncode == 0, result.stderr
    assert "does not change it" in result.stdout
    assert secrets.recreated() == []


def test_the_directory_is_the_one_env_gives_compose(tmp_path: Path) -> None:
    secrets = _secrets(tmp_path)
    elsewhere = tmp_path / "run" / "mhc"
    (tmp_path / ".env").write_text(f'SECRETS_DIR="{elsewhere}"\n')
    assert secrets.run("init").returncode == 0
    assert (elsewhere / "jwt_secret").is_file()
    assert not secrets.directory.exists()


# --- the SOPS store --------------------------------------------------------------------------------


@dataclass
class Store:
    secrets: Secrets
    server_key: Path
    recovery_key: Path

    def decrypted(self, key: Path | None = None) -> dict[str, str]:
        sops = shutil.which("sops")
        assert sops
        result = subprocess.run(
            [sops, "decrypt", str(self.secrets.store)],
            env={**self.secrets.env, "SOPS_AGE_KEY_FILE": str(key or self.server_key)},
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(result.stdout)


def _age_key(path: Path) -> str:
    """A new identity file; returns its public key."""
    keygen = shutil.which("age-keygen")
    assert keygen
    subprocess.run([keygen, "-o", str(path)], check=True, capture_output=True)
    return subprocess.run(
        [keygen, "-y", str(path)], check=True, capture_output=True, text=True
    ).stdout.strip()


def _store(tmp_path: Path, *, create: bool = True) -> Store:
    if not (shutil.which("sops") and shutil.which("age-keygen")):
        if os.environ.get("CI"):
            pytest.fail("sops and age-keygen are required in CI")
        pytest.skip("sops and age are not installed")
    secrets = _secrets(tmp_path)
    server, recovery = tmp_path / "server.key", tmp_path / "recovery.key"
    recipients = f"{_age_key(server)},{_age_key(recovery)}"
    secrets.env |= {"SOPS_AGE_KEY_FILE": str(server), "SOPS_AGE_RECIPIENTS": recipients}
    if create:
        result = secrets.run("vault-init")
        assert result.returncode == 0, result.stderr
    return Store(secrets, server, recovery)


def test_vault_init_moves_the_plain_files_into_an_encrypted_store(tmp_path: Path) -> None:
    store = _store(tmp_path, create=False)
    secrets = store.secrets
    assert secrets.run("init").returncode == 0
    assert secrets.run("set", "postgres_password", value="the-volume's-password").returncode == 0
    held = secrets.files()
    result = secrets.run("vault-init")
    assert result.returncode == 0, result.stderr
    assert store.decrypted() == held == secrets.files()
    assert store.decrypted(store.recovery_key) == held
    text = secrets.store.read_text()
    assert not [value for value in held.values() if value and value in text]
    assert secrets.store.stat().st_mode & 0o077 == 0
    assert _printed(result, *held.values()) == []
    # The store is now the only source: neither command may write other values over it.
    assert secrets.run("vault-init").returncode == 1
    assert secrets.run("init").returncode == 1
    assert store.decrypted() == held


def test_vault_init_generates_what_is_missing(tmp_path: Path) -> None:
    store = _store(tmp_path)
    values = store.decrypted()
    assert len(values["jwt_secret"]) == 64 and len(values["postgres_password"]) == 48
    assert values["anthropic_api_key"] == ""


def test_render_brings_every_file_back(tmp_path: Path) -> None:
    store = _store(tmp_path)
    secrets = store.secrets
    held = secrets.files()
    shutil.rmtree(secrets.directory)
    # Compose leaves a directory where a mounted file was missing.
    (secrets.directory / "jwt_secret").mkdir(parents=True)
    result = secrets.run("render")
    assert result.returncode == 0, result.stderr
    assert secrets.files() == held
    assert secrets.directory.stat().st_mode & 0o777 == 0o700


def test_render_without_the_key_changes_no_file(tmp_path: Path) -> None:
    store = _store(tmp_path)
    secrets = store.secrets
    (secrets.directory / "erp_password").unlink()
    before = secrets.files()
    other = tmp_path / "other.key"
    _age_key(other)
    result = secrets.run("render", SOPS_AGE_KEY_FILE=str(other))
    assert result.returncode == 1
    assert "no file changed" in result.stderr
    assert secrets.files() == before


def test_a_store_that_the_key_at_hand_cannot_open_is_not_created(tmp_path: Path) -> None:
    store = _store(tmp_path, create=False)
    other = tmp_path / "other.key"
    _age_key(other)
    result = store.secrets.run("vault-init", SOPS_AGE_KEY_FILE=str(other))
    assert result.returncode == 1
    assert list(tmp_path.glob("secrets.sops.json*")) == []


def test_rotation_and_set_write_through_the_store(tmp_path: Path) -> None:
    store = _store(tmp_path)
    secrets = store.secrets
    before = store.decrypted()
    assert secrets.run("rotate", "browser_service_key").returncode == 0
    value = 'made-up "value" \\n not a newline'
    assert secrets.run("set", "anthropic_api_key", value=value).returncode == 0
    after = store.decrypted()
    assert after["browser_service_key"] != before["browser_service_key"]
    assert after["anthropic_api_key"] == value
    assert after == secrets.files()
    # A later render therefore does not undo them, and both recipients can still open the store.
    assert secrets.run("render").returncode == 0
    assert secrets.files() == after == store.decrypted(store.recovery_key)
    result = secrets.run("list")
    assert "browser_service_key set" in result.stdout and "oidc_client_secret empty" in result.stdout
    assert _printed(result, *after.values()) == []


def test_jwt_rotation_writes_through_the_store(tmp_path: Path) -> None:
    store = _store(tmp_path)
    secrets = store.secrets
    old = store.decrypted()["jwt_secret"]
    assert secrets.run("rotate-jwt").returncode == 0
    values = store.decrypted()
    assert values["jwt_secret_previous"] == old != values["jwt_secret"]
    assert values["jwt_secret_previous_expires_at"].isdigit()
    assert values == secrets.files()
    assert secrets.run("rotate-jwt").returncode == 1
    assert secrets.run("rotate-jwt", "--emergency").returncode == 0
    values = store.decrypted()
    assert values["jwt_secret_previous"] == values["jwt_secret_previous_expires_at"] == ""


def test_a_failed_database_rotation_leaves_the_old_password_in_the_store(tmp_path: Path) -> None:
    store = _store(tmp_path)
    before = store.decrypted()
    result = store.secrets.run("rotate", "postgres_password", STUB_ALTER_EXIT="3")
    assert result.returncode == 1
    assert store.decrypted() == before == store.secrets.files()
