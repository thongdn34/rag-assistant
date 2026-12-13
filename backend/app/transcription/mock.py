"""Deterministic transcriber for tests, CI and the keyless demo (`TRANSCRIBER_PROVIDER=mock`).

The sample recordings under `SEED_DIR/meetings/` (a `*.json` next to each audio file) come back with their
script; any other file gets one fixed line that says it was not transcribed.
"""

import asyncio
import json
from pathlib import Path
from typing import Any

from app.ingestion.pipeline import sha256_file
from app.transcription.audio import wav_duration
from app.transcription.base import Segment, Transcript, too_long

PLACEHOLDER = (
    "Đây là bản chép lời mô phỏng vì dịch vụ chép lời chưa được bật; nội dung không lấy từ tệp đã tải lên."
)


def load_samples(seed_dir: Path) -> list[dict[str, Any]]:
    """The sample meetings: each JSON plus the absolute path of its audio file under `audio_path`."""
    samples: list[dict[str, Any]] = []
    for path in sorted((seed_dir / "meetings").glob("*.json")):
        sample: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        audio = path.parent / str(sample["audio"])
        if audio.is_file():
            samples.append({**sample, "audio_path": audio})
    return samples


class MockTranscriber:
    def __init__(self, seed_dir: Path) -> None:
        self._seed_dir = seed_dir

    def _transcribe(self, path: Path, max_seconds: int) -> Transcript:
        digest = sha256_file(path)
        for sample in load_samples(self._seed_dir):
            if sha256_file(sample["audio_path"]) == digest:
                segments = [
                    Segment(float(s["start"]), float(s["end"]), str(s["text"])) for s in sample["segments"]
                ]
                duration = segments[-1].end if segments else 0.0
                break
        else:
            duration = wav_duration(path)
            segments = [Segment(0.0, duration or 0.0, PLACEHOLDER)]
        if duration is not None and duration > max_seconds:
            raise too_long(max_seconds)
        return Transcript(segments, duration, "mock")

    async def transcribe(self, path: Path, *, max_seconds: int) -> Transcript:
        return await asyncio.to_thread(self._transcribe, path, max_seconds)
