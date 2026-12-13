"""Which stack `make eval` drives: never another one than it resets and reads (no Docker, no network)."""

import subprocess
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.core.settings import Settings
from app.evals.cases import load_cases
from scripts import run_evals
from scripts.run_evals import (
    StackRefused,
    Target,
    _parse,  # pyright: ignore[reportPrivateUsage]
    compose_address,
    resolve_target,
    teams_refusal,
)


class FakeDocker:
    """Answers the runner's docker commands; `ports` is what this Compose project publishes."""

    def __init__(self, ports: dict[str, str] | None = None, *, reachable: bool = True) -> None:
        self.ports = ports or {}
        self.reachable = reachable
        self.commands: list[list[str]] = []

    def __call__(self, command: list[str], **kwargs: Any) -> "subprocess.CompletedProcess[str]":
        self.commands.append(command)
        if not self.reachable:
            return subprocess.CompletedProcess(command, 1, "", "Cannot connect to the Docker daemon")
        if command[:3] == ["docker", "compose", "port"]:
            if published := self.ports.get(command[3]):
                return subprocess.CompletedProcess(command, 0, f"{published}\n", "")
            return subprocess.CompletedProcess(command, 1, "", f'service "{command[3]}" is not running')
        if command == ["docker", "ps", "-q"]:
            return subprocess.CompletedProcess(command, 0, "", "")
        raise subprocess.CalledProcessError(1, command)  # every `exec`, the reset among them


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> FakeDocker:
    monkeypatch.delenv("EVAL_BASE_URL", raising=False)
    monkeypatch.delenv("API_PORT", raising=False)
    fake = FakeDocker({"api": "127.0.0.1:18000", "postgres": "127.0.0.1:15432", "mcp": "127.0.0.1:18100"})
    monkeypatch.setattr(run_evals.subprocess, "run", fake)
    return fake


def _target(*options: str) -> Target:
    return resolve_target(_parse(list(options)))


@pytest.mark.parametrize(
    ("published", "address"),
    [
        ("127.0.0.1:18000", ("127.0.0.1", 18000)),
        ("0.0.0.0:18000", ("127.0.0.1", 18000)),
        ("[::]:18000", ("::1", 18000)),
        ("192.168.1.5:18000", ("192.168.1.5", 18000)),
        (":0", None),
        ("", None),
    ],
)
def test_the_published_port_is_read_from_compose(
    docker: FakeDocker, published: str, address: tuple[str, int] | None
) -> None:
    docker.ports["api"] = published
    assert compose_address("api", 8000) == address
    assert docker.commands == [["docker", "compose", "port", "api", "8000"]]


