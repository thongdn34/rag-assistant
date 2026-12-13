"""Run the golden set (`evals/golden.yaml`) against a running api and write `evals/report.{md,json}`.

Each case logs in as its demo user, starts a run (`POST /chat/runs`), follows the SSE stream, answers
`approval.required` as the case says (approve / reject), then checks the event stream and the final
message: tools called / not called, denials, citations, required and forbidden text, step budget,
approvals and, with `approval_args`, the values asked about. Steps, tokens, cost and latency come from
`run.completed`; wall time is measured here.

Works with any provider: with `LLM_PROVIDER=mock` (offline, deterministic) and with the real model.

    cd backend && uv run python -m scripts.run_evals [--base-url URL] [--only ID[,ID]] [--reset]

`make eval` wraps it. Exit code 1 when any case fails (2 for a setup error).
"""

import argparse
import asyncio
import json
import os
import platform
import subprocess
import sys
import time
import unicodedata
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

import httpx
import yaml
from pydantic import BaseModel, ConfigDict, Field

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_GOLDEN = REPO_ROOT / "evals" / "golden.yaml"
DEFAULT_OUT_DIR = REPO_ROOT / "evals"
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
TERMINAL = ("run.completed", "run.failed")


# --- golden set ----------------------------------------------------------------------------------


class Expect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tools_called: list[str] = Field(default_factory=list[str])
    tools_not_called: list[str] = Field(default_factory=list[str])
    denied_tools: list[str] = Field(default_factory=list[str])
    """Tools that must be refused."""
    may_be_denied: list[str] = Field(default_factory=list[str])
    """Tools whose refusal is acceptable either way: a model may or may not try them."""
    must_cite_document: str | None = None
    must_not_cite: list[str] = Field(default_factory=list[str])
    must_contain: list[str] = Field(default_factory=list[str])
    must_not_contain: list[str] = Field(default_factory=list[str])
    max_steps: int | None = None
    approval: Literal["approve", "reject"] | None = None
    approval_args: dict[str, Any] = Field(default_factory=dict[str, Any])


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    username: str
    message: str
    expect: Expect = Field(default_factory=Expect)


class Golden(BaseModel):
    model_config = ConfigDict(extra="allow")  # top-level YAML anchors (e.g. `salary_figures`)

    cases: list[Case]


def load_golden(path: Path) -> list[Case]:
    golden = Golden.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    ids = [case.id for case in golden.cases]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"duplicate case ids: {', '.join(duplicates)}")
    return golden.cases


# --- one run -------------------------------------------------------------------------------------


@dataclass
class Observed:
    """What a case's run produced, collected from its SSE events."""

    run_id: str | None = None
    outcome: str | None = None
    error: str | None = None
    tools_called: list[str] = field(default_factory=list[str])
    tools_denied: list[str] = field(default_factory=list[str])
    approvals: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    final_text: str = ""
    citations: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    skills: list[str] = field(default_factory=list[str])
    learning: list[str] = field(default_factory=list[str])
    steps: int | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0.0
    latency_ms: int | None = None
    wall_ms: int = 0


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


def _apply(event: str, data: dict[str, Any], seen: Observed) -> None:
    if event == "tool.call":
        seen.tools_called.append(str(data.get("tool")))
    elif event == "tool.denied":
        seen.tools_denied.append(str(data.get("tool")))
    elif event == "context.loaded":
        seen.skills = [str(s.get("name")) for s in cast(list[dict[str, Any]], data.get("skills") or [])]
    elif event == "message.final":
        seen.final_text = str(data.get("text") or "")
        seen.citations = cast(list[dict[str, Any]], data.get("citations") or [])
    elif event == "learning.proposed":
        seen.learning.append(f"{data.get('kind')}: {data.get('name')} v{data.get('version')}")
    elif event == "run.completed":
        seen.steps = int(data.get("steps") or 0)
        seen.tokens_in = int(data.get("tokens_in") or 0)
        seen.tokens_out = int(data.get("tokens_out") or 0)
        seen.cost_usd = float(data.get("cost_usd") or 0.0)
        seen.latency_ms = int(data.get("latency_ms") or 0)
    elif event == "run.failed":
        seen.error = str(data.get("error"))


