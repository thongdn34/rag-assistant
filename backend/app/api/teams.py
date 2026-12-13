"""The Teams bot's messaging endpoint (SPEC §7). Mounted only when `TEAMS_ENABLED=true`.

It has no portal authentication: the adapter verifies the Bot Framework token before anything else.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse

from app.teams.service import MAX_BODY_BYTES, BodyTooLarge, TeamsAdapter

router = APIRouter(tags=["teams"])


def get_teams_adapter(request: Request) -> TeamsAdapter:
    adapter: TeamsAdapter | None = getattr(request.app.state, "teams", None)
    if adapter is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Trợ lý chưa sẵn sàng.")
    return adapter


@router.post("/teams/messages")
async def teams_messages(
    request: Request, adapter: Annotated[TeamsAdapter, Depends(get_teams_adapter)]
) -> Response:
    async def read_body() -> bytes:
        body = bytearray()
        async for chunk in request.stream():
            body += chunk
            if len(body) > MAX_BODY_BYTES:
                raise BodyTooLarge
        return bytes(body)

    reply = await adapter.handle(request.headers.get("authorization"), read_body)
    if reply.body is None:
        return Response(status_code=reply.status)
    return JSONResponse(reply.body, status_code=reply.status)
