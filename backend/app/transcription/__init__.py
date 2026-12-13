"""Speech to text (`TRANSCRIBER_PROVIDER`): `mock` (offline) or `whisper` (the transcriber service)."""

from app.core.settings import Settings, get_settings
from app.transcription.audio import AUDIO_MIMES, sniff_audio, wav_duration
from app.transcription.base import (
    Segment,
    Transcriber,
    Transcript,
    TranscriptionError,
    is_file_error,
    too_long,
)
from app.transcription.mock import MockTranscriber, load_samples
from app.transcription.whisper import WhisperTranscriber


def get_transcriber(settings: Settings | None = None) -> Transcriber:
    settings = settings or get_settings()
    if settings.transcriber_provider == "whisper":
        return WhisperTranscriber(settings.transcriber_url)
    return MockTranscriber(settings.seed_dir)


__all__ = [
    "AUDIO_MIMES",
    "MockTranscriber",
    "Segment",
    "Transcriber",
    "Transcript",
    "TranscriptionError",
    "WhisperTranscriber",
    "get_transcriber",
    "is_file_error",
    "load_samples",
    "sniff_audio",
    "too_long",
    "wav_duration",
]
