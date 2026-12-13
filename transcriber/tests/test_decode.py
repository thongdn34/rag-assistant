"""The decoder of the transcriber service, which reads untrusted audio. No model is loaded."""

import io
import os
from pathlib import Path

import av
import numpy as np
import pytest

from main import SAMPLE_RATE, TooLong, Unreadable, decode, demuxer

SEED_DIR = Path(os.environ.get("SEED_DIR") or Path(__file__).resolve().parents[2] / "data" / "seed")
ENCODINGS = {"mp3": ("mp3", "mp3"), "m4a": ("mp4", "aac"), "ogg": ("ogg", "libopus")}


def encode(kind: str, seconds: int, rate: int = 44_100, layout: str = "mono") -> bytes:
    """A recording of `seconds` of noisy tone."""
    container_format, codec = ENCODINGS[kind]
    buffer = io.BytesIO()
    noise = np.random.default_rng(0)
    channels = 2 if layout == "stereo" else 1
    with av.open(buffer, mode="w", format=container_format) as container:
        stream = container.add_stream(codec, rate=rate, layout=layout)
        for start in range(0, seconds * rate, 1024):
            time = np.arange(start, min(start + 1024, seconds * rate)) / rate
            wave = 0.3 * np.sin(2 * np.pi * 440 * time) + 0.05 * noise.standard_normal(time.size)
            samples = np.tile(wave.astype(np.float32), (channels, 1))
            frame = av.AudioFrame.from_ndarray(samples, format="fltp", layout=layout)
            frame.sample_rate = rate
            frame.pts = start
            container.mux(stream.encode(frame))
        container.mux(stream.encode(None))
    return buffer.getvalue()


def damaged(data: bytes, length: int = 2000) -> bytes:
    """`data` with random bytes written over its middle."""
    middle = len(data) // 2
    junk = np.random.default_rng(1).integers(0, 256, length, dtype=np.uint8).tobytes()
    return data[:middle] + junk + data[middle + length :]


def seconds_of(samples: np.ndarray) -> float:
    return samples.size / SAMPLE_RATE


@pytest.mark.parametrize(
    ("head", "name"),
    [
        (b"RIFF\x00\x00\x00\x00WAVE", "wav"),
        (b"ID3\x04\x00\x00\x00\x00\x00\x00", "mp3"),
        (b"\x00\x00\x00\x20ftypM4A ", "mp4"),
        (b"OggS\x00\x02", "ogg"),
        (b"\x1aE\xdf\xa3\x9f", "matroska"),
        (b"#EXTM3U\n#EXT", None),
        (b"", None),
    ],
)
def test_demuxer_by_magic_bytes(head: bytes, name: str | None) -> None:
    assert demuxer(head) == name


def test_the_seed_recording() -> None:
    audio = decode((SEED_DIR / "meetings" / "hop-giao-ban-mhc-a.m4a").read_bytes(), 600)
    assert audio.dtype == np.float32 and 70 < seconds_of(audio) < 72
    assert float(np.abs(audio).max()) <= 1.0


@pytest.mark.parametrize(
    "data",
    [
        b"#EXTM3U\n#EXTINF:1,\nfile:///etc/passwd\n",
        b"ID3\x04\x00\x00\x00\x00\x00\x00#EXTM3U\nhttp://127.0.0.1/a.ts\n",
        b"\x00\x00\x00\x20ftypM4A " + b"\x00" * 64,
    ],
)
def test_what_is_not_audio_is_unreadable(data: bytes) -> None:
    with pytest.raises(Unreadable):
        decode(data, 60)


def test_decoding_stops_at_the_limit() -> None:
    with pytest.raises(TooLong):
        decode(encode("m4a", 5), 4)


@pytest.mark.parametrize("kind", ["mp3", "m4a"])
def test_a_damaged_spot_does_not_drop_the_rest_of_the_recording(kind: str) -> None:
    data = encode(kind, 60)
    assert 59.5 < seconds_of(decode(data, 120)) < 60.5
    assert seconds_of(decode(damaged(data), 120)) > 55


@pytest.mark.parametrize(
    "padding",
    [b"\0" * 70_000, b"\0" * 500_000, np.random.default_rng(3).integers(0, 256, 100_000, np.uint8).tobytes()],
    ids=["zeros-70k", "zeros-500k", "junk-100k"],
)
def test_padding_behind_an_ogg_recording_is_the_end_of_the_file(padding: bytes) -> None:
    data = encode("ogg", 30, rate=48_000)
    assert seconds_of(decode(data + padding, 120)) == seconds_of(decode(data, 120))


@pytest.mark.parametrize("tail", [b"", b"\0" * 100_000], ids=["clean-end", "padded-end"])
def test_an_ogg_recording_damaged_in_the_middle_is_refused_not_cut_short(tail: bytes) -> None:
    data = encode("ogg", 60, rate=48_000)
    middle = len(data) // 2
    with pytest.raises(Unreadable):
        decode(data[:middle] + b"\0" * 100_000 + data[middle:] + tail, 120)


def test_joined_ogg_recordings_are_decoded_to_the_end() -> None:
    data = encode("ogg", 20, rate=48_000) + encode("ogg", 10, rate=48_000)
    assert seconds_of(decode(data + b"\0" * 100_000, 120)) > 29


def test_joined_recordings_are_decoded_to_the_end() -> None:
    assert seconds_of(decode(encode("mp3", 20) + encode("mp3", 10), 120)) > 29


def test_joined_recordings_of_different_formats_are_decoded_to_the_end() -> None:
    data = encode("mp3", 20) + encode("mp3", 10, rate=16_000, layout="stereo")
    assert seconds_of(decode(data, 120)) > 29


def test_a_file_damaged_all_over_is_refused_not_cut_short(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("main.MAX_BAD_PACKETS", 3, raising=False)
    data = bytearray(encode("m4a", 60))
    noise = np.random.default_rng(2)
    for start in range(len(data) // 4, len(data) // 2, 400):
        data[start : start + 100] = noise.integers(0, 256, 100, dtype=np.uint8).tobytes()
    with pytest.raises(Unreadable):
        decode(bytes(data), 120)
