"""The operator's switch for accounts (SPEC §7). Command line only: there is no admin page or API for it.

    python -m scripts.manage_users list
    python -m scripts.manage_users disable <username>   # refused from the next request; ends web sessions
    python -m scripts.manage_users enable <username>    # SSO: then the person signs in again on the web
    python -m scripts.manage_users revoke <username>    # SSO: ends web sessions and what Teams relies on
    python -m scripts.manage_users revoke --all         # after a suspected leak: everybody signs in again

`disable` is the immediate switch for a leaver; disable the account in the directory too. `revoke` affects
SSO users only until they sign in again; demo sign-on tokens are not sessions and are ended by `disable`.
Run it in the api container: `docker compose … exec api python -m scripts.manage_users list`. Every change is
audited as `admin_action`.
"""

import argparse
import asyncio
import sys
from datetime import UTC, datetime

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import record
from app.auth.sessions import delete_user_sessions
from app.core.db import dispose_engine, get_sessionmaker
from app.models import AuthSession, User


class UnknownUser(Exception):
    pass


async def _user(session: AsyncSession, username: str) -> User:
    user = await session.scalar(select(User).where(User.username == username.strip().lower()))
    if user is None:
        raise UnknownUser(username)
    return user


async def _audit(session: AsyncSession, detail: str) -> None:
    await record(session, source="api", ctx=None, event="admin_action", detail=detail)


async def disable(session: AsyncSession, username: str) -> None:
    user = await _user(session, username)
    user.disabled_at = user.disabled_at or datetime.now(UTC)
    # Also what Teams relies on, so that `enable` alone gives nothing back.
    user.directory_synced_at = None
    await delete_user_sessions(session, user.id)
    await _audit(session, f"manage_users.disable user_id={user.id} username={user.username}")
    await session.commit()


async def enable(session: AsyncSession, username: str) -> None:
    user = await _user(session, username)
    user.disabled_at = None
    await _audit(session, f"manage_users.enable user_id={user.id} username={user.username}")
    await session.commit()


async def revoke(session: AsyncSession, username: str) -> None:
    """End the user's sessions and the directory data a later action would rely on."""
    user = await _user(session, username)
    user.directory_synced_at = None
    await delete_user_sessions(session, user.id)
    await _audit(session, f"manage_users.revoke user_id={user.id} username={user.username}")
    await session.commit()


async def revoke_all(session: AsyncSession) -> int:
    """Every SSO user signs in again. Returns the number of sessions ended."""
    ended = await session.scalar(select(func.count()).select_from(AuthSession)) or 0
    await session.execute(delete(AuthSession))
    await session.execute(update(User).values(directory_synced_at=None))
    await _audit(session, f"manage_users.revoke --all sessions={ended}")
    await session.commit()
    return ended


def _day(value: datetime | None) -> str:
    return "-" if value is None else value.astimezone(UTC).strftime("%Y-%m-%d %H:%M")


async def listing(session: AsyncSession) -> list[str]:
    """One line per account, times in UTC."""
    live = dict(
        (
            await session.execute(
                select(AuthSession.user_id, func.count())
                .where(AuthSession.expires_at > datetime.now(UTC))
                .group_by(AuthSession.user_id)
            )
        ).all()
    )
    lines = ["username\trole\tsign-on\tdisabled\tlast login\tdirectory read\tsessions"]
    for user in await session.scalars(select(User).order_by(User.username)):
        lines.append(
            "\t".join(
                [
                    user.username,
                    user.role,
                    "sso" if user.external_id else "demo",
                    _day(user.disabled_at),
                    _day(user.last_login_at),
                    _day(user.directory_synced_at),
                    str(live.get(user.id, 0)),
                ]
            )
        )
    return lines


async def _run(args: argparse.Namespace) -> int:
    try:
        async with get_sessionmaker()() as session:
            if args.command == "list":
                print("\n".join(await listing(session)))
            elif args.command == "revoke" and args.all:
                print(f"revoked everybody: {await revoke_all(session)} session(s) ended")
            else:
                action = {"disable": disable, "enable": enable, "revoke": revoke}[args.command]
                await action(session, args.username)
                print(f"{args.command}: {args.username}")
    except UnknownUser as exc:
        print(f"no user {exc}", file=sys.stderr)
        return 1
    finally:
        await dispose_engine()
    return 0


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list")
    for name in ("disable", "enable"):
        sub.add_parser(name).add_argument("username")
    target = sub.add_parser("revoke").add_mutually_exclusive_group(required=True)
    target.add_argument("username", nargs="?")
    target.add_argument("--all", action="store_true")
    sys.exit(asyncio.run(_run(parser.parse_args(argv))))


if __name__ == "__main__":
    main()
