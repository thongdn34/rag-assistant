"""`docker-compose.ha.yml`, `deploy/ha.sh` and `deploy/replica.sh`, with stand-ins for compose and Postgres
(no containers). Replication and failover on real containers are a manual run
(docs/operations/postgres-ha.md)."""

import os
import subprocess
from pathlib import Path

import pytest

from tests.test_deploy import Deploy, _executable, _render, _services

_REPO = Path(__file__).resolve().parents[2]

# The primary and the replica answer the queries of ha.sh from STUB_* variables.
_COMPOSE_STUB = """#!/usr/bin/env bash
echo "$*" >>"$STUB_LOG"
case "$*" in
  "config --services") printf '%s\\n' ${STUB_SERVICES-postgres postgres-replica api mcp} ;;
  *pg_isready*) exit "${STUB_PRIMARY_DOWN:-0}" ;;
  *psql*)
    sql=$(cat)
    printf '%s\\n' "$sql" | sed 's/^/  sql: /' >>"$STUB_LOG"
    case $sql in
      *"SELECT pg_is_in_recovery"*) echo "${STUB_RECOVERY-t}" ;;
      *"SELECT pg_promote"*) echo "${STUB_PROMOTED-t}" ;;
      *"SELECT COALESCE(r.state"*) echo "${STUB_STATUS-streaming 0 reserved}" ;;
      *"SELECT pg_current_wal_lsn"*) echo "0/1000" ;;
      *"SELECT pg_last_wal_replay_lsn"*) echo t ;;
    esac
    ;;
  *"ls -A"*) exit "${STUB_VOLUME_FULL:-0}" ;;
esac
"""


def _ha(tmp_path: Path) -> Deploy:
    deploy = Deploy(tmp_path, "ha.sh")
    _executable(deploy.compose, _COMPOSE_STUB)
    (tmp_path / ".env").write_text("DOMAIN=agent.example.com\n")
    (tmp_path / ".env").chmod(0o600)
    return deploy


def _order(deploy: Deploy, *needles: str) -> list[int]:
    lines = deploy.log.read_text().splitlines()
    return [next(number for number, line in enumerate(lines) if needle in line) for needle in needles]


def test_status_is_zero_only_for_a_replica_that_streams_and_is_close(tmp_path: Path) -> None:
    deploy = _ha(tmp_path)
    result = deploy.run("status")
    assert result.returncode == 0, result.stderr
    assert "replica streaming, 0 bytes behind" in result.stdout
    for env in (
        {"STUB_STATUS": "absent -1 reserved"},
        {"STUB_STATUS": "catchup 10 reserved"},
        {"STUB_STATUS": "streaming 20000000 reserved"},
        {"STUB_STATUS": "streaming 2000 reserved", "HA_MAX_LAG_BYTES": "1000"},
        {"STUB_RECOVERY": "f"},
    ):
        result = deploy.run("status", **env)
        assert result.returncode == 1, env
        assert "NOT in step" in result.stderr, env


