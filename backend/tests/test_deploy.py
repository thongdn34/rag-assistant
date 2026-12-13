"""Deployment files: the production settings rendered from `.env.example`, and the backup/restore scripts run
against stand-ins for compose and age (no containers, no network)."""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
_REQUIRED = {
    "DOMAIN": "agent.example.com",
    "JWT_SECRET": "a" * 64,
    "POSTGRES_PASSWORD": "not-a-real-password",
    "ANTHROPIC_API_KEY": "not-a-real-key",
    "ADMIN_PASSWORD": "not-a-real-admin-password",
    "ERP_PASSWORD": "not-a-real-erp-password",
    "BROWSER_SERVICE_KEY": "b" * 64,
}


def _env(**extra: str) -> dict[str, str]:
    """A clean environment: shell variables would override the files under test."""
    return {"PATH": os.environ["PATH"], "HOME": os.environ.get("HOME", ""), **extra}


# --- .env.example + docker-compose.prod.yml ---


def test_env_example_leaves_demo_protections_to_the_compose_files() -> None:
    lines = (_REPO / ".env.example").read_text(encoding="utf-8").splitlines()
    defaulted = r"\s*(PUBLIC_DEMO|DAILY_TOKEN_BUDGET|TRANSCRIBER_PROVIDER|AUTH_MODE)\s*="
    active = [line for line in lines if re.match(defaulted, line)]
    assert active == [], "a value here overrides the production default (true / 500000 / whisper / demo)"


def _docker() -> str:
    docker = shutil.which("docker")
    if docker is None or subprocess.run([docker, "compose", "version"], capture_output=True).returncode:
        if os.environ.get("CI"):
            pytest.fail("docker compose is required in CI")
        pytest.skip("docker compose is not installed")
    return docker


def _render(tmp_path: Path, *files: str, extra_env: str = "") -> subprocess.CompletedProcess[str]:
    """`docker compose config` of these files, with .env filled in the way deploy/README.md says."""
    docker = _docker()
    env_text = (_REPO / ".env.example").read_text(encoding="utf-8")
    for name, value in _REQUIRED.items():
        env_text, found = re.subn(rf"(?m)^(?:# )?{name}=.*$", f"{name}={value}", env_text)
        assert found == 1, f"{name} is missing from .env.example"
    (tmp_path / ".env").write_text(f"{env_text}\n{extra_env}", encoding="utf-8")
    command = [docker, "compose"]
    for name in files:
        shutil.copy(_REPO / name, tmp_path / name)
        command += ["-f", name]
    return subprocess.run(
        command + ["config", "--format", "json"], cwd=tmp_path, env=_env(), capture_output=True, text=True
    )


def _services(rendered: subprocess.CompletedProcess[str]) -> dict:
    assert rendered.returncode == 0, rendered.stderr
    return json.loads(rendered.stdout)["services"]


def test_prod_config_from_env_example_is_a_public_demo_with_a_budget(tmp_path: Path) -> None:
    services = _services(_render(tmp_path, "docker-compose.yml", "docker-compose.prod.yml"))
    for name in ("api", "mcp"):
        environment = services[name]["environment"]
        assert environment["AUTH_MODE"] == "demo", name
        assert services[name]["build"]["args"]["INCLUDE_DEMO_LOGIN"] == "true", name
        assert environment["APP_ENV"] == "prod", name
        assert environment["PUBLIC_DEMO"] == "true", name
        assert environment["DAILY_TOKEN_BUDGET"] == "500000", name
        assert environment["TRANSCRIBER_PROVIDER"] == "whisper", name
        assert environment["ERP_PASSWORD"] == "", name
    # Only the services that need them get the ERP login and the browser key, and Teams stays off.
    assert services["api"]["environment"]["BROWSER_SERVICE_KEY"] == ""
    assert services["mcp"]["environment"]["BROWSER_SERVICE_KEY"] == _REQUIRED["BROWSER_SERVICE_KEY"]
    assert services["api"]["environment"]["TEAMS_ENABLED"] == "false"
    for name in ("erp", "browser"):
        assert services[name]["environment"]["ERP_PASSWORD"] == _REQUIRED["ERP_PASSWORD"], name
        assert not services[name].get("ports"), name
    assert int(services["api"]["mem_limit"]) == 4 * 1024**3
    # An init process reaps the Tesseract processes a killed parse leaves behind (uvicorn would be PID 1).
    assert services["api"].get("init") is True
    assert services["web"]["build"]["args"]["NEXT_PUBLIC_AUTH_MODE"] == "demo"


