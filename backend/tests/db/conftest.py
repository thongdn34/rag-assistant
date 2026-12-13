"""DB integration fixtures: a throwaway `mhc_test` database on the local Postgres, migrated to head.

Set TEST_DATABASE_URL to point elsewhere. Every test here is marked `db` and is skipped (with the
reason) when Postgres is unreachable.
"""

import os
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from psycopg import sql
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.applications import Starlette

from alembic import command
from app.api.deps import get_db, get_session_factory, load_user_context
from app.core.settings import get_settings
from app.main import create_app
from app.mcp_main import create_app as create_mcp_app
from app.models import User
from app.policy import UserContext
from scripts.reset_demo import reset_demo
from scripts.seed import seed_all
from tests.mcp_client import running

DEFAULT_TEST_URL = "postgresql+asyncpg://mhc:mhc@localhost:5432/mhc_test"
TEST_JWT_SECRET = "db-test-secret-0123456789abcdefghijklmnop"
BACKEND_DIR = Path(__file__).resolve().parents[2]


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if Path(str(item.fspath)).is_relative_to(Path(__file__).parent):
            item.add_marker(pytest.mark.db)


def _libpq_url(url: str, database: str | None = None) -> str:
    parsed = make_url(url).set(drivername="postgresql")
    if database is not None:
        parsed = parsed.set(database=database)
    return parsed.render_as_string(hide_password=False)


@contextmanager
def _database_url_env(url: str) -> Iterator[None]:
    """Point app settings (used by alembic/env.py) at `url` for the duration of the block."""
    previous = os.environ.get("DATABASE_URL")
    os.environ["DATABASE_URL"] = url
    get_settings.cache_clear()
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = previous
        get_settings.cache_clear()


def alembic_config() -> Config:
    return Config(str(BACKEND_DIR / "alembic.ini"))


def run_alembic(url: str, action: str, revision: str = "head") -> None:
    cfg = alembic_config()
    with _database_url_env(url):
        if action == "upgrade":
            command.upgrade(cfg, revision)
        elif action == "downgrade":
            command.downgrade(cfg, revision)
        elif action == "check":
            command.check(cfg)
        else:
            raise ValueError(action)


@contextmanager
def throwaway_database(url: str) -> Iterator[str]:
    """Create the database of `url` migrated to head, drop it afterwards; skip when Postgres is away."""
    db_name = make_url(url).database
    assert db_name and db_name != "mhc", "refusing to use the main database for tests"
    admin_url = _libpq_url(url, database="postgres")
    try:
        admin = psycopg.connect(admin_url, autocommit=True, connect_timeout=3)
    except psycopg.OperationalError as exc:
        where = f"{make_url(url).host}:{make_url(url).port}"
        pytest.skip(f"Postgres unreachable at {where} ({exc}); DB tests skipped")
    ident = sql.Identifier(db_name)
    with admin:
        admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(ident))
        admin.execute(sql.SQL("CREATE DATABASE {}").format(ident))
    try:
        run_alembic(url, "upgrade")
        yield url
    finally:
        with psycopg.connect(admin_url, autocommit=True, connect_timeout=3) as admin:
            admin.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(ident))


@pytest.fixture(scope="session")
def database_url() -> Iterator[str]:
    with throwaway_database(os.environ.get("TEST_DATABASE_URL", DEFAULT_TEST_URL)) as url:
        yield url


@pytest.fixture
async def engine(database_url: str) -> AsyncIterator[AsyncEngine]:
    eng = create_async_engine(database_url, poolclass=NullPool)
    yield eng
    await eng.dispose()


@pytest.fixture
def sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


@pytest.fixture
async def session(sessionmaker: async_sessionmaker[AsyncSession]) -> AsyncIterator[AsyncSession]:
    async with sessionmaker() as s:
        yield s


@pytest.fixture
async def seeded(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async with sessionmaker() as s:
        await seed_all(s, documents=False)


@pytest.fixture
async def client(
    sessionmaker: async_sessionmaker[AsyncSession], seeded: None, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[AsyncClient]:
    monkeypatch.setenv("JWT_SECRET", TEST_JWT_SECRET)
    get_settings.cache_clear()
    app = create_app()

    async def _get_db() -> AsyncIterator[AsyncSession]:
        async with sessionmaker() as s:
            yield s

    app.dependency_overrides[get_db] = _get_db
    app.dependency_overrides[get_session_factory] = lambda: sessionmaker
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        yield c


# --- MCP / extraction fixtures (offline providers) ----------------------------------------------


@pytest.fixture(scope="session")
def data_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One DATA_DIR for the whole session: documents dedupe by content hash across test modules, so a
    document ingested by one test is reused (with its files) by later ones."""
    return tmp_path_factory.mktemp("data")


@pytest.fixture
def offline_env(monkeypatch: pytest.MonkeyPatch, data_dir: Path) -> Path:
    """Hash embeddings, mock LLM, a session-wide DATA_DIR and a fixed JWT secret."""
    from app.llm.structured import get_structured_llm

    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("EMBEDDINGS_PROVIDER", "hash")
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("JWT_SECRET", TEST_JWT_SECRET)
    get_settings.cache_clear()
    get_structured_llm.cache_clear()
    return data_dir


@pytest.fixture
async def mcp_app(
    sessionmaker: async_sessionmaker[AsyncSession], seeded: None, offline_env: Path
) -> AsyncIterator[Starlette]:
    async with running(create_mcp_app(session_factory=sessionmaker)) as app:
        yield app


@pytest.fixture
async def no_leftovers(
    offline_env: Path, sessionmaker: async_sessionmaker[AsyncSession], tmp_path: Path
) -> AsyncIterator[None]:
    """For modules that leave runs (some unfinished) or documents behind: the database is shared, and others
    count them."""
    yield
    (tmp_path / "manifest.yaml").write_text("documents: []\n", encoding="utf-8")
    async with sessionmaker() as session:
        await reset_demo(session, seed_dir=tmp_path, data_dir=offline_env)


async def user_context(session: AsyncSession, username: str) -> UserContext:
    user_id = (await session.execute(select(User.id).where(User.username == username))).scalar_one()
    ctx = await load_user_context(session, user_id)
    assert ctx is not None
    return ctx


# Agent fixtures (`users`, `chat_docs`, `checkpointer`, `make_service`, `api`) live in agent_harness.py.
from tests.db.agent_harness import api, chat_docs, checkpointer, make_service, users  # noqa: E402, F401
