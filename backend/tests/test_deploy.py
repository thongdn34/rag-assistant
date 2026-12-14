"""Deployment files: the production settings rendered from `.env.example`, and the backup/restore scripts run
against stand-ins for compose and age (no containers, no network)."""

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from app.core.settings import Settings
from app.llm.chat import create_chat_model
from app.llm.structured import LLMError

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


def _render(
    tmp_path: Path,
    *files: str,
    extra_env: str = "",
    values: dict[str, str] | None = None,
    remove: tuple[str, ...] = (),
    profiles: str = "",
) -> subprocess.CompletedProcess[str]:
    """`docker compose config` of these files, with .env filled in the way deploy/README.md says."""
    docker = _docker()
    env_text = (_REPO / ".env.example").read_text(encoding="utf-8")
    for name, value in (_REQUIRED if values is None else values).items():
        env_text, found = re.subn(rf"(?m)^(?:# )?{name}=.*$", f"{name}={value}", env_text)
        assert found == 1, f"{name} is missing from .env.example"
    for name in remove:
        env_text = re.sub(rf"(?m)^{name}=.*\n", "", env_text)
    (tmp_path / ".env").write_text(f"{env_text}\n{extra_env}", encoding="utf-8")
    command = [docker, "compose"]
    for name in files:
        shutil.copy(_REPO / name, tmp_path / name)
        command += ["-f", name]
    env = _env(COMPOSE_PROFILES=profiles)
    return subprocess.run(
        command + ["config", "--format", "json"], cwd=tmp_path, env=env, capture_output=True, text=True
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


def test_every_production_service_caps_its_log_files(tmp_path: Path) -> None:
    files = ("docker-compose.yml", "docker-compose.prod.yml")
    services = _services(_render(tmp_path, *files, profiles="transcription"))
    assert set(services) == {
        "postgres", "embedder", "transcriber", "erp", "browser", "api", "mcp", "web", "caddy"
    }  # fmt: skip
    for name, service in services.items():
        assert service["logging"] == {
            "driver": "json-file",
            "options": {"max-size": "10m", "max-file": "5"},
        }, name


_SSO_ENV = """
OIDC_TENANT_ID=11111111-1111-4111-8111-111111111111
OIDC_CLIENT_ID=not-a-real-client
OIDC_CLIENT_SECRET=not-a-real-client-secret
"""
_PROD_FILES = ("docker-compose.yml", "docker-compose.prod.yml")
_SSO_FILES = (*_PROD_FILES, "docker-compose.sso.yml")


def test_production_services_drop_privileges_and_the_front_reaches_no_data(tmp_path: Path) -> None:
    files = ("docker-compose.yml", "docker-compose.prod.yml", "docker-compose.ha.yml")
    services = _services(_render(tmp_path, *files, profiles="transcription"))
    for name, service in services.items():
        assert service.get("security_opt") == ["no-new-privileges:true"], name
    # postgres and its replica start as root and switch user themselves.
    for name in set(services) - {"postgres", "postgres-replica"}:
        assert service_capabilities(services[name]) == (
            ["ALL"],
            ["NET_BIND_SERVICE", "DAC_READ_SEARCH"] if name == "caddy" else [],
        )
    # Caddy and web share a network with the api only: not with the database, the tool server or the embedder.
    networks = {name: set(service["networks"]) for name, service in services.items()}
    assert networks["caddy"] == networks["web"] == {"front"}
    assert networks["api"] == {"default", "front"}
    assert [name for name, joined in networks.items() if "front" in joined] == ["api", "caddy", "web"]
    for name in ("postgres", "postgres-replica"):
        assert services[name]["image"] == "construction-agent-demo-postgres", name


def service_capabilities(service: dict[str, Any]) -> tuple[list[str], list[str]]:
    return service.get("cap_drop", []), service.get("cap_add", [])


def test_the_third_party_images_of_production_are_pinned_patched_and_scanned() -> None:
    workflow = yaml.safe_load((_REPO / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    included = workflow["jobs"]["docker"]["strategy"]["matrix"]["include"]
    dependabot = yaml.safe_load((_REPO / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    watched = next(u for u in dependabot["updates"] if u["package-ecosystem"] == "docker")["directories"]
    for name in ("caddy", "postgres"):
        dockerfile = (_REPO / "deploy" / "images" / name / "Dockerfile").read_text(encoding="utf-8")
        assert re.search(r"(?m)^FROM \S+:\S+@sha256:[0-9a-f]{64}$", dockerfile), name
        assert re.search(r"(?m)^RUN (apk|apt-get update && apt-get) upgrade", dockerfile), name
        assert {"image": name, "context": f"deploy/images/{name}"} in included
        assert f"/deploy/images/{name}" in watched


def test_the_proxy_keeps_sign_in_values_out_of_both_of_its_logs() -> None:
    caddyfile = (_REPO / "deploy" / "Caddyfile").read_text(encoding="utf-8")
    default_log, site = caddyfile.split("{$DOMAIN} {")
    # Error entries go to the default logger, access entries to the site's.
    for block in (default_log, site):
        assert "request>uri query {\n\t\t\t\tdelete code\n\t\t\t\tdelete state" in block
    assert "resp_headers>Location delete" in site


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
  config) echo "${STUB_CONFIG:-JWT_SECRET_FILE: /run/secrets/jwt_secret}" ;;
  *jwt_ttl_minutes*) echo "${STUB_TTL:-480}" ;;
  *--force-recreate*) echo "  files: $(cat secrets/jwt_secret)" >>"$STUB_LOG" ;;
  *get_settings*) echo "$STUB_PUBLIC_DEMO" ;;
  *scripts.reset_demo*) exit "${STUB_RESET_EXIT:-0}" ;;
  *scripts.retention*) exit "${STUB_RETENTION_EXIT:-0}" ;;
  *scripts.trace_eval*) exit "${STUB_TRACE_EXIT:-0}" ;;
  *pg_restore*) cat >/dev/null; exit "${STUB_RESTORE_EXIT:-0}" ;;
  *"-d mhc_restore -q"*) sed 's/^/  sql: /' >>"$STUB_LOG" ;;
  *'$POSTGRES_DB'*) sed 's/^/  sql: /' >>"$STUB_LOG" ;;
  "ps --services --status running") printf '%s\\n' ${STUB_RUNNING-} ;;
  *manage_users*) exit "${STUB_REVOKE_EXIT:-0}" ;;
  *disabled_at*) echo "${STUB_DISABLED:-}" ;;
  *quarterly_review*) printf '%s' "${STUB_REPORT-}"; exit "${STUB_REVIEW_EXIT:-0}" ;;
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
    # The report reads the runs that retention and the reset delete, so it comes first; retention deletes, so
    # it comes after the backup.
    assert lines[:3] == [
        "run --rm --no-deps -T api python -m scripts.trace_eval report --since 26h",
        "backup",
        "run --rm --no-deps -T api python -m scripts.retention --yes",
    ]
    assert lines[3] == "stop api mcp erp"  # the ERP stand-in forgets its entries when it stops
    assert lines[4] == "run --rm --no-deps -T api python -m scripts.reset_demo --yes"
    assert lines[5:] == ["start erp api mcp"]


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