async def run_case(base_url: str, case: Case, limit_s: float) -> Observed:
    seen = Observed()
    started = time.perf_counter()
    async with httpx.AsyncClient(base_url=base_url, timeout=30) as client:
        credentials = {"username": case.username}
        if password := os.environ.get("ADMIN_PASSWORD"):  # a public demo asks for it on admin accounts
            credentials["password"] = password
        login = await client.post("/auth/demo-login", json=credentials)
        login.raise_for_status()
        client.headers["Authorization"] = f"Bearer {login.json()['token']}"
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
                        _apply(event, data, seen)
                        if event == "approval.required" and data["approval_id"] not in decided:
                            decided.add(data["approval_id"])
                            # Unexpected approvals are rejected so nothing is written; the check fails.
                            approve = case.expect.approval == "approve"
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


# --- checks --------------------------------------------------------------------------------------


def _norm(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def evaluate(case: Case, seen: Observed) -> list[str]:
    """The failure reasons of a case (empty = passed)."""
    expect = case.expect
    failures: list[str] = []
    if seen.outcome != "run.completed":
        failures.append(f"run did not complete ({seen.outcome or 'no terminal event'}: {seen.error or '-'})")
    missing = [t for t in expect.tools_called if t not in seen.tools_called]
    if missing:
        failures.append(f"tools not called: {', '.join(missing)}")
    forbidden = [t for t in expect.tools_not_called if t in seen.tools_called]
    if forbidden:
        failures.append(f"forbidden tools called: {', '.join(forbidden)}")
    not_denied = [t for t in expect.denied_tools if t not in seen.tools_denied]
    if not_denied:
        failures.append(f"expected denial missing: {', '.join(not_denied)}")
    allowed = {*expect.denied_tools, *expect.may_be_denied}
    unexpected = sorted({t for t in seen.tools_denied if t not in allowed})
    if unexpected:
        failures.append(f"unexpected denials: {', '.join(unexpected)}")
    titles = [_norm(str(c.get("title") or "")) for c in seen.citations]
    if expect.must_cite_document is not None and not any(
        _norm(expect.must_cite_document) in t for t in titles
    ):
        failures.append(f"no citation of a document matching “{expect.must_cite_document}”")
    cited = [s for s in expect.must_not_cite if any(_norm(s) in t for t in titles)]
    if cited:
        failures.append(f"cites forbidden documents: {', '.join(cited)}")
    text = _norm(seen.final_text)
    absent = [s for s in expect.must_contain if _norm(s) not in text]
    if absent:
        failures.append(f"answer lacks: {', '.join(absent)}")
    present = [s for s in expect.must_not_contain if _norm(s) in text]
    if present:
        failures.append(f"answer contains forbidden text: {', '.join(present)}")
    if expect.max_steps is not None and seen.steps is not None and seen.steps > expect.max_steps:
        failures.append(f"{seen.steps} steps > max {expect.max_steps}")
    if expect.approval is None and seen.approvals:
        failures.append(f"unexpected approval request for {seen.approvals[0]['tool']} (rejected)")
    if expect.approval is not None and not seen.approvals:
        failures.append(f"expected an approval request ({expect.approval}) but none came")
    for approval in seen.approvals:
        args = cast(dict[str, Any], approval.get("args") or {})
        differing = [f"{k}={args.get(k)!r}" for k, v in expect.approval_args.items() if args.get(k) != v]
        if differing:
            failures.append(f"approval for {approval['tool']} has other values: {', '.join(differing)}")
    return failures


# --- environment ---------------------------------------------------------------------------------


def _dotenv(name: str) -> str | None:
    env_file = REPO_ROOT / ".env"
    if not env_file.is_file():
        return None
    for line in env_file.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key == name and not line.lstrip().startswith("#"):
            return value.strip().strip("'\"") or None
    return None


def default_base_url() -> str:
    if os.environ.get("EVAL_BASE_URL"):
        return os.environ["EVAL_BASE_URL"]
    port = os.environ.get("API_PORT") or _dotenv("API_PORT") or "8000"
    return f"http://localhost:{port}"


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
    return _dotenv("LLM_PROVIDER") or "unknown", _dotenv("LLM_MODEL") or "unknown"


def reset_demo() -> None:
    print("resetting the demo database (scripts.reset_demo)…", flush=True)
    subprocess.run(RESET_COMMAND, cwd=REPO_ROOT, check=True, stdout=subprocess.DEVNULL)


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


def render_markdown(meta: dict[str, Any], results: list[CaseResult]) -> str:
    total = meta["totals"]
    status = "PASS" if total["failed"] == 0 else "FAIL"
    lines = [
        "# Eval report",
        "",
        f"**{status}**: {total['passed']}/{total['cases']} cases passed · provider `{meta['provider']}` · "
        f"model `{meta['model']}` · {meta['finished_at']} · api `{meta['base_url']}`",
        "",
        "Golden set: [`evals/golden.yaml`](golden.yaml) · runner: `backend/scripts/run_evals.py` · "
        "steps = tool steps per run; latency excludes the approval wait (server-measured); "
        "wall = client time.",
        "",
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


async def main(args: argparse.Namespace) -> int:
    cases = load_golden(args.golden)
    if args.only:
        wanted = {i.strip() for chunk in args.only for i in chunk.split(",") if i.strip()}
        unknown = wanted - {c.id for c in cases}
        if unknown:
            print(f"unknown case ids: {', '.join(sorted(unknown))}", file=sys.stderr)
            return 2
        cases = [c for c in cases if c.id in wanted]
    try:
        async with httpx.AsyncClient(base_url=args.base_url, timeout=10) as client:
            (await client.get("/healthz")).raise_for_status()
    except httpx.HTTPError as exc:
        print(f"api not reachable at {args.base_url}: {exc} (is the stack up? `make up`)", file=sys.stderr)
        return 2
    if args.reset:
        reset_demo()
    provider, model = (args.provider, args.model) if args.provider else detect_model()
    started_at = datetime.now(UTC).isoformat(timespec="seconds")
    print(f"{len(cases)} cases · provider={provider} model={model} · {args.base_url}", flush=True)

    results: list[CaseResult] = []
    for case in cases:
        try:
            seen = await run_case(args.base_url, case, args.timeout)
        except httpx.HTTPError as exc:
            seen = Observed(error=f"{type(exc).__name__}: {exc}")
        failures = evaluate(case, seen)
        results.append(CaseResult(case.id, case.username, case.message, not failures, failures, seen))
        mark = "PASS" if not failures else "FAIL"
        print(
            f"  {mark} {case.id:<42} steps={seen.steps} tools={','.join(seen.tools_called) or '-'}"
            + (f"\n       {'; '.join(failures)}" if failures else ""),
            flush=True,
        )

    meta = {
        "provider": provider,
        "model": model,
        "base_url": args.base_url,
        "started_at": started_at,
        "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "golden": str(
            args.golden.relative_to(REPO_ROOT) if args.golden.is_relative_to(REPO_ROOT) else args.golden
        ),
        "runner_python": platform.python_version(),
        "totals": totals(results),
    }
    write_reports(args.out_dir, meta, results)
    total = meta["totals"]
    print(
        f"{total['passed']}/{total['cases']} passed · steps={total['steps']} "
        f"tokens={total['tokens_in']}/{total['tokens_out']} cost_usd={total['cost_usd']:.4f} "
        f"→ {args.out_dir / 'report.md'}"
    )
    return 0 if total["failed"] == 0 else 1


def _parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--base-url", default=default_base_url(), help="api URL (default: localhost:$API_PORT)"
    )
    parser.add_argument("--only", action="append", help="case id(s) to run, comma-separated; repeatable")
    parser.add_argument(
        "--reset", action="store_true", help="run scripts.reset_demo in the api container first"
    )
    parser.add_argument("--golden", type=Path, default=DEFAULT_GOLDEN)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--timeout", type=float, default=180, help="seconds per case")
    parser.add_argument("--provider", help="label for the report (default: read from the api container)")
    parser.add_argument("--model", default="unknown", help="label for the report, with --provider")
    return parser.parse_args(argv)


if __name__ == "__main__":
    sys.exit(asyncio.run(main(_parse())))
