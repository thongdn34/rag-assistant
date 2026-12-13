"""LangGraph Postgres checkpointer for the api process.

The checkpoint tables live in their own schema (`langgraph`) so they stay out of the Alembic-managed
`public` schema; `setup()` creates/migrates them at startup (idempotent).
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection, sql
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

CHECKPOINT_SCHEMA = "langgraph"


@asynccontextmanager
async def open_checkpointer(
    conninfo: str, *, schema: str = CHECKPOINT_SCHEMA, max_size: int = 10
) -> AsyncGenerator[AsyncPostgresSaver]:
    """A ready `AsyncPostgresSaver` on a connection pool (`conninfo` is a libpq URL)."""
    async with await AsyncConnection.connect(conninfo, autocommit=True) as conn:
        await conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema)))
    pool: AsyncConnectionPool[AsyncConnection[DictRow]] = AsyncConnectionPool(
        conninfo,
        min_size=1,
        max_size=max_size,
        open=False,
        # Every connection is checked before it is handed out: after a database restart or a failover the
        # pool replaces the dead ones instead of failing the next approval with them.
        check=AsyncConnectionPool[AsyncConnection[DictRow]].check_connection,
        connection_class=AsyncConnection[DictRow],
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "options": f"-c search_path={schema}",
        },
    )
    await pool.open(wait=True)
    try:
        saver = AsyncPostgresSaver(pool)
        await saver.setup()
        yield saver
    finally:
        await pool.close()