def test_nightly_runs_retention_when_the_data_is_kept(tmp_path: Path) -> None:
    deploy = _nightly(tmp_path, backup_exit=0)
    result = deploy.run(STUB_PUBLIC_DEMO="False", NIGHTLY_RESET="false")
    assert result.returncode == 0, result.stderr
    assert deploy.calls("scripts.retention --yes") == 1


def test_nightly_reports_a_failed_retention_job_and_still_resets(tmp_path: Path) -> None:
    deploy = _nightly(tmp_path, backup_exit=0)
    result = deploy.run(STUB_RETENTION_EXIT="1")
    assert result.returncode == 1
    assert deploy.calls("scripts.reset_demo") == 1
    assert deploy.calls("scripts.send_alert MHC demo nightly job: The retention job failed.") == 1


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
    # Nothing is deleted by age without a copy from tonight.
    assert deploy.calls("scripts.retention") == 0
    message = "MHC demo nightly job: the backup failed. Retention was not run."
    assert deploy.calls(f"scripts.send_alert {message}") == 1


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


@pytest.mark.parametrize("with_store", [False, True])
def test_backup_copies_the_secrets_store_when_there_is_one(tmp_path: Path, with_store: bool) -> None:
    deploy = Deploy(tmp_path, "backup.sh")
    _executable(tmp_path / "age-ok", "#!/bin/sh\nexec cat\n")
    rclone = _executable(tmp_path / "rclone-stub", '#!/bin/sh\necho "rclone $2" >>"$STUB_LOG"\n')
    if with_store:
        (tmp_path / "secrets.sops.json").write_text('{"jwt_secret": "ENC[stand-in]"}')
    result = deploy.run(
        AGE=str(tmp_path / "age-ok"),
        RCLONE=str(rclone),
        BACKUP_AGE_RECIPIENT="age1stand-in",
        BACKUP_REMOTE="offsite:x",
    )
    assert result.returncode == 0, result.stderr
    assert deploy.calls("/secrets-") == int(with_store)
    copies = list((tmp_path / "backups").glob("secrets-*.sops.json"))
    assert len(copies) == int(with_store)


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


