"""Embedding service: BAAI/bge-m3 via sentence-transformers, CPU.

POST /embed {texts: string[], kind: "query"|"passage"} -> {vectors: number[][], dim}
GET  /healthz -> {status, model_loaded, model}

The model loads in a background task at startup (so /healthz answers immediately while it downloads into
HF_HOME) and lazily on the first /embed call if it is not ready yet. bge-m3 needs no query/passage prefix;
`kind` is accepted for API symmetry and future models.
"""

import asyncio
import logging
import os
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field
from sentence_transformers import SentenceTransformer

MODEL_NAME = os.environ.get("EMBEDDER_MODEL", "BAAI/bge-m3")
BATCH_SIZE = int(os.environ.get("EMBEDDER_BATCH_SIZE", "16"))
MAX_TEXTS = int(os.environ.get("EMBEDDER_MAX_TEXTS", "256"))

log = logging.getLogger("embedder")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

_model: SentenceTransformer | None = None
_load_lock = asyncio.Lock()


def _load_model_sync() -> SentenceTransformer:
    started = time.perf_counter()
    model = SentenceTransformer(MODEL_NAME, device="cpu")
    log.info("model %s loaded in %.1fs", MODEL_NAME, time.perf_counter() - started)
    return model


async def get_model() -> SentenceTransformer:
    global _model
    if _model is None:
        async with _load_lock:
            if _model is None:
                _model = await asyncio.to_thread(_load_model_sync)
    return _model


async def _preload() -> None:
    try:
        await get_model()
    except Exception:
        log.exception("model preload failed; will retry on first /embed")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
    task = asyncio.create_task(_preload())
    yield
    task.cancel()


app = FastAPI(title="MHC Embedder", version="0.1.0", lifespan=lifespan)


class EmbedRequest(BaseModel):
    texts: list[str] = Field(min_length=1)
    kind: Literal["query", "passage"] = "passage"


class EmbedResponse(BaseModel):
    vectors: list[list[float]]
    dim: int


@app.get("/healthz")
async def healthz() -> dict[str, object]:
    return {"status": "ok", "model_loaded": _model is not None, "model": MODEL_NAME}


@app.post("/embed")
async def embed(request: EmbedRequest) -> EmbedResponse:
    if len(request.texts) > MAX_TEXTS:
        raise HTTPException(status_code=413, detail=f"at most {MAX_TEXTS} texts per request")
    model = await get_model()
    vectors = await asyncio.to_thread(
        model.encode,
        request.texts,
        batch_size=BATCH_SIZE,
        normalize_embeddings=True,
        convert_to_numpy=True,
        show_progress_bar=False,
    )
    rows: list[list[float]] = vectors.tolist()
    return EmbedResponse(vectors=rows, dim=len(rows[0]))
