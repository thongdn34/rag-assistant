"""ASGI app for the **mcp** process (`uvicorn app.mcp_main:app --port 8100`).

Task 5 mounts the FastMCP servers (`app/mcp_servers/`) here at `/docs`, `/hr`, `/project`, `/extract`.
Pattern verified against the installed `mcp` SDK (1.30.0, `mcp/server/fastmcp/server.py`):

    docs = FastMCP("docs", stateless_http=True, json_response=True, host="0.0.0.0")
    # `host` other than localhost disables the SDK's automatic DNS-rebinding protection, which would
    # otherwise reject `Host: mcp:8100` inside the compose network (or pass `transport_security=` explicitly).
    routes.append(Mount("/docs", app=docs.streamable_http_app()))   # endpoint: /docs/mcp
    # (`streamable_http_path` defaults to "/mcp"; set it to "/" to serve at /docs/ instead.)

Starlette does not run the lifespan of mounted sub-apps, so the parent lifespan must enter every
server's session manager (`streamable_http_app()` creates it lazily, so call that first):

    async with contextlib.AsyncExitStack() as stack:
        for server in (docs, hr, project, extract):
            await stack.enter_async_context(server.session_manager.run())
        yield
"""

from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import BaseRoute, Route

from app.core.logging import configure_logging


async def healthz(_request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


@asynccontextmanager
async def lifespan(_app: Starlette) -> AsyncGenerator[None]:
    # TODO(task 5): enter each FastMCP server's `session_manager.run()` here (see module docstring).
    yield


def create_app() -> Starlette:
    configure_logging()
    routes: list[BaseRoute] = [
        Route("/healthz", healthz, methods=["GET"]),
        # TODO(task 5): Mount("/docs", ...), Mount("/hr", ...), Mount("/project", ...), Mount("/extract", ...)
    ]
    return Starlette(routes=routes, lifespan=lifespan)


app = create_app()