def test_restore_ends_every_sign_in_and_names_who_was_disabled(tmp_path: Path) -> None:
    """The backup brings back sessions, Teams freshness and accounts disabled since it was made."""
    deploy = _restore(tmp_path)
    result = deploy.run(
        "--yes", "db.dump.age", "mhc.key", AGE=str(tmp_path / "age-ok"), STUB_DISABLED="left.company"
    )
    assert result.returncode == 0, result.stderr
    lines = deploy.log.read_text().splitlines()

    def first(needle: str) -> int:
        return next(number for number, line in enumerate(lines) if needle in line)

    # Who is disabled now is read before the swap; sessions end after it and before anything serves.
    assert first("disabled_at") < first("RENAME")
    assert first("RENAME") < first("manage_users revoke --all") < first("start api mcp")
    assert "alembic upgrade head" in lines[first("manage_users revoke --all")]
    assert "left.company" in result.stdout and "disable" in result.stdout


def test_restore_keeps_the_api_stopped_when_it_cannot_end_the_sessions(tmp_path: Path) -> None:
    deploy = _restore(tmp_path)
    result = deploy.run("--yes", "db.dump.age", "mhc.key", AGE=str(tmp_path / "age-ok"), STUB_REVOKE_EXIT="1")
    assert result.returncode != 0
    assert deploy.calls("start api mcp") == 0
    assert "revoke --all" in result.stderr


# --- make retention ---------------------------------------------------------------------------------


def test_the_retention_preview_reads_the_periods_as_the_nightly_job_does(tmp_path: Path) -> None:
    make = shutil.which("make")
    if make is None:
        pytest.skip("make is not installed")
    result = subprocess.run(
        [make, "-n", "-C", str(_REPO), "retention", "COMPOSE=compose"], capture_output=True, text=True
    )
    # A new container: `exec` would answer with the periods the running api started with.
    assert "compose run --rm --no-deps api python -m scripts.retention" in result.stdout, result.stderr
    assert "--yes" not in result.stdout


# --- make review ------------------------------------------------------------------------------------

SIGNED = "# Access review 2027-Q1\nSigned: a person\n"


def _make_review(tmp_path: Path, **env: str) -> subprocess.CompletedProcess[str]:
    make = shutil.which("make")
    if make is None:
        pytest.skip("make is not installed")
    shutil.copy(_REPO / "Makefile", tmp_path / "Makefile")
    stub = _executable(tmp_path / "compose-stub", _COMPOSE_STUB)
    command = [make, "-C", str(tmp_path), "review", "QUARTER=2027-Q1", f"COMPOSE={stub}"]
    return subprocess.run(
        command, env=_env(STUB_LOG=str(tmp_path / "compose.log"), **env), capture_output=True, text=True
    )


