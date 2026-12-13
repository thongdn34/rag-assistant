"""A restarted database does not leave the api with dead connections, and errors carry no bound values."""

import pytest
from psycopg import AsyncConnection
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.agent.checkpoint import open_checkpointer
from app.core.db import dispose_engine, get_engine
from app.core.settings import get_settings
from tests.db.conftest import _libpq_url

_APPLICATION = "mhc-checkpointer-test"


async def test_the_checkpointer_replaces_connections_the_database_closed(database_url: str) -> None:
    conninfo = f"{_libpq_url(database_url)}?application_name={_APPLICATION}"
    config = {"configurable": {"thread_id": "resilience", "checkpoint_ns": ""}}
    async with open_checkpointer(conninfo) as saver:
        assert await saver.aget_tuple(config) is None  # pyright: ignore[reportArgumentType]
        # What a restart or a failover does to the pool's idle connections.
        async with await AsyncConnection.connect(_libpq_url(database_url), autocommit=True) as admin:
            cursor = await admin.execute(
                "SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE application_name = %s",
                (_APPLICATION,),
            )
            assert cursor.rowcount >= 1
        assert await saver.aget_tuple(config) is None  # pyright: ignore[reportArgumentType]


async def test_a_database_error_does_not_quote_the_bound_values(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`log.exception` writes the error text. Postgres' own DETAIL line can still quote a key value."""
    monkeypatch.setenv("DATABASE_URL", database_url)
    get_settings.cache_clear()
    get_engine.cache_clear()
    try:
        async with get_engine().connect() as connection:
            with pytest.raises(DBAPIError) as failed:
                await connection.execute(
                    text("SELECT 1 / 0, CAST(:secret AS text)"), {"secret": "marker-salary-22000000"}
                )
        assert "division by zero" in str(failed.value)
        assert "marker-salary" not in str(failed.value)
    finally:
        await dispose_engine()
        get_engine.cache_clear()