def test_without_a_url_the_runner_drives_what_compose_publishes(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("API_PORT", "8000")  # e.g. the first of two API_PORT lines, which Compose ignores
    assert _target() == Target("http://127.0.0.1:18000", read_container=True)
    docker.ports["api"] = "[::]:18000"
    assert _target().base_url == "http://[::1]:18000"


def test_without_a_published_api_nothing_else_is_driven(docker: FakeDocker) -> None:
    del docker.ports["api"]
    with pytest.raises(StackRefused, match="--base-url"):
        _target()


def test_without_docker_the_runner_falls_back_to_the_env_port_and_reads_no_container(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    docker.reachable = False
    monkeypatch.setenv("API_PORT", "8123")
    target = _target()
    assert (target.base_url, target.read_container) == ("http://localhost:8123", False)
    assert target.note and "http://localhost:8123" in target.note
    for option in ("--reset", "--write-baseline"):
        with pytest.raises(StackRefused, match="Docker cannot be reached"):
            _target(option)


@pytest.mark.parametrize("url", ["http://127.0.0.1:18000", "http://localhost:18000/"])
def test_a_url_that_names_the_published_port_is_accepted(docker: FakeDocker, url: str) -> None:
    assert _target("--base-url", url, "--reset") == Target(url, read_container=True)


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:8000",
        "https://localhost:18000",
        "http://localhost:18000/api",
        "http://demo.example:18000",
        "http://[::1]:18000",
    ],
)
def test_another_url_is_refused_when_the_compose_stack_would_be_reset_or_read(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    provider = ["--provider", "mock"]
    for options in ([], ["--reset"], ["--reset", *provider], ["--write-baseline", "--reset"]):
        with pytest.raises(StackRefused, match="http://127.0.0.1:18000"):
            _target("--base-url", url, *options)
    monkeypatch.setenv("EVAL_BASE_URL", url)
    with pytest.raises(StackRefused, match="--allow-other-stack"):
        _target()
    # Nothing of the Compose stack is used, so there is nothing to mix up.
    assert _target(*provider) == Target(url, read_container=False)
    # Said to be intended.
    assert _target("--reset", "--allow-other-stack") == Target(url, read_container=True)


def test_a_named_url_with_no_published_api_is_driven_but_nothing_is_reset_or_read(
    docker: FakeDocker,
) -> None:
    del docker.ports["api"]
    target = _target("--base-url", "http://localhost:8000")
    assert (target.base_url, target.read_container) == ("http://localhost:8000", False)
    assert target.note and ".env" in target.note
    with pytest.raises(StackRefused, match="publishes no api port"):
        _target("--base-url", "http://localhost:8000", "--reset")


def test_teams_cases_must_use_this_projects_database_and_mcp(
    docker: FakeDocker, monkeypatch: pytest.MonkeyPatch
) -> None:
    def settings(database: int, mcp: int, sync: int | None = None) -> None:
        values = Settings(
            database_url=f"postgresql+asyncpg://mhc:mhc@localhost:{database}/mhc",
            database_url_sync=f"postgresql://mhc:mhc@localhost:{sync}/mhc" if sync else None,
            mcp_base_url=f"http://localhost:{mcp}",
        )
        monkeypatch.setattr(run_evals, "get_settings", lambda: values)

    settings(15432, 18100, 15432)
    assert teams_refusal() is None
    for database, mcp, sync, name in (
        (5432, 18100, None, "DATABASE_URL "),
        (15432, 18100, 5432, "DATABASE_URL_SYNC"),
        (15432, 8100, None, "MCP_BASE_URL"),
    ):
        settings(database, mcp, sync)
        assert name in (teams_refusal() or "")
    docker.ports = {}  # nothing published: nothing to compare with
    assert teams_refusal() is None


def _web_case() -> str:
    return next(case.id for case in load_cases(run_evals.DEFAULT_GOLDEN) if case.channel == "web")


def _healthz(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Answer the runner's requests in memory; the list receives their URLs."""
    requests: list[str] = []
    client = httpx.AsyncClient

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(str(request.url))
        return httpx.Response(200, json={"status": "ok"})

    def fake(**kwargs: Any) -> httpx.AsyncClient:
        return client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(run_evals.httpx, "AsyncClient", fake)
    return requests


async def test_a_refused_url_stops_the_run_before_any_request_or_reset(
    docker: FakeDocker,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    requests = _healthz(monkeypatch)
    options = ["--only", _web_case(), "--reset", "--out-dir", str(tmp_path)]
    assert await run_evals.main(_parse([*options, "--base-url", "http://localhost:8000"])) == 2
    assert "--allow-other-stack" in capsys.readouterr().err
    assert requests == [] and run_evals.RESET_COMMAND not in docker.commands


async def test_a_failed_reset_stops_the_run(
    docker: FakeDocker,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    requests = _healthz(monkeypatch)
    options = ["--only", _web_case(), "--reset", "--out-dir", str(tmp_path)]
    assert await run_evals.main(_parse(options)) == 2
    assert "no case was run" in capsys.readouterr().err
    assert requests == ["http://127.0.0.1:18000/healthz"]
    assert docker.commands[-1] == run_evals.RESET_COMMAND


async def test_teams_settings_of_another_stack_stop_the_run(
    docker: FakeDocker,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    requests = _healthz(monkeypatch)
    values = Settings(database_url="postgresql+asyncpg://mhc:mhc@localhost:5432/mhc")
    monkeypatch.setattr(run_evals, "get_settings", lambda: values)
    case = next(case.id for case in load_cases(run_evals.DEFAULT_GOLDEN) if case.channel == "teams")
    assert await run_evals.main(_parse(["--only", case, "--reset", "--out-dir", str(tmp_path)])) == 2
    assert "DATABASE_URL" in capsys.readouterr().err
    assert requests == [] and run_evals.RESET_COMMAND not in docker.commands