@pytest.mark.parametrize(("status", "report"), [("0", "report\n"), ("2", ""), ("1", "")])
def test_make_review_never_replaces_a_report(tmp_path: Path, status: str, report: str) -> None:
    (tmp_path / "reviews").mkdir()
    signed = tmp_path / "reviews" / "2027-Q1.md"
    signed.write_text(SIGNED, encoding="utf-8")
    result = _make_review(tmp_path, STUB_REPORT=report, STUB_REVIEW_EXIT=status)
    assert result.returncode != 0
    assert signed.read_text(encoding="utf-8") == SIGNED
    assert "2027-Q1.md" in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("status", "report", "written"),
    [("0", "report", True), ("1", "report with a failed check", True), ("2", "", False), ("1", "", False)],
)
def test_make_review_writes_a_report_only_when_there_is_one(
    tmp_path: Path, status: str, report: str, written: bool
) -> None:
    result = _make_review(tmp_path, STUB_REPORT=report, STUB_REVIEW_EXIT=status)
    assert (result.returncode == 0) == (status == "0"), result.stderr
    path = tmp_path / "reviews" / "2027-Q1.md"
    assert path.exists() == written
    if written:
        assert path.read_text(encoding="utf-8") == report
        assert path.stat().st_mode & 0o077 == 0
    # No half-written file stays behind.
    assert [p.name for p in (tmp_path / "reviews").iterdir()] == (["2027-Q1.md"] if written else [])


# --- docker-compose.secrets.yml and deploy/secrets.sh ---

_SECRET_FILES = (*_PROD_FILES, "docker-compose.secrets.yml")
_BACKEND_KEYS = {
    "postgres_password",
    "jwt_secret",
    "jwt_secret_previous",
    "jwt_secret_previous_expires_at",
    "anthropic_api_key",
    "alert_webhook_url",
}
_MOUNTED = {
    "postgres": {"postgres_password"},
    "api": _BACKEND_KEYS
    | {"admin_password", "langfuse_secret_key", "teams_app_password", "oidc_client_secret"},
    "mcp": _BACKEND_KEYS | {"browser_service_key"},
    "erp": {"erp_password"},
    "browser": {"erp_password", "browser_service_key"},
}
"""Least privilege: web, embedder, transcriber and caddy mount none."""


_SECRET_LINES = ("JWT_SECRET", "POSTGRES_PASSWORD", "ANTHROPIC_API_KEY", "ADMIN_PASSWORD")


def _secret_services(tmp_path: Path, *files: str, extra_env: str = "") -> dict:
    """The rendered stack with `.env` as the runbook leaves it: no secret line."""
    values = {"DOMAIN": "agent.example.com"}
    rendered = _render(tmp_path, *files, values=values, remove=_SECRET_LINES, extra_env=extra_env)
    return _services(rendered)


