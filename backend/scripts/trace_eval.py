"""Check the runs of a window and write a report that holds no text (deploy/README.md, "Trace report").

    python -m scripts.trace_eval report [--since 26h] [--out DIR] [--per-stratum 3]

It runs the invariants of `app/evals/checks.py`, counts a few rates and picks a few runs for a person to look
at (`app/evals/sampling.py`, shapes only), and writes `trace-<UTC time>.json` to `DATA_DIR/evals` (kept by the
nightly reset). Its own reports older than 90 days are deleted. No model is called.

Exit code 0: nothing found. 1: a check failed. 2: the report could not be made. `deploy/nightly.sh` runs it
before the backup and the reset, which deletes the runs it reads.
"""

import argparse
import asyncio
import json
import re
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import dispose_engine, get_sessionmaker
from app.core.settings import get_settings
from app.evals.checks import Window, run_checks, runs_in
from app.evals.sampling import PER_STRATUM, sample
from app.models import Feedback, Run, RunEvent, RunStep

KEEP_DAYS = 90
_REPORT_NAME = re.compile(r"trace-(\d{8}T\d{6}Z)\.json")
_STAMP = "%Y%m%dT%H%M%SZ"


def parse_since(value: str) -> timedelta:
    found = re.fullmatch(r"([1-9]\d{0,4})([hd])", value)
    if not found:
        raise argparse.ArgumentTypeError("use hours or days, e.g. 26h or 7d")
    amount, unit = int(found.group(1)), found.group(2)
    return timedelta(hours=amount) if unit == "h" else timedelta(days=amount)


async def rates(session: AsyncSession, window: Window) -> dict[str, float]:
    """Descriptive numbers, not pass/fail."""
    in_window = runs_in(window)

    async def count(statement: Any) -> int:
        return int(await session.scalar(statement) or 0)

    def runs_where(*conditions: Any) -> Any:
        return select(func.count()).select_from(Run).where(Run.id.in_(in_window), *conditions)

    total = await count(runs_where())
    down = await count(
        select(func.count(Feedback.run_id.distinct())).where(
            Feedback.run_id.in_(in_window), Feedback.rating == "down"
        )
    )
    denied = await count(
        select(func.count(RunEvent.run_id.distinct())).where(
            RunEvent.run_id.in_(in_window), RunEvent.type == "tool.denied"
        )
    )
    repaired = await count(
        select(func.count(RunStep.run_id.distinct())).where(
            RunStep.run_id.in_(in_window), RunStep.kind == "verify", RunStep.result_summary.like("%; repair")
        )
    )
    averages = (
        await session.execute(
            select(func.avg(Run.steps), func.avg(Run.tokens_in + Run.tokens_out)).where(Run.id.in_(in_window))
        )
    ).one()
    return {
        "runs": total,
        "failed": await count(runs_where(Run.status == "failed")),
        "denied_budget": await count(runs_where(Run.status == "denied")),
        "with_tool_denied": denied,
        "thumbs_down": down,
        "citation_repaired": repaired,
        "avg_steps": round(float(averages[0] or 0), 2),
        "avg_tokens": round(float(averages[1] or 0)),
    }


async def build_report(
    session: AsyncSession, window: Window, *, per_stratum: int = PER_STRATUM
) -> dict[str, Any]:
    """Ids, counts, dates and values from fixed lists only."""
    checks = await run_checks(session, window)
    shapes = await sample(session, window, checks.violating_runs, per_stratum=per_stratum)

    def ids(run_ids: list[uuid.UUID]) -> list[str]:
        return [str(run_id) for run_id in run_ids]

    return {
        "since": window.since.isoformat(timespec="seconds"),
        "until": window.until.isoformat(timespec="seconds"),
        "violations": {name: ids(found) for name, found in checks.violations.items()},
        "for_review": {"cites_a_deleted_document": ids(checks.deleted_citations)},
        "rates": await rates(session, window),
        "samples": [shape.model_dump(mode="json") for shape in shapes],
    }


def prune(folder: Path, now: datetime, keep_days: int = KEEP_DAYS) -> int:
    """Delete this script's reports older than `keep_days` (by the time in their name); returns how many."""
    removed = 0
    for path in folder.iterdir():
        found = _REPORT_NAME.fullmatch(path.name)
        if not found:
            continue
        written = datetime.strptime(found.group(1), _STAMP).replace(tzinfo=UTC)
        if now - written > timedelta(days=keep_days):
            path.unlink()
            removed += 1
    return removed


def write_report(out: Path, data: dict[str, Any], now: datetime) -> Path:
    """Write today's report and drop the expired ones."""
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"trace-{now.strftime(_STAMP)}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", "utf-8")
    prune(out, now)
    return path


async def report(out: Path, since: timedelta, per_stratum: int) -> int:
    try:
        async with get_sessionmaker()() as session:
            # The database's clock stamps the rows, so it also bounds the window.
            now: datetime = await session.scalar(select(func.clock_timestamp()))  # pyright: ignore[reportAssignmentType]
            now = now.astimezone(UTC)
            data = await build_report(session, Window(now - since, now), per_stratum=per_stratum)
    finally:
        await dispose_engine()
    path = await asyncio.to_thread(write_report, out, data, now)
    found = {name: run_ids for name, run_ids in data["violations"].items() if run_ids}
    print(f"trace report: {data['rates']['runs']} runs, {len(data['samples'])} sampled → {path}")
    for name, run_ids in found.items():
        print(f"violation {name}: {', '.join(run_ids)}", file=sys.stderr)
    return 1 if found else 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("report", help="check a window of runs and write the report")
    make.add_argument(
        "--since", type=parse_since, default=timedelta(hours=26), help="e.g. 26h (default) or 7d"
    )
    make.add_argument("--out", type=Path, help="folder (default: DATA_DIR/evals)")
    make.add_argument("--per-stratum", type=int, default=PER_STRATUM, help="runs sampled of each kind")
    args = parser.parse_args(argv)
    try:
        out = args.out or get_settings().data_dir / "evals"
        code = asyncio.run(report(out, args.since, args.per_stratum))
    except Exception as exc:  # the message of a database error can quote a row
        print(f"trace report failed: {type(exc).__name__}", file=sys.stderr)
        code = 2
    sys.exit(code)


if __name__ == "__main__":
    main()
