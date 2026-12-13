"""Fail when `evals/baseline.json` no longer describes the code (a CI step; offline, no model call).

    python -m scripts.check_baseline
    python -m scripts.check_baseline --accept-unverified "why this merges without a real-model run"

Exit 0 when it matches (with a warning while the status is `unverified`), 1 otherwise.
"""

import argparse
import sys
from pathlib import Path

from app.evals import baseline as baselines
from app.evals.cases import load_cases
from app.evals.fingerprint import current as current_fingerprint
from scripts.run_evals import DEFAULT_BASELINE, DEFAULT_GOLDEN, DEFAULT_REGRESSION


def accept_unverified(path: Path, reason: str, current: str) -> None:
    previous = baselines.load(path) if path.is_file() else None
    baselines.save(
        path,
        baselines.Baseline(
            status="unverified",
            reason=reason,
            fingerprint=current,
            earlier_failures=baselines.failures_to_keep(previous, current),
        ),
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE)
    parser.add_argument("--accept-unverified", metavar="REASON", help="record the current code as unverified")
    args = parser.parse_args(argv)
    current = current_fingerprint()
    if args.accept_unverified is not None:
        if len(args.accept_unverified.strip()) < 10:
            print("give a real reason", file=sys.stderr)
            return 1
        accept_unverified(args.baseline, args.accept_unverified.strip(), current)
        print(f"{args.baseline}: recorded as unverified")
        return 0
    cases = load_cases(DEFAULT_GOLDEN, DEFAULT_REGRESSION)
    errors, warnings = baselines.check(baselines.load(args.baseline), cases, current)
    for warning in warnings:
        print(f"::warning::{warning}")  # shown on the pull request by GitHub Actions
    for error in errors:
        print(f"::error::{error}")
    if not errors:
        print("baseline matches the code")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