def _init_secrets(tmp_path: Path) -> Path:
    (tmp_path / "deploy").mkdir(exist_ok=True)
    script = tmp_path / "deploy" / "secrets.sh"
    shutil.copy(_REPO / "deploy" / "secrets.sh", script)
    result = subprocess.run([str(script), "init"], env=_env(), capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return tmp_path / "secrets"


def test_secrets_init_creates_every_mounted_file_once(tmp_path: Path) -> None:
    secrets = _init_secrets(tmp_path)
    declared = set.union(*_MOUNTED.values())
    assert {path.name for path in secrets.iterdir()} == declared
    assert secrets.stat().st_mode & 0o777 == 0o700
    assert {path.stat().st_mode & 0o777 for path in secrets.iterdir()} == {0o444}
    generated = {"jwt_secret", "postgres_password", "admin_password", "erp_password", "browser_service_key"}
    content = {path.name: path.read_text() for path in secrets.iterdir()}
    assert all(len(content[name]) >= 32 for name in generated)
    assert len(set(content[name] for name in generated)) == len(generated)
    assert all(content[name] == "" for name in declared - generated)
    (secrets / "anthropic_api_key").chmod(0o600)
    (secrets / "anthropic_api_key").write_text("put-there-by-hand")
    _init_secrets(tmp_path)
    after = {path.name: path.read_text() for path in secrets.iterdir()}
    assert after == {**content, "anthropic_api_key": "put-there-by-hand"}


def test_secrets_init_names_what_env_still_sets_and_prints_no_value(tmp_path: Path) -> None:
    (tmp_path / "deploy").mkdir()
    (tmp_path / "deploy" / "secrets.sh").write_text((_REPO / "deploy" / "secrets.sh").read_text())
    (tmp_path / ".env").write_text("POSTGRES_PASSWORD=marker-in-env\nDOMAIN=x\nALERT_WEBHOOK_URL=\n")
    result = subprocess.run(
        ["bash", str(tmp_path / "deploy" / "secrets.sh"), "init"], env=_env(), capture_output=True, text=True
    )
    assert result.returncode == 0, result.stderr
    assert ".env still sets: POSTGRES_PASSWORD" in result.stdout
    printed = result.stdout + result.stderr
    assert "marker-in-env" not in printed
    assert (tmp_path / "secrets" / "jwt_secret").read_text() not in printed


def test_secrets_overlay_mounts_the_directory_env_names(tmp_path: Path) -> None:
    values = {"DOMAIN": "agent.example.com"}
    rendered = _render(tmp_path, *_SECRET_FILES, values=values, extra_env="SECRETS_DIR=/run/mhc-secrets\n")
    assert rendered.returncode == 0, rendered.stderr
    declared = json.loads(rendered.stdout)["secrets"]
    assert {name: entry["file"] for name, entry in declared.items()} == {
        name: f"/run/mhc-secrets/{name}" for name in set.union(*_MOUNTED.values())
    }


@pytest.mark.parametrize("sso", [False, True])
def test_secrets_overlay_puts_no_value_in_any_environment(tmp_path: Path, sso: bool) -> None:
    secrets = _init_secrets(tmp_path)
    files = _SECRET_FILES
    extra = "POSTGRES_PASSWORD=left-in-env-by-mistake\n"
    if sso:
        files = (*_SSO_FILES, "docker-compose.secrets.yml")
        extra += "OIDC_TENANT_ID=11111111-1111-4111-8111-111111111111\nOIDC_CLIENT_ID=client\n"
    services = _secret_services(tmp_path, *files, extra_env=extra)
    values = [path.read_text() for path in secrets.iterdir() if path.read_text()]
    for name, service in services.items():
        environment = service.get("environment") or {}
        rendered = json.dumps(service)
        assert not [value for value in values if value in rendered], name
        mounted = {entry["source"] for entry in service.get("secrets", [])}
        assert mounted == _MOUNTED.get(name, set()), name
        # Every mounted file is read through one `_FILE` variable, and every variable has its mount.
        read = {
            value.removeprefix("/run/secrets/")
            for key, value in environment.items()
            if key.endswith("_FILE") and value.startswith("/run/secrets/")
        }
        assert read == mounted, name
    for name in ("api", "mcp"):
        environment = services[name]["environment"]
        for key in ("DATABASE_URL", "DATABASE_URL_SYNC"):
            assert environment[key].endswith("://mhc@postgres:5432/mhc"), key
        for key in ("JWT_SECRET", "ANTHROPIC_API_KEY"):
            assert environment[key] == "", key
    assert services["postgres"]["environment"]["POSTGRES_PASSWORD"] == ""


def _as_process(monkeypatch: pytest.MonkeyPatch, environment: dict[str, str], secrets: Path) -> Settings:
    """The settings a container with this rendered environment would load, its mounts read from `secrets`."""
    for name in list(os.environ):
        monkeypatch.delenv(name)
    for name, value in environment.items():
        monkeypatch.setenv(name, value.replace("/run/secrets", str(secrets)) if value else "")
    return Settings(_env_file=None)  # pyright: ignore[reportCallIssue]


def _write(path: Path, value: str) -> None:
    path.chmod(0o600)
    path.write_text(value)


@pytest.mark.parametrize("name", ["api", "mcp"])
def test_the_rendered_backend_refuses_missing_secrets_and_starts_with_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The compose file no longer requires the secrets (`:-`), so the process itself has to."""
    secrets = _init_secrets(tmp_path)
    environment = _secret_services(tmp_path, *_SECRET_FILES)[name]["environment"]
    settings = _as_process(monkeypatch, environment, secrets)
    assert settings.jwt_secret.get_secret_value() == (secrets / "jwt_secret").read_text()
    assert settings.db_url.password == (secrets / "postgres_password").read_text()
    # No model key yet: the api builds its model at start-up and stops there.
    with pytest.raises(LLMError, match="ANTHROPIC_API_KEY is not set"):
        create_chat_model(settings)
    _write(secrets / "anthropic_api_key", "not-a-real-key")
    create_chat_model(_as_process(monkeypatch, environment, secrets))
    _write(secrets / "jwt_secret", "")
    with pytest.raises(ValueError, match="JWT_SECRET is a placeholder or shorter"):
        _as_process(monkeypatch, environment, secrets)


def test_a_secret_line_left_in_env_stops_the_backend(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    secrets = _init_secrets(tmp_path)
    rendered = _render(tmp_path, *_SECRET_FILES, values={"DOMAIN": "agent.example.com"})
    environment = _services(rendered)["api"]["environment"]
    with pytest.raises(ValueError, match="JWT_SECRET and JWT_SECRET_FILE are both set"):
        _as_process(monkeypatch, environment, secrets)


def test_without_secrets_production_gets_empty_values_not_the_local_defaults(tmp_path: Path) -> None:
    services = _secret_services(tmp_path, *_PROD_FILES)
    assert services["api"]["environment"]["JWT_SECRET"] == ""
    assert services["mcp"]["environment"]["JWT_SECRET"] == ""
    assert services["mcp"]["environment"]["BROWSER_SERVICE_KEY"] == ""
    assert services["erp"]["environment"]["ERP_PASSWORD"] == ""
    assert services["browser"]["environment"]["ERP_PASSWORD"] == ""
    assert services["browser"]["environment"]["BROWSER_SERVICE_KEY"] == ""


def _rotation(tmp_path: Path) -> tuple[Deploy, Path]:
    deploy = Deploy(tmp_path, "secrets.sh")
    return deploy, _init_secrets(tmp_path)


_RECREATE = "up -d --no-deps --force-recreate --wait "


def test_rotate_jwt_keeps_the_old_key_and_recreates_mcp_first(tmp_path: Path) -> None:
    deploy, secrets = _rotation(tmp_path)
    old = (secrets / "jwt_secret").read_text()
    before = int(time.time())
    result = deploy.run("rotate-jwt", STUB_TTL="30")
    assert result.returncode == 0, result.stderr
    new = (secrets / "jwt_secret").read_text()
    assert new != old and len(new) == 64
    assert (secrets / "jwt_secret_previous").read_text() == old
    end = int((secrets / "jwt_secret_previous_expires_at").read_text())
    assert before + 30 * 60 <= end <= int(time.time()) + 30 * 60
    assert (secrets / "jwt_secret").stat().st_mode & 0o777 == 0o444
    lines = deploy.log.read_text().splitlines()
    recreated = [line for line in lines if "--force-recreate" in line]
    assert recreated == [f"{_RECREATE}mcp", f"{_RECREATE}api"]
    # The containers are recreated only after the files hold the new key.
    assert lines.count(f"  files: {new}") == 2
    assert deploy.calls("revoke") == 0
    assert old not in result.stdout + result.stderr and new not in result.stdout + result.stderr


def test_rotate_jwt_twice_is_refused_while_the_first_old_key_is_accepted(tmp_path: Path) -> None:
    deploy, secrets = _rotation(tmp_path)
    assert deploy.run("rotate-jwt").returncode == 0
    held = {path.name: path.read_text() for path in secrets.iterdir()}
    result = deploy.run("rotate-jwt")
    assert result.returncode == 1
    assert "still accepted" in result.stderr
    assert {path.name: path.read_text() for path in secrets.iterdir()} == held
    assert deploy.calls("--force-recreate") == 0


def test_rotate_jwt_emergency_drops_the_old_key_and_ends_sessions(tmp_path: Path) -> None:
    deploy, secrets = _rotation(tmp_path)
    assert deploy.run("rotate-jwt").returncode == 0
    old = (secrets / "jwt_secret").read_text()
    result = deploy.run("rotate-jwt", "--emergency")
    assert result.returncode == 0, result.stderr
    assert (secrets / "jwt_secret").read_text() != old
    assert (secrets / "jwt_secret_previous").read_text() == ""
    assert (secrets / "jwt_secret_previous_expires_at").read_text() == ""
    lines = deploy.log.read_text().splitlines()
    assert lines[-1] == "run --rm --no-deps -T api python -m scripts.manage_users revoke --all"
    assert deploy.calls("--force-recreate") == 2


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"STUB_CONFIG": "services: {}"}, "does not mount the secret files"),
        ({"STUB_TTL": "Traceback"}, "could not read JWT_TTL_MINUTES"),
    ],
)
def test_rotate_jwt_changes_nothing_when_it_cannot_be_applied(
    tmp_path: Path, env: dict[str, str], message: str
) -> None:
    deploy, secrets = _rotation(tmp_path)
    held = {path.name: path.read_text() for path in secrets.iterdir()}
    result = deploy.run("rotate-jwt", **env)
    assert result.returncode == 1
    assert message in result.stderr
    assert {path.name: path.read_text() for path in secrets.iterdir()} == held
    assert deploy.calls("--force-recreate") == 0


def test_rotate_jwt_needs_the_deployments_compose_command(tmp_path: Path) -> None:
    _deploy, secrets = _rotation(tmp_path)
    held = (secrets / "jwt_secret").read_text()
    result = subprocess.run(
        [str(tmp_path / "deploy" / "secrets.sh"), "rotate-jwt"], env=_env(), capture_output=True, text=True
    )
    assert result.returncode != 0
    assert "set COMPOSE" in result.stderr
    assert (secrets / "jwt_secret").read_text() == held


# --- deploy/db-role.sh and the role it makes ---


def test_db_role_gives_the_database_to_the_role_and_moves_the_app_to_it(tmp_path: Path) -> None:
    deploy = Deploy(tmp_path, "db-role.sh")
    shutil.copy(_REPO / "deploy" / "db_role.sql", tmp_path / "deploy")
    (tmp_path / ".env").write_text("DOMAIN=agent.example.com\nAPP_DB_USER=mhc_web\n")
    result = deploy.run(STUB_RUNNING="postgres mcp api")
    assert result.returncode == 0, result.stderr
    log = deploy.log.read_text()
    assert "sql: SET mhc.app_role = 'mhc_web';" in log
    assert log.index("CREATE ROLE") < log.index("--force-recreate --wait mcp") < log.index("--wait api")
    assert (tmp_path / ".env").read_text() == "DOMAIN=agent.example.com\nAPP_DB_USER=mhc_web\n"


def test_db_role_defaults_the_name_and_recreates_only_what_runs(tmp_path: Path) -> None:
    deploy = Deploy(tmp_path, "db-role.sh")
    shutil.copy(_REPO / "deploy" / "db_role.sql", tmp_path / "deploy")
    result = deploy.run()
    assert result.returncode == 0, result.stderr
    assert (tmp_path / ".env").read_text() == "APP_DB_USER=mhc_app\n"
    assert deploy.calls("--force-recreate") == 0
    refused = deploy.run(APP_DB_USER="mhc'; DROP")
    assert refused.returncode == 1 and deploy.log.read_text() == ""  # nothing was asked of compose


def test_restore_hands_the_restored_database_to_the_applications_role(tmp_path: Path) -> None:
    deploy = _restore(tmp_path)
    shutil.copy(_REPO / "deploy" / "db_role.sql", tmp_path / "deploy")
    (tmp_path / ".env").write_text("APP_DB_USER=mhc_app\n")
    result = deploy.run("--yes", "db.dump.age", "mhc.key", AGE=str(tmp_path / "age-ok"))
    assert result.returncode == 0, result.stderr
    log = deploy.log.read_text()
    assert "--no-owner" in log
    assert log.index("sql: SET mhc.app_role = 'mhc_app';") < log.index("RENAME TO mhc")


@pytest.mark.parametrize("secrets_overlay", [False, True])
def test_app_db_user_is_the_role_api_and_mcp_connect_as(tmp_path: Path, secrets_overlay: bool) -> None:
    files = _PROD_FILES + (("docker-compose.secrets.yml",) if secrets_overlay else ())
    values = {"DOMAIN": _REQUIRED["DOMAIN"]} if secrets_overlay else _REQUIRED
    remove = ("JWT_SECRET", "POSTGRES_PASSWORD") if secrets_overlay else ()
    for extra, user in (("", "mhc"), ("APP_DB_USER=mhc_app\n", "mhc_app")):
        services = _services(_render(tmp_path, *files, extra_env=extra, values=values, remove=remove))
        for name in ("api", "mcp"):
            for url in ("DATABASE_URL", "DATABASE_URL_SYNC"):
                assert f"://{user}" in services[name]["environment"][url], (name, url)
        assert services["postgres"]["environment"]["POSTGRES_USER"] == "mhc"
