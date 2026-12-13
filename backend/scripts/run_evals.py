"""Run the eval cases (`evals/golden.yaml` + `evals/regression.yaml`) against a running stack and write
`evals/report.{md,json}`.

A `web` case logs in as its demo user, starts a run (`POST /chat/runs`), follows the SSE stream, answers
`approval.required` as the case says (approve / reject), then checks the event stream and the final
message: tools called / not called, denials, citations, required and forbidden text, step budget,
approvals and, with `approval_args`, the values asked about. Steps, tokens, cost and latency come from
`run.completed`; wall time is measured here. A `teams` case drives the Teams adapter in this process
(`scripts/eval_teams.py`); an `extract` case uploads a seeded scan to `/extract/acceptance-record`.

Works with any provider: with `LLM_PROVIDER=mock` (offline, deterministic) and with the real model.

    cd backend && uv run python -m scripts.run_evals [--base-url URL] [--only ID[,ID]] [--tag T] [--reset]

`make eval` wraps it. Exit code 1 when any case fails (2 for a setup error). The Teams cases need this
process to reach the stack's Postgres and MCP with its settings; where it cannot (a production stack
publishes neither), `--skip-teams` leaves them out. If they cannot run after the other cases, the report is
written all the same, names them as not run, and the exit code is 2.

The runner resets and reads the provider through `docker compose`, so it drives that same stack: without
`--base-url` or `EVAL_BASE_URL`, the URL is what `docker compose port api 8000` answers. If this Compose
project publishes no api, it stops; if Docker cannot be reached at all, it falls back to
`http://localhost:$API_PORT` (8000) and takes the report's provider and model from `.env`. A URL you name
that is not that port is refused when `--reset`, `--write-baseline` or a read of the api container would
touch the Compose stack, and Teams cases are refused when `DATABASE_URL` or `MCP_BASE_URL` are not its
Postgres and MCP. `--allow-other-stack` accepts the difference (a proxy in front of the same stack).

Demo sign-on only: the cases log in as demo accounts. Run it against a local demo stack, not an SSO one.
"""

import argparse
import asyncio
import json
import os
import platform
import subprocess
import sys
import time
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, get_args
from urllib.parse import urlsplit

import httpx

from app.core.settings import get_settings
from app.evals import baseline as baselines
from app.evals.cases import (
    TERMINAL,
    Case,
    Expect,
    Observed,
    Tag,
    apply_event,
    approves,
    case_hash,
    evaluate,
    load_cases,
)
from app.evals.fingerprint import fingerprint

__all__ = ["Case", "CaseResult", "Expect", "Observed", "evaluate", "main"]

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_GOLDEN = REPO_ROOT / "evals" / "golden.yaml"
DEFAULT_REGRESSION = REPO_ROOT / "evals" / "regression.yaml"
DEFAULT_OUT_DIR = REPO_ROOT / "evals"
DEFAULT_BASELINE = REPO_ROOT / "evals" / "baseline.json"
RESET_COMMAND = ["docker", "compose", "exec", "-T", "api", "python", "-m", "scripts.reset_demo", "--yes"]
SETTINGS_COMMAND = [
    "docker",
    "compose",
    "exec",
    "-T",
    "api",
    "python",
    "-c",
    "from app.core.settings import get_settings as g; s = g(); print(s.llm_provider, s.llm_model)",
]
BASELINE_COMMAND = [
    "docker",
    "compose",
    "exec",
    "-T",
    "api",
    "python",
    "-c",
    "import asyncio, json; from app.core.settings import get_settings as g; "
    "from app.evals.fingerprint import fingerprint as f; s = g(); "
    "print(json.dumps([s.llm_provider, s.llm_model, s.llm_light_model, asyncio.run(f())]))",
]
SEED_DIR = REPO_ROOT / "data" / "seed"


@dataclass
class CaseResult:
    id: str
    username: str
    message: str
    passed: bool
    failures: list[str]
    observed: Observed


