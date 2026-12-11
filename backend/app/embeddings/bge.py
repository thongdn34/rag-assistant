"""HTTP client for the `embedder` service (bge-m3): `POST /embed {texts, kind}` → `{vectors, dim}`."""

import asyncio

import httpx
import structlog
from pydantic import BaseModel, ValidationError

from app.embeddings.base import EmbeddingKind, EmbeddingsError

log = structlog.get_logger(__name__)


class _EmbedResponse(BaseModel):
    vectors: list[list[float]]
    dim: int


class BgeEmbeddings:
    """Batches texts, retries transient failures twice (1 s, 2 s backoff), checks the dimension."""

    def __init__(
        self,
        base_url: str,
        *,
        dim: int = 1024,
        batch_size: int = 16,
        timeout_s: float = 120.0,
        retries: int = 2,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.dim = dim
        self.batch_size = max(1, batch_size)
        self.timeout_s = timeout_s
        self.retries = retries
        self._transport = transport

    async def embed(self, texts: list[str], kind: EmbeddingKind) -> list[list[float]]:
        if not texts:
            return []
        # A client per call: no event-loop-bound state survives between calls (scripts, tests, workers).
        async with httpx.AsyncClient(
            base_url=self.base_url, timeout=self.timeout_s, transport=self._transport
        ) as client:
            vectors: list[list[float]] = []
            for start in range(0, len(texts), self.batch_size):
                batch = texts[start : start + self.batch_size]
                vectors.extend(await self._embed_batch(client, batch, kind))
        return vectors

    async def _embed_batch(
        self, client: httpx.AsyncClient, texts: list[str], kind: EmbeddingKind
    ) -> list[list[float]]:
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            if attempt:
                await asyncio.sleep(float(2 ** (attempt - 1)))
            try:
                response = await client.post("/embed", json={"texts": texts, "kind": kind})
                response.raise_for_status()
            except httpx.TransportError as exc:
                last_error = exc
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code < 500:
                    raise EmbeddingsError(f"embedder rejected the request: {exc}") from exc
                last_error = exc
            else:
                try:
                    body = _EmbedResponse.model_validate(response.json())
                except (ValidationError, ValueError) as exc:
                    raise EmbeddingsError(f"invalid embedder response: {exc}") from exc
                if body.dim != self.dim or len(body.vectors) != len(texts):
                    raise EmbeddingsError(
                        f"embedder returned {len(body.vectors)}x{body.dim}, expected {len(texts)}x{self.dim}"
                    )
                return body.vectors
            log.warning("embedder request failed", attempt=attempt + 1, error=str(last_error))
        raise EmbeddingsError(f"embedder unavailable: {last_error}") from last_error
