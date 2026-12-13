"""The quarterly access review and audit check, as Markdown on stdout (SPEC §13, deploy/README.md).

    python -m scripts.quarterly_review --quarter 2027-Q1 [--sample 25] > reviews/2027-Q1.md

It reads the database and changes nothing; no model is called. The report holds names: keep it out of git.
The sign-off stays blank for the person who reads it. Exit code 0: the checks passed (read the flags and the
coverage all the same). 1: a write ran without its approval, or a tool its role may not use. 2: no report.
"""

import argparse
import asyncio
import sys

from app.core.db import dispose_engine, get_sessionmaker
from app.core.settings import get_settings
from app.operations.review import SAMPLE_SIZE, Review, build_review, quarter_window


async def review(quarter: str, sample_size: int) -> Review:
    try:
        async with get_sessionmaker()() as session:
            return await build_review(session, quarter, settings=get_settings(), sample_size=sample_size)
    finally:
        await dispose_engine()


def _quarter(value: str) -> str:
    try:
        quarter_window(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc
    return value


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--quarter", type=_quarter, required=True, help="e.g. 2027-Q1")
    parser.add_argument("--sample", type=int, default=SAMPLE_SIZE, help="audit rows to draw")
    args = parser.parse_args(argv)
    if args.sample < 0:
        parser.error("--sample cannot be negative")
    try:
        found = asyncio.run(review(args.quarter, args.sample))
    except Exception as exc:  # the message of a database error can quote a row
        print(f"no review: {type(exc).__name__}", file=sys.stderr)
        sys.exit(2)
    print(found.markdown)
    for name, run_ids in found.violations.items():
        print(f"violation: {name}: {len(run_ids)} run(s)", file=sys.stderr)
    sys.exit(1 if found.violations else 0)


if __name__ == "__main__":
    main()