def test_promote_stops_the_writers_and_fences_the_old_primary_before_promoting(tmp_path: Path) -> None:
    deploy = _ha(tmp_path)
    result = deploy.run("promote")
    assert result.returncode == 0, result.stderr
    order = _order(
        deploy,
        "stop api mcp",
        "SELECT pg_current_wal_lsn",
        "rm -sf postgres",
        "SELECT pg_promote",
        "rm -sf postgres-replica",
        "up -d --no-deps --wait postgres",
        "up -d --no-deps --wait api",
    )
    assert order == sorted(order)
    env = (tmp_path / ".env").read_text().splitlines()
    assert env == [
        "DOMAIN=agent.example.com",
        "PG_PRIMARY_VOLUME=pg_replica_data",
        "PG_REPLICA_VOLUME=pg_data",
    ]
    assert (tmp_path / ".env").stat().st_mode & 0o777 == 0o600
    # A second failover, after the rebuild, moves back; each name stays in .env once.
    assert deploy.run("promote").returncode == 0
    assert (tmp_path / ".env").read_text().splitlines() == [
        "DOMAIN=agent.example.com",
        "PG_PRIMARY_VOLUME=pg_data",
        "PG_REPLICA_VOLUME=pg_replica_data",
    ]


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"STUB_RECOVERY": "f"}, "not running as a standby"),
        ({"STUB_STATUS": "streaming 20000000 reserved"}, "the replica is behind"),
        ({"STUB_STATUS": "absent -1 lost"}, "the replica is behind"),
        ({"STUB_SERVICES": "postgres api mcp"}, "does not include docker-compose.ha.yml"),
        ({"PG_REPLICA_VOLUME": "pg_data"}, "are both pg_data"),
    ],
)
def test_promote_changes_nothing_when_it_is_not_safe(
    tmp_path: Path, env: dict[str, str], message: str
) -> None:
    deploy = _ha(tmp_path)
    result = deploy.run("promote", **env)
    assert result.returncode == 1
    assert message in result.stderr
    assert deploy.calls("stop ") == deploy.calls("rm -sf") == deploy.calls("pg_promote") == 0
    assert "PG_" not in (tmp_path / ".env").read_text()


def test_promote_without_the_primary_needs_force_and_says_what_is_lost(tmp_path: Path) -> None:
    deploy = _ha(tmp_path)
    down = {"STUB_PRIMARY_DOWN": "2", "STUB_STATUS": "absent -1 reserved"}
    result = deploy.run("promote", **down)
    assert result.returncode == 1
    assert "promote --force" in result.stderr
    assert deploy.calls("stop ") == deploy.calls("rm -sf") == deploy.calls("pg_promote") == 0
    result = deploy.run("promote", "--force", **down)
    assert result.returncode == 0, result.stderr
    assert "Later ones are lost" in result.stdout
    assert deploy.calls("SELECT pg_current_wal_lsn") == 0
    assert deploy.calls("SELECT pg_promote") == 1


def test_quoted_volume_names_in_env_are_read_as_compose_reads_them(tmp_path: Path) -> None:
    deploy = _ha(tmp_path)
    (tmp_path / ".env").write_text("PG_PRIMARY_VOLUME=\"pg_replica_data\"\nPG_REPLICA_VOLUME='pg_data'\n")
    assert deploy.run("promote").returncode == 0
    assert (tmp_path / ".env").read_text().splitlines() == [
        "PG_PRIMARY_VOLUME=pg_data",
        "PG_REPLICA_VOLUME=pg_replica_data",
    ]


def test_a_failed_promotion_starts_the_old_primary_again_and_keeps_env(tmp_path: Path) -> None:
    deploy = _ha(tmp_path)
    result = deploy.run("promote", STUB_PROMOTED="f")
    assert result.returncode == 1
    assert "the old primary is started again" in result.stderr
    order = _order(deploy, "SELECT pg_promote", "up -d --no-deps postgres", "start api mcp")
    assert order == sorted(order)
    assert "PG_" not in (tmp_path / ".env").read_text()


def test_init_never_deletes_a_full_volume_without_being_told(tmp_path: Path) -> None:
    deploy = _ha(tmp_path)
    result = deploy.run("init", STUB_VOLUME_FULL="1")
    assert result.returncode == 1
    assert "init --rebuild --yes" in result.stderr
    assert deploy.calls("pg_basebackup") == deploy.calls("CREATE ROLE") == 0
    assert deploy.run("init", "--rebuild").returncode == 2
    result = deploy.run("init", "--rebuild", "--yes", STUB_VOLUME_FULL="1")
    assert result.returncode == 0, result.stderr
    assert deploy.calls("pg_basebackup") == 1


