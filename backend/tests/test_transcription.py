"""Audio sniffing, the mock transcriber and the client of the transcriber service (no network)."""

import struct
import wave
from pathlib import Path

import httpx
import pytest

from app.core.settings import get_settings
from app.transcription import (
    MockTranscriber,
    TranscriptionError,
    WhisperTranscriber,
    load_samples,
    sniff_audio,
    wav_duration,
)
from app.transcription.base import BUSY, UNAVAILABLE, UNREADABLE


def silence(path: Path, seconds: float) -> Path:
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(b"\x00\x00" * int(8000 * seconds))
    return path


def bad_chunk_wav() -> bytes:
    """A RIFF/WAVE whose LIST chunk claims to run past the end of the file."""
    fmt = struct.pack("<4sIHHIIHH", b"fmt ", 16, 1, 1, 8000, 16000, 2, 16)
    body = b"WAVE" + fmt + struct.pack("<4sI", b"LIST", 5000) + b"INFO"
    return struct.pack("<4sI", b"RIFF", len(body)) + body


def test_the_duration_of_a_malformed_wav_is_unknown(tmp_path: Path) -> None:
    path = tmp_path / "bad.wav"
    path.write_bytes(bad_chunk_wav())
    assert wav_duration(path) is None


@pytest.mark.parametrize(
    ("head", "mime"),
    [
        (b"RIFF\x00\x00\x00\x00WAVE", "audio/wav"),
        (b"ID3\x04\x00\x00\x00\x00\x00\x00\x00\x00", "audio/mpeg"),
        (b"\xff\xfb\x90\x00\x00\x00\x00\x00\x00\x00\x00\x00", "audio/mpeg"),
        (b"\x00\x00\x00\x20ftypM4A ", "audio/mp4"),
        (b"OggS\x00\x02\x00\x00\x00\x00\x00\x00", "audio/ogg"),
        (b"\x1aE\xdf\xa3\x9fB\x86\x81\x01B\xf7\x81", "audio/webm"),
        (b"RIFF\x00\x00\x00\x00AVI ", None),
        (b"#EXTM3U\n#EXT", None),  # a playlist could point ffmpeg at other files
        (b"%PDF-1.7\n%\xe2\xe3", None),
        (b"", None),
    ],
)
def test_sniff_audio(head: bytes, mime: str | None) -> None:
    assert sniff_audio(head) == mime


async def test_mock_transcriber(tmp_path: Path) -> None:
    seed_dir = get_settings().seed_dir
    (sample,) = load_samples(seed_dir)
    mock = MockTranscriber(seed_dir)

    known = await mock.transcribe(sample["audio_path"], max_seconds=600)
    assert [s.text for s in known.segments] == [s["text"] for s in sample["segments"]]
    assert known.provider == "mock"
    with pytest.raises(TranscriptionError, match="dài quá 0.5 phút"):
        await mock.transcribe(sample["audio_path"], max_seconds=30)

    other = silence(tmp_path / "other.wav", 2)
    assert wav_duration(other) == 2.0
    result = await mock.transcribe(other, max_seconds=600)
    assert len(result.segments) == 1 and "mô phỏng" in result.segments[0].text


def _service(status: int, body: object) -> httpx.MockTransport:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/transcribe" and request.url.params["max_seconds"] == "120"
        return httpx.Response(status, json=body)

    return httpx.MockTransport(handle)


async def test_whisper_client(tmp_path: Path) -> None:
    audio = silence(tmp_path / "a.wav", 1)
    body = {
        "duration": 1.0,
        "language": "vi",
        "segments": [{"start": 0, "end": 1, "text": " Xin chào "}, {"start": 1, "end": 1, "text": " "}],
    }
    client = WhisperTranscriber("http://transcriber:8300", transport=_service(200, body))
    result = await client.transcribe(audio, max_seconds=120)
    assert [s.text for s in result.segments] == ["Xin chào"] and result.provider == "whisper"

    for status, detail, message in (
        (422, "too_long", "dài quá 2 phút"),
        (422, "unreadable", UNREADABLE),
        (429, "busy", BUSY),
        (500, "boom", "Không chép lời được"),
    ):
        client = WhisperTranscriber("http://transcriber:8300", transport=_service(status, {"detail": detail}))
        with pytest.raises(TranscriptionError, match=message):
            await client.transcribe(audio, max_seconds=120)

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    client = WhisperTranscriber("http://transcriber:8300", transport=httpx.MockTransport(refuse))
    with pytest.raises(TranscriptionError, match=UNAVAILABLE):
        await client.transcribe(audio, max_seconds=120)