_SSO_ENV = """
OIDC_TENANT_ID=11111111-1111-4111-8111-111111111111
OIDC_CLIENT_ID=not-a-real-client
OIDC_CLIENT_SECRET=not-a-real-client-secret
"""
_SSO_FILES = ("docker-compose.yml", "docker-compose.prod.yml", "docker-compose.sso.yml")


def test_local_config_signs_in_with_the_demo_accounts(tmp_path: Path) -> None:
    services = _services(_render(tmp_path, "docker-compose.yml"))
    assert services["api"]["build"]["args"]["INCLUDE_DEMO_LOGIN"] == "true"
    assert services["web"]["build"]["args"]["NEXT_PUBLIC_AUTH_MODE"] == "demo"
    assert services["mcp"]["environment"]["OIDC_CLIENT_SECRET"] == ""


def test_sso_config_has_no_demo_sign_on_whatever_env_says(tmp_path: Path) -> None:
    stray = "AUTH_MODE=demo\nPUBLIC_DEMO=true\n"
    services = _services(_render(tmp_path, *_SSO_FILES, extra_env=_SSO_ENV + stray))
    for name in ("api", "mcp"):
        environment = services[name]["environment"]
        assert environment["AUTH_MODE"] == "oidc", name
        assert environment["PUBLIC_DEMO"] == "false", name
        assert environment["ADMIN_PASSWORD"] == "", name
        assert environment["APP_ENV"] == "prod", name
        assert environment["OIDC_REDIRECT_URI"] == "https://agent.example.com/api/auth/oidc/callback"
        assert environment["WEB_BASE_URL"] == environment["CORS_ORIGINS"] == "https://agent.example.com"
        assert services[name]["build"]["args"]["INCLUDE_DEMO_LOGIN"] == "false", name
        assert services[name]["image"] == "construction-agent-demo-backend:sso", name
    # The client secret goes to the one process that uses it, and so does the group map, read-only.
    assert services["api"]["environment"]["OIDC_CLIENT_SECRET"] == "not-a-real-client-secret"
    assert services["mcp"]["environment"]["OIDC_CLIENT_SECRET"] == ""
    mounts = {volume["target"]: volume for volume in services["api"]["volumes"]}
    assert mounts["/config/directory-map.yml"]["read_only"] is True
    assert {"/data", "/seed"} <= set(mounts)
    assert "/config/directory-map.yml" not in {volume["target"] for volume in services["mcp"]["volumes"]}
    for name in ("web", "erp", "browser", "embedder"):
        assert "not-a-real-client-secret" not in json.dumps(services[name].get("environment", {})), name
    web = services["web"]
    assert web["build"]["args"]["NEXT_PUBLIC_AUTH_MODE"] == "oidc"
    assert web["build"]["args"]["NEXT_PUBLIC_API_URL"] == "https://agent.example.com/api"
    assert web["image"] == "construction-agent-demo-web:sso"


@pytest.mark.parametrize("name", ["OIDC_TENANT_ID", "OIDC_CLIENT_ID"])
def test_sso_config_without_the_app_registration_is_refused(tmp_path: Path, name: str) -> None:
    env = "".join(line for line in _SSO_ENV.splitlines(keepends=True) if not line.startswith(name))
    rendered = _render(tmp_path, *_SSO_FILES, extra_env=env)
    assert rendered.returncode != 0
    assert name in rendered.stderr


# --- deploy/nightly.sh and deploy/restore.sh ---

_COMPOSE_STUB = """#!/usr/bin/env bash
echo "$*" >>"$STUB_LOG"
case "$*" in
  *get_settings*) echo "$STUB_PUBLIC_DEMO" ;;
  *scripts.reset_demo*) exit "${STUB_RESET_EXIT:-0}" ;;
  *scripts.trace_eval*) exit "${STUB_TRACE_EXIT:-0}" ;;
  *pg_restore*) cat >/dev/null; exit "${STUB_RESTORE_EXIT:-0}" ;;
esac
"""


def _executable(path: Path, text: str) -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)
    return path