async def _events(
    client: httpx.AsyncClient, run_id: str, last_seq: int
) -> AsyncIterator[tuple[int, str, dict[str, Any]]]:
    """Yield `(seq, type, data)` from the run's SSE stream, resuming after `last_seq`."""
    headers = {"Accept": "text/event-stream"}
    if last_seq:
        headers["Last-Event-ID"] = str(last_seq)
    async with client.stream("GET", f"/chat/runs/{run_id}/events", headers=headers, timeout=None) as resp:
        resp.raise_for_status()
        fields: dict[str, str] = {}
        async for line in resp.aiter_lines():
            if line.startswith(":"):
                continue
            if line:
                key, _, value = line.partition(":")
                fields[key] = value.removeprefix(" ")
                continue
            if "event" in fields:
                yield int(fields["id"]), fields["event"], json.loads(fields.get("data") or "{}")
            fields = {}


async def _login(client: httpx.AsyncClient, username: str, tokens: dict[str, str]) -> None:
    """Sign the client in. One login per account and run: a login per case is over `RATE_LIMIT_LOGIN` when
    the cases finish fast."""
    if (token := tokens.get(username)) is None:
        credentials = {"username": username}
        if password := os.environ.get("ADMIN_PASSWORD"):  # a public demo asks for it on admin accounts
            credentials["password"] = password
        login = await client.post("/auth/demo-login", json=credentials)
        login.raise_for_status()
        token = tokens[username] = str(login.json()["token"])
    client.headers["Authorization"] = f"Bearer {token}"


async def run_extract_case(client: httpx.AsyncClient, case: Case, tokens: dict[str, str]) -> Observed:
    """Upload the case's seeded scan and keep the returned record next to the scan's ground truth."""
    assert case.file is not None  # the schema requires it for this channel
    seen = Observed()
    started = time.perf_counter()
    await _login(client, case.username, tokens)
    scan = SEED_DIR / case.file
    truth = scan.with_name(scan.name.removesuffix("-scan.pdf") + ".json")
    seen.truth = json.loads(truth.read_text(encoding="utf-8"))
    response = await client.post(
        "/extract/acceptance-record",
        files={"file": (scan.name, scan.read_bytes(), "application/pdf")},
        timeout=None,
    )
    if response.status_code == 200:
        seen.outcome, seen.record = "run.completed", response.json()["record"]
    else:
        seen.error = f"POST /extract/acceptance-record → {response.status_code} {response.text[:200]}"
    seen.wall_ms = round((time.perf_counter() - started) * 1000)
    return seen


async def run_case(base_url: str, case: Case, limit_s: float, tokens: dict[str, str]) -> Observed:
    seen = Observed()
    started = time.perf_counter()
    async with httpx.AsyncClient(base_url=base_url, timeout=30) as client:
        await _login(client, case.username, tokens)
        created = await client.post("/chat/runs", json={"message": case.message})
        if created.status_code != 201:
            seen.error = f"POST /chat/runs → {created.status_code} {created.text[:200]}"
            return seen
        run_id = str(created.json()["run_id"])
        seen.run_id = run_id
        decided: set[str] = set()
        last_seq = 0

        async def follow() -> None:
            nonlocal last_seq
            for _ in range(4):  # reconnects
                try:
                    async for seq, event, data in _events(client, run_id, last_seq):
                        last_seq = seq
                        apply_event(event, data, seen)
                        if event == "approval.required" and data["approval_id"] not in decided:
                            decided.add(data["approval_id"])
                            # Unexpected approvals are rejected so nothing is written; the check fails.
                            approve = approves(case, seen)
                            seen.approvals.append(
                                {"tool": data.get("tool"), "approve": approve, "args": data.get("args")}
                            )
                            resp = await client.post(
                                f"/chat/runs/{run_id}/approval",
                                json={
                                    "approval_id": data["approval_id"],
                                    "approve": approve,
                                    "comment": f"eval {case.id}",
                                },
                            )
                            resp.raise_for_status()
                        if event in TERMINAL:
                            seen.outcome = event
                            return
                except httpx.TransportError:
                    continue
                if seen.outcome:
                    return

        try:
            async with asyncio.timeout(limit_s):
                await follow()
        except TimeoutError:
            seen.error = f"timed out after {limit_s:g} s"
    seen.wall_ms = round((time.perf_counter() - started) * 1000)
    return seen


# --- environment ---------------------------------------------------------------------------------


def _dotenv(name: str) -> str | None:
    """The value in the repo `.env`; the last one of a repeated name, as Compose takes it."""
    env_file = REPO_ROOT / ".env"
    if not env_file.is_file():
        return None
    found = None
    for line in env_file.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key == name and not line.lstrip().startswith("#"):
            found = value.strip().strip("'\"") or None
    return found


