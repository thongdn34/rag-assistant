"""`deploy/db_role.sql`: the application's database role that is not a superuser.

Everything happens in one transaction that is rolled back. The script takes the password from the superuser
that runs it, so it runs as a stand-in made here: no role of the server is touched.
"""

import uuid
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg import sql

from tests.db.conftest import _libpq_url

SCRIPT = (Path(__file__).resolve().parents[3] / "deploy" / "db_role.sql").read_text(encoding="utf-8")


@pytest.fixture
def superuser(database_url: str) -> Iterator[tuple[psycopg.Connection, str, str]]:
    """A connection acting as a stand-in superuser, and the names for it and for the application role."""
    suffix = uuid.uuid4().hex[:8]
    boot, app = f"boot_{suffix}", f"app_{suffix}"
    with psycopg.connect(_libpq_url(database_url)) as conn:
        create = sql.SQL("CREATE ROLE {} SUPERUSER LOGIN PASSWORD 'stand-in-only'")
        conn.execute(create.format(sql.Identifier(boot)))
        conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(boot)))
        conn.execute("CREATE SCHEMA IF NOT EXISTS langgraph")
        conn.execute("CREATE TABLE IF NOT EXISTS langgraph.checkpoint_migrations (v integer primary key)")
        try:
            yield conn, boot, app
        finally:
            conn.rollback()


def _run_script(conn: psycopg.Connection, app: str) -> None:
    conn.execute(sql.SQL("SET LOCAL mhc.app_role = {}").format(sql.Literal(app)))
    conn.execute(SCRIPT.encode())


def _password(conn: psycopg.Connection, role: str) -> str | None:
    row = conn.execute("SELECT rolpassword FROM pg_authid WHERE rolname = %s", (role,)).fetchone()
    assert row is not None
    return row[0]


def test_the_role_takes_over_the_password_and_the_data_but_no_superuser_rights(
    superuser: tuple[psycopg.Connection, str, str],
) -> None:
    conn, boot, app = superuser
    verifier = _password(conn, boot)
    assert verifier is not None and verifier.startswith("SCRAM-SHA-256$")

    _run_script(conn, app)
    _run_script(conn, app)  # running it again changes nothing

    assert _password(conn, app) == verifier and _password(conn, boot) is None
    flags = "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolcanlogin FROM pg_roles"
    assert conn.execute(f"{flags} WHERE rolname = %s", (app,)).fetchone() == (
        False,
        False,
        False,
        False,
        True,
    )
    others = conn.execute(
        "SELECT schemaname, tablename FROM pg_tables WHERE schemaname IN ('public', 'langgraph') "
        "AND tableowner <> %s",
        (app,),
    ).fetchall()
    assert others == []

    conn.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(app)))
    # What the application needs: its tables, new ones (migrations) and the checkpointer's schema.
    conn.execute("SELECT count(*) FROM users")
    conn.execute("ALTER TABLE users ADD COLUMN probe text")
    conn.execute("CREATE TABLE probe_table (id uuid DEFAULT gen_random_uuid())")
    conn.execute("CREATE SCHEMA IF NOT EXISTS langgraph")
    conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
    conn.execute("SELECT immutable_unaccent('Đà Nẵng')")
    # What it must not be able to do.
    conn.execute("CREATE TEMPORARY TABLE probe (line text)")
    for statement in (
        "COPY probe FROM PROGRAM 'id'",
        "COPY probe FROM '/etc/hostname'",
        "SELECT rolpassword FROM pg_authid",
        sql.SQL("ALTER ROLE {} SUPERUSER").format(sql.Identifier(app)),
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), conn.transaction():
            conn.execute(statement)


def test_the_script_refuses_to_demote_the_superuser_that_runs_it(
    superuser: tuple[psycopg.Connection, str, str],
) -> None:
    conn, boot, _ = superuser
    with pytest.raises(psycopg.errors.RaiseException, match="must not be the superuser"), conn.transaction():
        _run_script(conn, boot)
    assert _password(conn, boot) is not None
