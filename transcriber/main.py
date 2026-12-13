"""Speech-to-text service: faster-whisper on CPU (int8). Optional: compose profile `transcription`.

POST /transcribe?max_seconds=N  (body = the audio file's bytes)
  -> {duration, language, segments: [{start, end, text}]}
  -> 413 too large, 422 {detail: "unreadable"|"too_long"}, 429 busy
GET  /healthz -> {status, model_loaded, model}

The audio is untrusted: the demuxer is chosen from the file's magic bytes (never guessed by ffmpeg, so a
playlist cannot make it open other files or URLs) and decoding stops at the duration limit. Nothing is
written to disk. The model loads in a background task at startup, downloading into HF_HOME the first time.
"""

import asyncio
import io
import logging
import os
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Annotated, Any

import av
import numpy as np
from fastapi import FastAPI, HTTPException, Query, Request
from faster_whisper import WhisperModel
from pydantic import BaseModel

MODEL_NAME = os.environ.get("WHISPER_MODEL", "small")
# Pinned commit of Systran/faster-whisper-small; set WHISPER_REVISION (or empty) when changing the model.
DEFAULT_REVISION = "536b0662742c02347bc0e980a01041f333bce120" if MODEL_NAME == "small" else ""
REVISION = os.environ.get("WHISPER_REVISION", DEFAULT_REVISION) or None
LANGUAGE = os.environ.get("WHISPER_LANGUAGE", "vi") or None
MAX_BYTES = int(os.environ.get("TRANSCRIBER_MAX_MB", "25")) * 1024 * 1024
MAX_SECONDS = int(os.environ.get("TRANSCRIBER_MAX_SECONDS", "3600"))
MAX_WAITING = 3
SAMPLE_RATE = 16_000

log = logging.getLogger("transcriber")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

_model: WhisperModel | None = None
_load_lock = asyncio.Lock()
_work_lock = asyncio.Lock()
_waiting = 0


class Unreadable(Exception):
    pass


class TooLong(Exception):
    pass


def demuxer(head: bytes) -> str | None:
    """The ffmpeg demuxer for a WAV, MP3, M4A/MP4, Ogg or WebM file, by its magic bytes."""
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE6 == 0xE2):
        return "mp3"
    if head[4:8] == b"ftyp":
        return "mp4"
    if head[:4] == b"OggS":
        return "ogg"
    if head[:4] == b"\x1aE\xdf\xa3":
        return "matroska"
    return None


def decode(data: bytes, max_seconds: int) -> np.ndarray:
    """Mono 16 kHz float32 samples, at most `max_seconds` of them."""
    name = demuxer(data[:12])
    if name is None:
        raise Unreadable
    limit = max_seconds * SAMPLE_RATE
    chunks: list[np.ndarray] = []
    total = 0
    resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    try:
        with av.open(io.BytesIO(data), mode="r", format=name, metadata_errors="ignore") as container:
            if not container.streams.audio:
                raise Unreadable
            frames = container.decode(audio=0)
            while True:
                try:
                    frame = next(frames, None)
                except av.error.InvalidDataError:
                    continue
                # `None` flushes the samples the resampler still holds.
                for out in resampler.resample(frame):
                    samples = out.to_ndarray().reshape(-1)
                    total += samples.size
                    if total > limit:
                        raise TooLong
                    chunks.append(samples)
                if frame is None:
                    break
    except (av.error.FFmpegError, ValueError) as exc:
        raise Unreadable from exc
    if not chunks:
        raise Unreadable
    return np.concatenate(chunks).astype(np.float32) / 32768.0


def _load_model_sync() -> WhisperModel:
    started = time.perf_counter()
    model = WhisperModel(MODEL_NAME, device="cpu", compute_type="int8", revision=REVISION)
    log.info("model %s loaded in %.1fs", MODEL_NAME, time.perf_counter() - started)
    return model


async def get_model() -> WhisperModel:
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
        log.exception("model preload failed; will retry on first /transcribe")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncGenerator[None]:
    task = asyncio.create_task(_preload())
    yield
    task.cancel()


app = FastAPI(title="MHC Transcriber", version="0.1.0", lifespan=lifespan)


class Segment(BaseModel):
    start: float
    end: float
    text: str


class Transcript(BaseModel):
    duration: float
    language: str
    segments: list[Segment]


def _transcribe(model: WhisperModel, audio: np.ndarray) -> Transcript:
    segments, info = model.transcribe(
        audio, language=LANGUAGE, vad_filter=True, condition_on_previous_text=False
    )
    return Transcript(
        duration=round(audio.size / SAMPLE_RATE, 2),
        language=info.language,
        segments=[
            Segment(start=round(s.start, 2), end=round(s.end, 2), text=s.text.strip())
            for s in segments
            if s.text.strip()
        ],
    )


@app.get("/healthz")
async def healthz() -> dict[str, Any]:
    return {"status": "ok", "model_loaded": _model is not None, "model": MODEL_NAME}


async def _body(request: Request) -> bytes:
    data = bytearray()
    async for block in request.stream():
        data += block
        if len(data) > MAX_BYTES:
            raise HTTPException(status_code=413, detail="too_large")
    return bytes(data)


@app.post("/transcribe")
async def transcribe(request: Request, max_seconds: Annotated[int, Query(ge=1)] = MAX_SECONDS) -> Transcript:
    global _waiting
    if _waiting >= MAX_WAITING:
        raise HTTPException(status_code=429, detail="busy")
    _waiting += 1
    try:
        data = await _body(request)
        model = await get_model()
        async with _work_lock:  # one recording at a time: CPU and memory bound
            started = time.perf_counter()
            try:
                audio = await asyncio.to_thread(decode, data, min(max_seconds, MAX_SECONDS))
            except TooLong as exc:
                raise HTTPException(status_code=422, detail="too_long") from exc
            except Unreadable as exc:
                raise HTTPException(status_code=422, detail="unreadable") from exc
            result = await asyncio.to_thread(_transcribe, model, audio)
    finally:
        _waiting -= 1
    log.info(
        "transcribed %.1fs of audio into %d segments in %.1fs",
        result.duration,
        len(result.segments),
        time.perf_counter() - started,
    )
    return result
