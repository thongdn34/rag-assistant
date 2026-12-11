"""Liveness/readiness endpoint shared by the api process."""

from collections.abc import Awaitable, Callable
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from app.core.db import ping_db

DbPing = Callable[[], Awaitable[bool]]


def get_db_ping() -> DbPing:
    """Dependency returning the DB check; tests override it."""
    return ping_db


router = APIRouter()


@router.get("/healthz")
async def healthz(db_ping: Annotated[DbPing, Depends(get_db_ping)]) -> JSONResponse:
    if await db_ping():
        return JSONResponse({"status": "ok"})
    return JSONResponse({"status": "error", "db": "down"}, status_code=503)
