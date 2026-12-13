"""ASGI app for the **mcp** process (`uvicorn app.mcp_main:app --port 8100`).

Mounts the FastMCP servers (`app/mcp_servers/`) at `/docs`, `/hr`, `/project`, `/extract`, `/erp`; each serves
streamable HTTP (stateless, JSON responses) at `/<server>/mcp`. Pattern verified against `mcp` 1.30.0:

    server = FastMCP("docs", stateless_http=True, json_response=True, transport_security=...)
    Mount("/docs", app=server.streamable_http_app())   # endpoint: /docs/mcp

`transport_security` keeps DNS-rebinding protection but allows `Host: mcp:8100` (compose network) and
localhost. Starlette does not run the lifespan of mounted sub-apps, so this app's lifespan enters every
server's session manager (`streamable_http_app()` creates it lazily, so the mounts are built first).
A session manager can only run once: `create_app()` builds fresh server instances each time.
"""

import contextlib
from collections.abc import AsyncGenerator

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Mount, Route

from app.core.db import dispose_engine, get_sessionmaker
from app.core.logging import configure_logging
from app.erp.client import BrowserClient
from app.mcp_servers import create_servers


async def healthz(_request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


def create_app(
    session_factory: async_sessionmaker[AsyncSession] | None = None, browser: BrowserClient | None = None
) -> Starlette:
    configure_logging()
    servers = create_servers(session_factory or get_sessionmaker(), browser)
    routes: list[BaseRoute] = [Route("/healthz", healthz, methods=["GET"])]
    routes.extend(Mount(f"/{name}", app=server.streamable_http_app()) for name, server in servers.items())

    @contextlib.asynccontextmanager
    async def lifespan(_app: Starlette) -> AsyncGenerator[None]:
        async with contextlib.AsyncExitStack() as stack:
            for server in servers.values():
                await stack.enter_async_context(server.session_manager.run())
            yield
        if session_factory is None:
            await dispose_engine()

    return Starlette(routes=routes, lifespan=lifespan)


app = create_app()
