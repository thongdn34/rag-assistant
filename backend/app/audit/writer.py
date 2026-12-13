"""`record(...)`: the one way to write `audit_log` rows (api and mcp). Never stores raw results."""

import hashlib
import json
import uuid
from typing import Any, Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.text import without_nul
from app.models import AuditLog
from app.policy import UserContext, redact, redact_text

AuditSource = Literal["api", "mcp"]
AuditEvent = Literal[
    "login", "tool_call", "tool_denied", "approval", "upload", "admin_action", "budget_block", "access_denied"
]


def canonical_json(value: Any) -> str:
    """Deterministic JSON (sorted keys, compact, UTF-8); non-JSON types fall back to `str`."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def result_hash(result: Any) -> str | None:
    """sha256 hex of the canonical JSON of the raw result, or None when there is no result."""
    if result is None:
        return None
    return hashlib.sha256(canonical_json(result).encode("utf-8")).hexdigest()


async def record(
    session: AsyncSession,
    *,
    source: AuditSource,
    ctx: UserContext | None,
    event: AuditEvent,
    tool: str | None = None,
    args: Any = None,
    result: Any = None,
    run_id: uuid.UUID | None = None,
    detail: str | None = None,
) -> AuditLog:
    """Add an audit row to `session` and flush it. The caller owns the transaction (commit)."""
    row = AuditLog(
        source=source,
        user_id=ctx.user_id if ctx else None,
        role=ctx.role if ctx else None,
        run_id=run_id,
        event=event,
        tool=tool,
        # NUL goes first (Postgres stores none): removing it afterwards would join up a phone number that
        # redaction did not recognise.
        args_redacted=redact(tool, without_nul(args)) if args is not None else None,
        result_hash=result_hash(result),
        detail=redact_text(without_nul(detail)) if detail is not None else None,
    )
    session.add(row)
    await session.flush()
    return row