class Deploy:
    """A copy of one deploy script next to stand-ins; `calls` lists what it asked compose to do."""

    def __init__(self, root: Path, script: str) -> None:
        (root / "deploy").mkdir()
        self.root = root
        self.script = root / "deploy" / script
        shutil.copy(_REPO / "deploy" / script, self.script)
        self.compose = _executable(root / "compose-stub", _COMPOSE_STUB)
        self.log = root / "compose.log"

    def run(self, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
        self.log.write_text("")
        env = _env(COMPOSE=str(self.compose), STUB_LOG=str(self.log), **env)
        return subprocess.run([str(self.script), *args], env=env, capture_output=True, text=True)

    def calls(self, needle: str) -> int:
        return sum(needle in line for line in self.log.read_text().splitlines())


def _nightly(tmp_path: Path, *, backup_exit: int) -> Deploy:
    deploy = Deploy(tmp_path, "nightly.sh")
    _executable(
        tmp_path / "deploy" / "backup.sh", f'#!/bin/sh\necho backup >>"$STUB_LOG"\nexit {backup_exit}\n'
    )
    return deploy


def test_nightly_resets_with_the_api_stopped(tmp_path: Path) -> None:
    deploy = _nightly(tmp_path, backup_exit=0)
    assert deploy.run().returncode == 0
    lines = deploy.log.read_text().splitlines()
    # The report reads the runs the reset deletes, so it comes before both the backup and the reset.
    assert lines[:2] == [
        "run --rm --no-deps -T api python -m scripts.trace_eval report --since 26h",
        "backup",
    ]
    assert lines[2] == "stop api mcp erp"  # the ERP stand-in forgets its entries when it stops
    assert lines[3] == "run --rm --no-deps -T api python -m scripts.reset_demo --yes"
    assert lines[4:] == ["start erp api mcp"]


@pytest.mark.parametrize(
    ("trace_exit", "message"),
    [("1", "A check on the stored runs failed"), ("2", "The trace report could not be made")],
)
def test_nightly_alerts_on_the_trace_report_and_still_backs_up_and_resets(
    tmp_path: Path, trace_exit: str, message: str
) -> None:
    deploy = _nightly(tmp_path, backup_exit=0)
    result = deploy.run(STUB_TRACE_EXIT=trace_exit)
    assert result.returncode == 1
    assert deploy.calls("backup") >= 1
    assert deploy.calls("scripts.reset_demo") == deploy.calls("start erp api mcp") == 1
    assert deploy.calls(f"scripts.send_alert MHC demo nightly job: {message}") == 1


def test_nightly_reports_a_failed_check_and_a_failed_backup_together(tmp_path: Path) -> None:
    deploy = _nightly(tmp_path, backup_exit=1)
    result = deploy.run(STUB_TRACE_EXIT="1", STUB_PUBLIC_DEMO="False")
    assert result.returncode == 1
    assert "A check on the stored runs failed" in result.stderr
    assert "the backup failed." in result.stderr


def test_nightly_reads_nightly_reset_from_backup_env(tmp_path: Path) -> None:
    deploy = _nightly(tmp_path, backup_exit=0)
    (tmp_path / "deploy" / "backup.env").write_text("NIGHTLY_RESET=false\n")
    assert deploy.run(STUB_PUBLIC_DEMO="False").returncode == 0
    assert deploy.calls("scripts.reset_demo") == deploy.calls("scripts.send_alert") == 0
    assert deploy.calls("stop api mcp") == 0


def test_nightly_alerts_when_a_public_demo_has_the_reset_turned_off(tmp_path: Path) -> None:
    deploy = _nightly(tmp_path, backup_exit=0)
    result = deploy.run(STUB_PUBLIC_DEMO="True", NIGHTLY_RESET="false")
    assert result.returncode == 1
    assert deploy.calls("scripts.reset_demo") == deploy.calls("stop api mcp") == 0
    alert = "scripts.send_alert MHC demo nightly job: This is a public demo but NIGHTLY_RESET"
    assert deploy.calls(alert) == 1


@pytest.mark.parametrize(("public_demo", "resets"), [("True", 1), ("False", 0), ("", 0)])
def test_nightly_after_a_failed_backup_resets_only_a_public_demo(
    tmp_path: Path, public_demo: str, resets: int
) -> None:
    deploy = _nightly(tmp_path, backup_exit=1)
    result = deploy.run(STUB_PUBLIC_DEMO=public_demo)
    assert result.returncode == 1
    assert deploy.calls("scripts.reset_demo") == resets
    assert deploy.calls("start erp api mcp") == resets
    assert deploy.calls("scripts.send_alert MHC demo nightly job: the backup failed.") == 1


def test_nightly_restarts_the_api_and_alerts_when_the_reset_fails(tmp_path: Path) -> None:
    deploy = _nightly(tmp_path, backup_exit=0)
    result = deploy.run(STUB_RESET_EXIT="1")
    assert result.returncode == 1
    assert deploy.calls("start erp api mcp") == 1
    assert deploy.calls("The demo reset failed.") == 1


def test_backup_stops_before_dumping_when_age_cannot_use_the_key(tmp_path: Path) -> None:
    deploy = Deploy(tmp_path, "backup.sh")
    _executable(tmp_path / "age-bad", "#!/bin/sh\necho 'age: error: unknown recipient' >&2\nexit 1\n")
    result = deploy.run(
        AGE=str(tmp_path / "age-bad"), BACKUP_AGE_RECIPIENT="age1pq1stand-in", BACKUP_REMOTE="offsite:x"
    )
    assert result.returncode == 1
    assert "age-keygen -pq=false" in result.stderr
    assert deploy.log.read_text() == ""


def _restore(tmp_path: Path) -> Deploy:
    deploy = Deploy(tmp_path, "restore.sh")
    for name in ("db.dump.age", "mhc.key"):
        (tmp_path / name).write_text("stand-in")
    _executable(tmp_path / "age-ok", "#!/bin/sh\nexec cat\n")
    _executable(tmp_path / "age-bad-key", "#!/bin/sh\necho 'no identity matched' >&2\nexit 1\n")
    return deploy


def test_restore_uses_the_deployments_compose_files_from_backup_env(tmp_path: Path) -> None:
    deploy = _restore(tmp_path)
    theirs = _executable(
        tmp_path / "compose-theirs", '#!/bin/sh\necho "theirs $*" >>"$STUB_LOG"\ncat >/dev/null\n'
    )
    (tmp_path / "deploy" / "backup.env").write_text(f'COMPOSE="{theirs}"\n')
    result = deploy.run("--yes", "db.dump.age", "mhc.key", AGE=str(tmp_path / "age-ok"))
    assert result.returncode == 0, result.stderr
    assert deploy.calls("theirs stop api mcp") == deploy.calls("theirs start api mcp") == 1
    # A check restores into a scratch database and takes no settings from the deployment.
    result = deploy.run("--check", "db.dump.age", "mhc.key", AGE=str(tmp_path / "age-ok"))
    assert result.returncode == 0, result.stderr
    assert deploy.calls("pg_restore") == 1
    assert deploy.calls("theirs") == 0


def test_restore_with_a_wrong_key_touches_nothing(tmp_path: Path) -> None:
    deploy = _restore(tmp_path)
    result = deploy.run("--yes", "db.dump.age", "mhc.key", AGE=str(tmp_path / "age-bad-key"))
    assert result.returncode != 0
    assert deploy.log.read_text() == ""


def test_restore_with_a_missing_files_archive_touches_nothing(tmp_path: Path) -> None:
    deploy = _restore(tmp_path)
    result = deploy.run("--yes", "db.dump.age", "mhc.key", "typo.tgz.age", AGE=str(tmp_path / "age-ok"))
    assert result.returncode == 2
    assert deploy.log.read_text() == ""


def test_failed_restore_leaves_the_live_database_and_the_api_alone(tmp_path: Path) -> None:
    deploy = _restore(tmp_path)
    result = deploy.run(
        "--yes", "db.dump.age", "mhc.key", AGE=str(tmp_path / "age-ok"), STUB_RESTORE_EXIT="1"
    )
    assert result.returncode != 0
    assert deploy.calls("stop api mcp") == 0
    assert deploy.calls("RENAME") == 0
    assert deploy.calls("DROP DATABASE IF EXISTS mhc_restore WITH (FORCE)") == 2  # before and after


def test_restore_swaps_the_new_database_in_and_restarts(tmp_path: Path) -> None:
    deploy = _restore(tmp_path)
    result = deploy.run("--yes", "db.dump.age", "mhc.key", AGE=str(tmp_path / "age-ok"))
    assert result.returncode == 0, result.stderr
    assert deploy.calls("stop api mcp") == 1
    assert deploy.calls("ALTER DATABASE mhc_restore RENAME TO mhc") == 1
    assert deploy.calls("start api mcp") == 1
