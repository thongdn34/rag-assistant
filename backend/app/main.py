"""FastAPI app factory for the **api** process (`uvicorn app.main:app`).

One of the two sign-on routers is mounted, by `AUTH_MODE` (SPEC §7). The lifespan refuses demo sign-on on a
database with SSO users and company sign-on on a used demo database, opens the LangGraph checkpointer
(`langgraph` schema, `setup()`), builds the `AgentService` (`app.state.agent`), with `TEAMS_ENABLED` the Teams
adapter (`app.state.teams`), and fails runs orphaned by a previous process. Tests that do not run the lifespan
override `get_agent_service` (and `get_teams_adapter`) instead.
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent.checkpoint import open_checkpointer
from app.agent.events import EventBus
from app.agent.graph import AgentDeps
from app.agent.service import AgentService
from app.agent.tools import McpToolClient
from app.api.admin import router as admin_router
from app.api.auth import router as auth_router
from app.api.chat import router as chat_router
from app.api.documents import router as documents_router
from app.api.extract import router as extract_router
from app.api.health import router as health_router
from app.api.meetings import router as meetings_router
from app.api.teams import router as teams_router
from app.auth.accounts import (
    DEMO_DATA_IN_SSO_MODE,
    SSO_DATA_IN_DEMO_MODE,
    has_demo_activity,
    has_sso_users,
)
from app.auth.directory_map import load_directory_map
from app.auth.oidc import OidcClient
from app.core.db import dispose_engine, get_sessionmaker
from app.core.logging import configure_logging
from app.core.settings import Settings, get_settings
from app.ingestion import fail_interrupted_documents
from app.llm.chat import create_chat_model
from app.llm.tracing import shutdown_tracing, tracing_callbacks
from app.meetings.service import fail_interrupted_meetings
from app.teams.factory import build_teams_adapter


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    settings = get_settings()
    session_factory = get_sessionmaker()
    await check_database_fits_sign_on(settings, session_factory)
    async with open_checkpointer(settings.checkpointer_url) as checkpointer:
        deps = AgentDeps(
            session_factory=session_factory,
            chat=create_chat_model(settings),
            mcp=McpToolClient(settings.mcp_base_url),
            events=EventBus(session_factory),
            callbacks=tracing_callbacks(settings),
        )
        service = AgentService(deps, checkpointer)
        await service.recover_orphans()
        async with session_factory() as session:
            await fail_interrupted_documents(session)
            await fail_interrupted_meetings(session)
        app.state.agent = service
        if settings.teams_enabled:
            app.state.teams = build_teams_adapter(settings, service)
        try:
            yield
        finally:
            await service.aclose()
            app.state.agent = None
            app.state.teams = None
            if (oidc := getattr(app.state, "oidc", None)) is not None:
                await oidc.http.aclose()
            shutdown_tracing(settings)
    await dispose_engine()


async def check_database_fits_sign_on(
    settings: Settings, session_factory: async_sessionmaker[AsyncSession]
) -> None:
    """Keep demo and company data apart, whichever compose files were used: refuse to serve SSO users' data
    with one-click demo accounts, and to start company sign-on on a database demo visitors have used."""
    async with session_factory() as session:
        sso_users = await has_sso_users(session)
        if settings.sign_on == "demo":
            if sso_users:
                raise RuntimeError(SSO_DATA_IN_DEMO_MODE)
        # Only before the first company sign-in: afterwards it is a company database, and a stray row (the
        # eval runner's Teams cases use a demo account) must not stop it from starting again.
        elif not sso_users and await has_demo_activity(session):
            raise RuntimeError(DEMO_DATA_IN_SSO_MODE)


def build_oidc_client(settings: Settings) -> OidcClient:
    secret = settings.oidc_client_secret
    return OidcClient(
        issuer=settings.issuer,
        tenant_id=settings.oidc_tenant_id or "",
        client_id=settings.oidc_client_id or "",
        client_secret=secret.get_secret_value() if secret else "",
        redirect_uri=settings.oidc_redirect_uri or "",
        http=httpx.AsyncClient(timeout=10.0),
    )


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging()
    sso = settings.sign_on == "oidc"
    if sso:
        settings.require_sso()
    # The interactive docs stay off where the data is not a demo's.
    hide_docs = settings.public_demo or (sso and settings.app_env != "dev")
    app = FastAPI(
        title="MHC Agent API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if hide_docs else "/docs",
        redoc_url=None if hide_docs else "/redoc",
        openapi_url=None if hide_docs else "/openapi.json",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["*"],
    )
    app.include_router(health_router)
    app.include_router(auth_router)
    if sso:
        from app.api.sso import router as sso_router

        app.state.oidc = build_oidc_client(settings)
        app.state.directory = load_directory_map(settings.directory_map_file or Path())
        app.include_router(sso_router)
    else:
        # Imported only here: an SSO image does not contain this module.
        from app.api.demo_auth import router as demo_router

        app.include_router(demo_router)
    app.include_router(documents_router)
    app.include_router(extract_router)
    app.include_router(meetings_router)
    app.include_router(chat_router)
    app.include_router(admin_router)
    if settings.teams_enabled:
        app.include_router(teams_router)
    return app


app = create_app()
