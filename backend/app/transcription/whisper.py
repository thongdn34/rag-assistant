"""Client of the optional `transcriber` service (faster-whisper, `transcriber/main.py`)."""

import asyncio
from pathlib import Path

import httpx
from pydantic import BaseModel, ValidationError

from app.core.logging import get_logger
from app.transcription.base import (
    BUSY,
    FAILED,
    UNAVAILABLE,
    UNREADABLE,
    Segment,
    Transcript,
    TranscriptionError,
    too_long,
)

log = get_logger(__name__)

# A long recording takes minutes on a CPU.
TIMEOUT_SECONDS = 1800.0


class _Segment(BaseModel):
    start: float
    end: float
    text: str


class _Response(BaseModel):
    duration: float
    segments: list[_Segment]


class WhisperTranscriber:
    """`transport` is injectable for tests."""

    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._base_url = base_url
        self._transport = transport

    async def transcribe(self, path: Path, *, max_seconds: int) -> Transcript:
        audio = await asyncio.to_thread(path.read_bytes)
        timeout = httpx.Timeout(TIMEOUT_SECONDS, connect=10.0)
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, timeout=timeout, transport=self._transport
            ) as client:
                response = await client.post(
                    "/transcribe",
                    params={"max_seconds": max_seconds},
                    content=audio,
                    headers={"Content-Type": "application/octet-stream"},
                )
        except httpx.HTTPError as exc:
            log.warning("transcriber_unavailable", error=type(exc).__name__)
            raise TranscriptionError(UNAVAILABLE) from exc
        if response.status_code == 429:
            raise TranscriptionError(BUSY)
        if response.status_code == 422:
            if '"too_long"' in response.text:
                raise too_long(max_seconds)
            raise TranscriptionError(UNREADABLE)
        if response.status_code != 200:
            log.warning("transcriber_error", status=response.status_code)
            raise TranscriptionError(FAILED)
        try:
            body = _Response.model_validate_json(response.content)
        except ValidationError as exc:
            raise TranscriptionError(FAILED) from exc
        segments = [Segment(s.start, s.end, s.text.strip()) for s in body.segments if s.text.strip()]
        return Transcript(segments, body.duration, "whisper")
