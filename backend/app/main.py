"""FastAPI app factory for the **api** process (`uvicorn app.main:app`).

The lifespan opens the LangGraph checkpointer (`langgraph` schema, `setup()`), builds the
`AgentService` (`app.state.agent`) and fails runs orphaned by a previous process. Tests that do not run
the lifespan override `get_agent_service` instead.
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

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
from app.core.db import dispose_engine, get_sessionmaker
from app.core.logging import configure_logging
from app.core.settings import get_settings
from app.ingestion import fail_interrupted_documents
from app.llm.chat import create_chat_model
from app.llm.tracing import shutdown_tracing, tracing_callbacks
from app.meetings.service import fail_interrupted_meetings


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    settings = get_settings()
    session_factory = get_sessionmaker()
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
        try:
            yield
        finally:
            await service.aclose()
            app.state.agent = None
            shutdown_tracing(settings)
    await dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging()
    app = FastAPI(
        title="MHC Agent API",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None if settings.public_demo else "/docs",
        redoc_url=None if settings.public_demo else "/redoc",
        openapi_url=None if settings.public_demo else "/openapi.json",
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
    app.include_router(documents_router)
    app.include_router(extract_router)
    app.include_router(meetings_router)
    app.include_router(chat_router)
    app.include_router(admin_router)
    return app


app = create_app()
