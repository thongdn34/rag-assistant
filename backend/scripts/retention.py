"""Delete data older than the RETENTION_* periods (SPEC §13, deploy/README.md "Retention").

    python -m scripts.retention          # dry run: what would be deleted
    python -m scripts.retention --yes    # delete it

Every period is 0 (keep) unless set; expired sign-on sessions are removed by every `--yes` run.
`deploy/nightly.sh` runs it after a successful backup. Exit code 1: it failed, and nothing was deleted from
the database.
"""

import argparse
import asyncio
import sys

from app.core.db import dispose_engine, get_sessionmaker
from app.core.settings import get_settings
from app.operations.retention import Periods, apply_retention, summary


async def run(delete_data: bool) -> None:
    settings = get_settings()
    periods = Periods.from_settings(settings)
    try:
        async with get_sessionmaker()() as session:
            counts = await apply_retention(
                session, periods, data_dir=settings.data_dir, delete_data=delete_data
            )
    finally:
        await dispose_engine()
    print(f"periods in days: {periods.describe()}")
    print(f"{'deleted' if delete_data else 'would delete (dry run, --yes deletes)'}: {summary(counts)}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--yes", action="store_true", help="delete (without it nothing changes)")
    args = parser.parse_args(argv)
    try:
        asyncio.run(run(args.yes))
    except Exception as exc:  # the message of a database error can quote a row
        print(f"retention failed: {type(exc).__name__}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