def test_init_makes_a_replication_password_that_no_command_line_holds(tmp_path: Path) -> None:
    deploy = _ha(tmp_path)
    assert deploy.run("init").returncode == 0
    lines = deploy.log.read_text().splitlines()
    altered = next(line for line in lines if "ALTER ROLE replicator" in line)
    password = altered.split("'")[1]
    assert len(password) == 48
    assert [line for line in lines if password in line] == [altered]
    assert altered.startswith("  sql: ")


def test_nightly_checks_the_replica_only_where_there_is_one(tmp_path: Path) -> None:
    deploy = Deploy(tmp_path, "nightly.sh")
    _executable(tmp_path / "deploy" / "backup.sh", "#!/bin/sh\nexit 0\n")
    _executable(tmp_path / "deploy" / "ha.sh", '#!/bin/sh\necho "ha $*" >>"$STUB_LOG"\nexit 1\n')
    assert deploy.run().returncode == 0
    assert deploy.calls("ha status") == 0
    # The overlay in COMPOSE is what says the deployment has a replica.
    compose = _executable(tmp_path / "compose-docker-compose.ha.yml", deploy.compose.read_text())
    deploy.compose = compose
    result = deploy.run()
    assert result.returncode == 1
    assert "The Postgres replica is not in step" in result.stderr
    assert deploy.calls("ha status") == 1


# --- deploy/replica.sh --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("files", "starts", "message"),
    [
        ((), False, "not set up yet"),
        (("PG_VERSION",), False, "not a standby and is left alone"),
        (("PG_VERSION", "standby.signal"), True, ""),
    ],
)
def test_the_replica_starts_only_a_standby(
    tmp_path: Path, files: tuple[str, ...], starts: bool, message: str
) -> None:
    data = tmp_path / "data"
    data.mkdir()
    for name in files:
        (data / name).write_text("17" if name == "PG_VERSION" else "")
    stubs = tmp_path / "bin"
    stubs.mkdir()
    _executable(stubs / "sleep", "#!/bin/sh\nexit 0\n")
    _executable(stubs / "docker-entrypoint.sh", '#!/bin/sh\necho "started $*"\n')
    result = subprocess.run(
        ["bash", str(_REPO / "deploy" / "replica.sh")],
        env={"PATH": f"{stubs}:{os.environ['PATH']}", "PGDATA": str(data)},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert ("started postgres" in result.stdout) == starts
    assert message in result.stdout


# --- compose -------------------------------------------------------------------------------------------

_HA_FILES = ("docker-compose.yml", "docker-compose.prod.yml", "docker-compose.ha.yml")


def _volume(service: dict) -> str:
    return next(v["source"] for v in service["volumes"] if v["target"] == "/var/lib/postgresql/data")


def test_the_volumes_follow_env_with_and_without_the_overlay(tmp_path: Path) -> None:
    services = _services(_render(tmp_path, *_HA_FILES))
    assert _volume(services["postgres"]) == "pg_data"
    replica = services["postgres-replica"]
    assert _volume(replica) == "pg_replica_data"
    assert not replica.get("ports") and not services["postgres"].get("ports")
    assert replica["logging"]["options"] == {"max-size": "10m", "max-file": "5"}
    assert "max_slot_wal_keep_size=2GB" in services["postgres"]["command"]

    swapped = "PG_PRIMARY_VOLUME=pg_replica_data\nPG_REPLICA_VOLUME=pg_data\n"
    services = _services(_render(tmp_path, *_HA_FILES, extra_env=swapped))
    assert _volume(services["postgres"]) == "pg_replica_data"
    assert _volume(services["postgres-replica"]) == "pg_data"
    # Leaving the overlay out after a failover must not bring the old data back.
    services = _services(_render(tmp_path, "docker-compose.yml", extra_env=swapped))
    assert _volume(services["postgres"]) == "pg_replica_data"


def test_the_default_stack_has_no_replica(tmp_path: Path) -> None:
    services = _services(_render(tmp_path, "docker-compose.yml"))
    assert "postgres-replica" not in services
    assert _volume(services["postgres"]) == "pg_data"
    assert not services["postgres"].get("command")