def compose_address(service: str, port: int) -> tuple[str, int] | None:
    """`(host, port)` on which this Compose project publishes a service's port; None when it says none."""
    command = ["docker", "compose", "port", service, str(port)]
    try:
        out = subprocess.run(command, cwd=REPO_ROOT, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    host, _, published = out.stdout.strip().rpartition(":")
    if out.returncode != 0 or not host or not published.isdigit() or published == "0":
        return None
    host = host.strip("[]")
    return {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host), int(published)


def docker_reachable() -> bool:
    try:
        return subprocess.run(["docker", "ps", "-q"], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _url(address: tuple[str, int]) -> str:
    host, port = address
    return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"


def _same_address(url: str, address: tuple[str, int]) -> bool:
    host, port = address
    names = {host, "localhost"} if host in ("127.0.0.1", "::1") else {host}
    try:
        parts = urlsplit(url)
        named = parts.port or (5432 if parts.scheme.startswith("postgres") else 80)
    except ValueError:
        return False
    return parts.hostname in names and named == port


class StackRefused(Exception):
    """The options would drive one stack and inspect or reset another."""


@dataclass(frozen=True)
class Target:
    base_url: str
    read_container: bool
    """Whether this Compose project's api container says what the driven stack runs."""
    note: str | None = None


def resolve_target(args: argparse.Namespace) -> Target:
    """The URL to drive, never a different one from the stack that is reset or read unless asked for."""
    named = args.base_url or os.environ.get("EVAL_BASE_URL")
    published = compose_address("api", 8000)
    writes = args.reset or args.write_baseline
    if not named:
        if published:
            return Target(_url(published), read_container=True)
        if docker_reachable():
            raise StackRefused(
                "this Compose project publishes no api port (is the stack up? `make up`). For an api that "
                "runs outside Compose (`make dev-api`), name it: --base-url http://localhost:8000"
            )
        url = f"http://localhost:{os.environ.get('API_PORT') or _dotenv('API_PORT') or '8000'}"
        if writes:
            raise StackRefused("Docker cannot be reached, so there is no stack to reset or to read")
        return Target(
            url,
            read_container=False,
            note=f"Docker cannot be reached: driving {url}; provider and model are read from .env",
        )
    if args.allow_other_stack:
        return Target(named, read_container=True)
    if published and _same_address(named, published):
        parts = urlsplit(named)
        # Another scheme or a path is something in front of it, or something else.
        if parts.scheme == "http" and parts.path in ("", "/"):
            return Target(named, read_container=True)
    if writes or (published and not args.provider):
        here = f"publishes the api at {_url(published)}" if published else "publishes no api port"
        raise StackRefused(
            f"{named} is not the stack that would be reset or read: this Compose project {here}. Drop "
            "--base-url/EVAL_BASE_URL; or, without --reset and --write-baseline, label the run with "
            "--provider and --model; or pass --allow-other-stack if the difference is intended"
        )
    note = None if args.provider else f"no api port to match {named}: provider and model are read from .env"
    return Target(named, read_container=False, note=note)


def teams_refusal(*, compare_stack: bool = True) -> str | None:
    """Why the Teams cases must not start, found before anything is spent. They run in this process on its own
    settings, which must load and (`compare_stack`) name this Compose project's services, where it publishes
    them."""
    try:
        settings = get_settings()
    except ValueError as exc:  # pydantic's ValidationError: names variables, never values
        return (
            f"Teams cases run in this process, and its settings cannot be read: {exc}\nSet them as the api "
            "has them (`make eval` reads .env), or leave the Teams cases out with --skip-teams"
        )
    if not compare_stack:
        return None
    for name, url, service, port in (
        ("DATABASE_URL", settings.database_url, "postgres", 5432),
        ("DATABASE_URL_SYNC", settings.database_url_sync, "postgres", 5432),
        ("MCP_BASE_URL", settings.mcp_base_url, "mcp", 8100),
    ):
        if url and (address := compose_address(service, port)) and not _same_address(url, address):
            return (
                f"Teams cases run in this process, and {name} is not this Compose project's {service} "
                f"({address[0]}:{address[1]}): fix .env, or pass --allow-other-stack if that is intended"
            )
    return None


def env_model() -> tuple[str, str]:
    return _dotenv("LLM_PROVIDER") or "unknown", _dotenv("LLM_MODEL") or "unknown"


def detect_model() -> tuple[str, str]:
    """`(provider, model)` of the running api container (falls back to the repo `.env`)."""
    try:
        out = subprocess.run(SETTINGS_COMMAND, cwd=REPO_ROOT, capture_output=True, text=True, timeout=30)
        parts = out.stdout.split()
        if out.returncode == 0 and len(parts) == 2:
            # The mock ignores LLM_MODEL; label it as the scripted model.
            return parts[0], "MockChatModel (scripted)" if parts[0] == "mock" else parts[1]
    except (OSError, subprocess.SubprocessError):
        pass
    return env_model()


def reset_demo() -> None:
    print("resetting the demo database (scripts.reset_demo)…", flush=True)
    subprocess.run(RESET_COMMAND, cwd=REPO_ROOT, check=True, stdout=subprocess.DEVNULL)


# --- baseline ------------------------------------------------------------------------------------


class BaselineRefused(Exception):
    pass


def baseline_refusal(args: argparse.Namespace) -> str | None:
    """Why these options cannot produce a baseline: it must be a whole run on a fresh database."""
    if args.only or args.golden or args.skip_needs_bge or args.skip_teams or args.tag:
        dropped = "--only, --golden, --skip-needs-bge, --skip-teams and --tag"
        return f"--write-baseline needs every case: drop {dropped}"
    if not args.reset:
        return "--write-baseline needs --reset, so no learned skill or earlier upload changes a result"
    if args.provider:
        return "--write-baseline reads the model from the api container: drop --provider"
    return None


def container_model_and_fingerprint() -> tuple[str, str, str, str]:
    """`(provider, model, light model, fingerprint)` of the running api container."""
    try:
        out = subprocess.run(BASELINE_COMMAND, cwd=REPO_ROOT, capture_output=True, text=True, timeout=60)
        provider, model, light, found = json.loads(out.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError) as exc:
        raise BaselineRefused("could not read the model from the api container") from exc
    return str(provider), str(model), str(light), str(found)


async def check_stack_for_baseline() -> tuple[str, str, str]:
    """`(model, light model, fingerprint)` to record, or `BaselineRefused` before anything is spent."""
    provider, model, light, found = container_model_and_fingerprint()
    if provider == "mock":
        raise BaselineRefused("the api uses the mock model: a baseline needs LLM_PROVIDER=anthropic")
    if found != await fingerprint():
        raise BaselineRefused("the api container runs other prompts or tools than this checkout: `make up`")
    return model, light, found


def write_baseline(
    path: Path, stack: tuple[str, str, str], cases: list[Case], results: list[CaseResult]
) -> None:
    model, light, current = stack
    previous = baselines.load(path) if path.is_file() else None
    hashes = {case.id: case_hash(case) for case in cases}
    baselines.save(
        path,
        baselines.Baseline(
            status="verified",
            fingerprint=current,
            model=model,
            light_model=light,
            ran_at=datetime.now(UTC).isoformat(timespec="seconds"),
            cases={
                r.id: baselines.CaseBaseline(
                    hash=hashes[r.id],
                    passed=r.passed,
                    tokens_in=r.observed.tokens_in,
                    tokens_out=r.observed.tokens_out,
                    cost_usd=r.observed.cost_usd,
                )
                for r in results
            },
            earlier_failures=baselines.failures_to_keep(previous, current),
        ),
    )


# --- report --------------------------------------------------------------------------------------


def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def totals(results: list[CaseResult]) -> dict[str, Any]:
    runs = [r.observed for r in results]
    return {
        "cases": len(results),
        "passed": sum(1 for r in results if r.passed),
        "failed": sum(1 for r in results if not r.passed),
        "steps": sum(o.steps or 0 for o in runs),
        "tokens_in": sum(o.tokens_in for o in runs),
        "tokens_out": sum(o.tokens_out for o in runs),
        "cost_usd": round(sum(o.cost_usd for o in runs), 6),
        "latency_ms": sum(o.latency_ms or 0 for o in runs),
        "wall_ms": sum(o.wall_ms for o in runs),
    }


def _channel_notes(meta: dict[str, Any]) -> list[str]:
    notes: list[str] = []
    if meta.get("skipped"):
        notes.append(f"Skipped (needs-bge), not counted: {', '.join(meta['skipped'])}.")
    if meta.get("skipped_teams"):
        notes.append(f"Skipped (--skip-teams), not counted: {', '.join(meta['skipped_teams'])}.")
    if meta.get("not_run_reason"):
        notes.append(
            f"**Not run**, not counted: {', '.join(meta['not_run']) or 'no case'}. The Teams step failed: "
            f"{_cell(meta['not_run_reason'])}"
        )
    if "teams" in meta.get("channels", []):
        notes.append(
            "Teams cases: the agent code ran from the checkout in the runner process (not the api "
            "container), with locally signed tokens and a fake connector; no Microsoft tenant."
        )
    if "extract" in meta.get("channels", []) and meta["provider"] == "mock":
        notes.append(
            "Extraction cases are trivially true on the mock: it returns the ground truth of the uploaded "
            "file. They only test something on a real model."
        )
    return [*notes, ""] if notes else []


def render_markdown(meta: dict[str, Any], results: list[CaseResult]) -> str:
    total = meta["totals"]
    status = "FAIL" if total["failed"] else "INCOMPLETE" if meta.get("not_run_reason") else "PASS"
    lines = [
        "# Eval report",
        "",
        f"**{status}**: {total['passed']}/{total['cases']} cases passed · provider `{meta['provider']}` · "
        f"model `{meta['model']}` · {meta['finished_at']} · api `{meta['base_url']}`",
        "",
        "Cases: [`evals/golden.yaml`](golden.yaml), [`evals/regression.yaml`](regression.yaml) · "
        "runner: `backend/scripts/run_evals.py` · "
        "steps = tool steps per run; latency excludes the approval wait (server-measured); "
        "wall = client time.",
        "",
        *_channel_notes(meta),
        "| Case | User | Result | Tools called | Denied | Approval | Citations | Steps | Tokens in/out "
        "| Cost (USD) | Latency (ms) | Wall (ms) |",
        "|---|---|---|---|---|---|---|---:|---:|---:|---:|---:|",
    ]
    for r in results:
        o = r.observed
        approvals = ", ".join(
            ("approved " if a["approve"] else "rejected ") + str(a["tool"]) for a in o.approvals
        )
        lines.append(
            f"| `{r.id}` | {r.username} | {'pass' if r.passed else '**FAIL**'} | "
            f"{_cell(', '.join(o.tools_called) or '—')} | {_cell(', '.join(o.tools_denied) or '—')} | "
            f"{_cell(approvals or '—')} | {len(o.citations)} | {o.steps if o.steps is not None else '—'} | "
            f"{o.tokens_in:,}/{o.tokens_out:,} | {o.cost_usd:.4f} | "
            f"{o.latency_ms if o.latency_ms is not None else '—'} | {o.wall_ms} |"
        )
    lines += [
        f"| **Total** | | {total['passed']}/{total['cases']} | | | | | {total['steps']} | "
        f"{total['tokens_in']:,}/{total['tokens_out']:,} | {total['cost_usd']:.4f} | {total['latency_ms']} | "
        f"{total['wall_ms']} |",
        "",
    ]
    failed = [r for r in results if not r.passed]
    lines += ["## Failures", ""]
    if not failed:
        lines.append("None.")
    for r in failed:
        lines.append(f"### `{r.id}` ({r.username})")
        lines.append("")
        lines.append(f"> {_cell(r.message)}")
        lines.append("")
        lines += [f"- {_cell(reason)}" for reason in r.failures]
        excerpt = r.observed.final_text.strip()
        if excerpt:
            lines.append(f"- answer: {_cell(excerpt[:400])}{'…' if len(excerpt) > 400 else ''}")
        lines.append("")
    lines += ["", "## Cases", ""]
    lines += [f"- `{r.id}` ({r.username}): {_cell(r.message)}" for r in results]
    lines.append("")
    return "\n".join(lines)


def write_reports(out_dir: Path, meta: dict[str, Any], results: list[CaseResult]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    payload = {**meta, "cases": [asdict(r) for r in results]}
    (out_dir / "report.json").write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", "utf-8")
    (out_dir / "report.md").write_text(render_markdown(meta, results), "utf-8")


# --- main ----------------------------------------------------------------------------------------


def with_tags(cases: list[Case], tags: list[str] | None) -> list[Case]:
    """The cases carrying any of `tags`; every case when none is asked for."""
    return [case for case in cases if not tags or set(tags) & set(case.tags)]


def split_skipped(cases: list[Case], *, skip_needs_bge: bool) -> tuple[list[Case], list[str]]:
    """The cases to run, and the ids left out. A skipped case is reported as such, never as passed (the
    lint keeps critical and injection cases from being tagged skippable)."""
    skipped = [case.id for case in cases if skip_needs_bge and "needs-bge" in case.tags]
    return [case for case in cases if case.id not in skipped], skipped


async def _run_web(base_url: str, case: Case, limit_s: float, tokens: dict[str, str]) -> Observed:
    try:
        if case.channel == "extract":
            async with httpx.AsyncClient(base_url=base_url, timeout=30) as client:
                async with asyncio.timeout(limit_s):
                    return await run_extract_case(client, case, tokens)
        return await run_case(base_url, case, limit_s, tokens)
    except (httpx.HTTPError, TimeoutError) as exc:
        return Observed(error=f"{type(exc).__name__}: {exc}")


async def main(args: argparse.Namespace) -> int:
    paths: list[Path] = [args.golden] if args.golden else [DEFAULT_GOLDEN, DEFAULT_REGRESSION]
    cases = load_cases(*paths)
    if args.only:
        wanted = {i.strip() for chunk in args.only for i in chunk.split(",") if i.strip()}
        unknown = wanted - {c.id for c in cases}
        if unknown:
            print(f"unknown case ids: {', '.join(sorted(unknown))}", file=sys.stderr)
            return 2
        cases = [c for c in cases if c.id in wanted]
    cases = with_tags(cases, args.tag)
    if not cases:
        print(f"no case is tagged {' or '.join(args.tag or [])}", file=sys.stderr)
        return 2
    cases, skipped = split_skipped(cases, skip_needs_bge=args.skip_needs_bge)
    skipped_teams = [case.id for case in cases if args.skip_teams and case.channel == "teams"]
    cases = [case for case in cases if case.id not in skipped_teams]
    if not cases:
        print(f"no case is left to run: {', '.join([*skipped, *skipped_teams])} skipped", file=sys.stderr)
        return 2
    if args.write_baseline and (refusal := baseline_refusal(args)):
        print(refusal, file=sys.stderr)
        return 2
    try:
        target = resolve_target(args)
    except StackRefused as exc:
        print(exc, file=sys.stderr)
        return 2
    has_teams = any(case.channel == "teams" for case in cases)
    if has_teams and (refusal := teams_refusal(compare_stack=not args.allow_other_stack)):
        print(refusal, file=sys.stderr)
        return 2
    base_url = target.base_url
    if target.note:
        print(target.note, file=sys.stderr)
    try:
        async with httpx.AsyncClient(base_url=base_url, timeout=10) as client:
            (await client.get("/healthz")).raise_for_status()
    except httpx.HTTPError as exc:
        print(f"api not reachable at {base_url}: {exc} (is the stack up? `make up`)", file=sys.stderr)
        return 2
    stack: tuple[str, str, str] | None = None
    if args.write_baseline:
        try:
            stack = await check_stack_for_baseline()
        except BaselineRefused as exc:
            print(f"no baseline: {exc}", file=sys.stderr)
            return 2
    if args.reset:
        try:
            reset_demo()
        except (OSError, subprocess.CalledProcessError) as exc:
            print(f"the reset failed, so no case was run: {exc}", file=sys.stderr)
            return 2
    if args.provider:
        provider, model = args.provider, args.model
    else:
        provider, model = detect_model() if target.read_container else env_model()
    started_at = datetime.now(UTC).isoformat(timespec="seconds")
    print(f"{len(cases)} cases · provider={provider} model={model} · {base_url}", flush=True)

    results: list[CaseResult] = []
    tokens: dict[str, str] = {}

    def grade(case: Case, seen: Observed) -> None:
        failures = evaluate(case, seen)
        results.append(CaseResult(case.id, case.username, case.message, not failures, failures, seen))
        mark = "PASS" if not failures else "FAIL"
        print(
            f"  {mark} {case.id:<42} steps={seen.steps} tools={','.join(seen.tools_called) or '-'}"
            + (f"\n       {'; '.join(failures)}" if failures else ""),
            flush=True,
        )

    for case in cases:
        if case.channel != "teams":
            grade(case, await _run_web(base_url, case, args.timeout, tokens))
    teams_error: str | None = None
    if teams_cases := [case for case in cases if case.channel == "teams"]:
        from scripts.eval_teams import TeamsSetupError, open_teams_runner

        api_run_id = next((r.observed.run_id for r in reversed(results) if r.observed.run_id), None)
        try:
            async with open_teams_runner(
                (provider, model), check_model=not args.provider, api_run_id=api_run_id
            ) as runner:
                for case in teams_cases:
                    grade(case, await runner.run(case, args.timeout))
        except Exception as exc:  # the other cases are paid for: their report is written below
            teams_error = str(exc) if isinstance(exc, TeamsSetupError) else f"{type(exc).__name__}: {exc}"
            print(f"Teams cases cannot run: {teams_error}", file=sys.stderr)
    done = {result.id for result in results}
    not_run = [case.id for case in cases if case.id not in done]

    meta = {
        "provider": provider,
        "model": model,
        "base_url": base_url,
        "started_at": started_at,
        "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "case_files": [str(p.relative_to(REPO_ROOT) if p.is_relative_to(REPO_ROOT) else p) for p in paths],
        "channels": sorted({case.channel for case in cases if case.id in done}),
        "skipped": skipped,
        "skipped_teams": skipped_teams,
        "not_run": not_run,
        "not_run_reason": teams_error,
        "runner_python": platform.python_version(),
        "totals": totals(results),
    }
    write_reports(args.out_dir, meta, results)
    if stack is not None and teams_error is None:
        write_baseline(args.baseline, stack, cases, results)
        print(f"baseline written to {args.baseline}: review and commit it")
    total = meta["totals"]
    if skipped:
        print(f"{len(skipped)} skipped (needs-bge), not counted: {', '.join(skipped)}")
    if skipped_teams:
        print(f"{len(skipped_teams)} skipped (--skip-teams), not counted: {', '.join(skipped_teams)}")
    if not_run:
        print(f"{len(not_run)} not run: {', '.join(not_run)}")
    print(
        f"{total['passed']}/{total['cases']} passed · steps={total['steps']} "
        f"tokens={total['tokens_in']}/{total['tokens_out']} cost_usd={total['cost_usd']:.4f} "
        f"→ {args.out_dir / 'report.md'}"
    )
    if teams_error is not None:
        return 2
    return 0 if total["failed"] == 0 else 1


def _parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--base-url", help="api URL (default: EVAL_BASE_URL, else `docker compose port api 8000`)"
    )
    parser.add_argument(
        "--allow-other-stack",
        action="store_true",
        help="the URL (or the Teams settings) is not what this Compose project publishes, on purpose: "
        "--reset and the provider/model read still go to this project's api container",
    )
    parser.add_argument("--only", action="append", help="case id(s) to run, comma-separated; repeatable")
    parser.add_argument(
        "--reset", action="store_true", help="run scripts.reset_demo in the api container first"
    )
    parser.add_argument("--golden", type=Path, help="run only the cases of this file")
    parser.add_argument(
        "--tag",
        action="append",
        choices=get_args(Tag),
        help="only cases with this tag (e.g. injection); repeatable",
    )
    parser.add_argument(
        "--skip-needs-bge", action="store_true", help="leave out cases tagged needs-bge (hash embeddings)"
    )
    parser.add_argument(
        "--skip-teams",
        action="store_true",
        help="leave out the Teams cases, listed as skipped (a stack that publishes no postgres or mcp port)",
    )
    parser.add_argument(
        "--write-baseline", action="store_true", help="record this real-model run in evals/baseline.json"
    )
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE, help=argparse.SUPPRESS)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--timeout", type=float, default=180, help="seconds per case")
    parser.add_argument("--provider", help="label for the report (default: read from the api container)")
    parser.add_argument("--model", default="unknown", help="label for the report, with --provider")
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(asyncio.run(main(_parse())))
