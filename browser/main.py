"""Browser agent service: `POST /run` drives the ERP's web pages with Playwright (SPEC §7).

Only the mcp process calls it, with a signed grant for exactly this run: HS256 with `BROWSER_SERVICE_KEY`,
60 s, one use, bound to the action and to the sha256 of the values; a submit grant also names the user's
approval. The service holds no JWT secret, database or model key, only the ERP login.
"""

import asyncio
import hashlib
import json
import logging
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from typing import Any, Literal

import jwt
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from driver import FORMS, ErpConfig, Result, run_job
from guard import parse_origin

GRANT_AUDIENCE = "mhc-browser"
GRANT_ISSUER = "mhc-mcp"
MIN_KEY_CHARS = 32
MAX_VALUE_CHARS = 200
CONCURRENT_RUNS = 2
SLOT_WAIT_S = 10.0
"""Longest a run waits for a free browser. With `driver.JOB_TIMEOUT_S` it must stay below the caller's 60 s,
so that no run starts after the caller gave up on it or its grant expired."""

log = logging.getLogger("browser")


@dataclass(frozen=True)
class Config:
    erp: ErpConfig
    key: str

    def __post_init__(self) -> None:
        if len(self.key) < MIN_KEY_CHARS:
            raise ValueError("BROWSER_SERVICE_KEY must have at least 32 characters")
        if not self.erp.username or not self.erp.password:
            raise ValueError("ERP_USERNAME and ERP_PASSWORD must be set")


def secret(name: str) -> str:
    """`name` from the environment, or from the file named by `<name>_FILE` (Compose file secrets)."""
    path = os.environ.get(f"{name}_FILE")
    if not path:
        return os.environ.get(name, "")
    if os.environ.get(name):
        raise ValueError(f"{name} and {name}_FILE are both set; keep one.")
    with open(path, encoding="utf-8") as file:
        return file.read().strip()


def config_from_env() -> Config:
    return Config(
        erp=ErpConfig(
            origin=parse_origin(os.environ.get("ERP_ORIGIN", "http://erp:8400")),
            username=os.environ.get("ERP_USERNAME", ""),
            password=secret("ERP_PASSWORD"),
        ),
        key=secret("BROWSER_SERVICE_KEY"),
    )


def values_sha256(kind: str, fields: dict[str, str]) -> str:
    """Same canonical JSON as `app.core.security.args_sha256` in the backend."""
    canonical = json.dumps(
        {"kind": kind, "fields": fields}, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class Job(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["draft", "submit"]
    kind: Literal["timesheet", "requisition"]
    fields: dict[str, str] = Field(max_length=10)


class UsedGrants:
    """Grant ids already spent, kept until they expire."""

    def __init__(self) -> None:
        self._used: dict[str, float] = {}

    def spend(self, jti: str, expires: float) -> bool:
        now = time.time()
        self._used = {key: until for key, until in self._used.items() if until > now}
        if jti in self._used:
            return False
        self._used[jti] = expires
        return True


def check_grant(config: Config, job: Job, token: str, used: UsedGrants) -> None:
    try:
        claims: dict[str, Any] = jwt.decode(  # pyright: ignore[reportUnknownMemberType]
            token,
            config.key,
            algorithms=["HS256"],
            audience=GRANT_AUDIENCE,
            issuer=GRANT_ISSUER,
            options={"require": ["exp", "iat", "aud", "iss", "jti"]},
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(401, "invalid grant") from exc
    if claims.get("action") != job.action:
        raise HTTPException(403, "grant is for another action")
    if claims.get("values_sha256") != values_sha256(job.kind, job.fields):
        raise HTTPException(403, "grant is for other values")
    if job.action == "submit" and not claims.get("approval_id"):
        raise HTTPException(403, "submit needs an approval")
    if not used.spend(str(claims["jti"]), float(claims["exp"])):
        raise HTTPException(409, "grant already used")


Runner = Callable[..., Awaitable[Result]]


def create_app(config: Config, runner: Runner = run_job) -> FastAPI:
    app = FastAPI(title="MHC browser agent", docs_url=None, redoc_url=None, openapi_url=None)
    used = UsedGrants()
    slots = asyncio.Semaphore(CONCURRENT_RUNS)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/run")
    async def run(job: Job, authorization: str = Header(default="")) -> dict[str, Any]:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(401, "missing grant")
        if sorted(job.fields) != sorted(FORMS[job.kind].fields) or any(
            len(value) > MAX_VALUE_CHARS or not value.isprintable() for value in job.fields.values()
        ):
            raise HTTPException(422, "unexpected fields")
        check_grant(config, job, token, used)
        try:
            await asyncio.wait_for(slots.acquire(), SLOT_WAIT_S)
        except TimeoutError as exc:
            # A 4xx: the caller knows nothing ran (the grant is spent; the next run signs a new one).
            raise HTTPException(429, "browser busy") from exc
        try:
            result = await runner(config.erp, job.kind, job.fields, submit=job.action == "submit")
        finally:
            slots.release()
        log.info(
            "run action=%s kind=%s ok=%s error=%s blocked=%d",
            job.action,
            job.kind,
            result.ok,
            result.error,
            len(result.blocked),
        )
        return asdict(result)

    return app


def app_from_env() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    return create_app(config_from_env())
