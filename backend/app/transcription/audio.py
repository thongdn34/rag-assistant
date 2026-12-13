"""Audio upload types, recognised by their magic bytes, and the duration of WAV files."""

import wave
from pathlib import Path

AUDIO_MIMES = ("audio/wav", "audio/mpeg", "audio/mp4", "audio/ogg", "audio/webm")


def sniff_audio(head: bytes) -> str | None:
    """The mime type of a WAV, MP3, M4A/MP4, Ogg or WebM file from its first 12 bytes."""
    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "audio/wav"
    if head[:3] == b"ID3" or (len(head) > 1 and head[0] == 0xFF and head[1] & 0xE6 == 0xE2):
        return "audio/mpeg"
    if head[4:8] == b"ftyp":
        return "audio/mp4"
    if head[:4] == b"OggS":
        return "audio/ogg"
    if head[:4] == b"\x1aE\xdf\xa3":
        return "audio/webm"
    return None


def wav_duration(path: Path) -> float | None:
    """Seconds of a PCM WAV file; None for anything else (the transcriber measures those)."""
    try:
        with wave.open(str(path), "rb") as audio:
            rate = audio.getframerate()
            return audio.getnframes() / rate if rate else None
    except (wave.Error, EOFError, OSError, RuntimeError):  # RuntimeError: a chunk size past the end
        return None
