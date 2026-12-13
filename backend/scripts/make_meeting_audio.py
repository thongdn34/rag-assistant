"""Speak the sample meeting scripts into audio files (macOS only: `say` voice + `afconvert`).

Reads every `data/seed/meetings/*.json`, synthesizes each segment with the script's Vietnamese voice, joins
them with a short pause into the `audio` file (AAC) and writes the segments' start/end times back into the
JSON. Offline; the meetings and people are fictional. The committed audio only needs regenerating when a
script changes: `python3 backend/scripts/make_meeting_audio.py`.
"""

import json
import subprocess
import tempfile
import wave
from pathlib import Path

SEED_DIR = Path(__file__).resolve().parents[2] / "data" / "seed" / "meetings"
RATE = 16_000
PAUSE_SECONDS = 0.7


def _say(text: str, voice: str, target: Path) -> bytes:
    subprocess.run(
        ["say", "-v", voice, "-o", str(target), "--data-format=LEI16@16000", "--", text], check=True
    )
    with wave.open(str(target), "rb") as audio:
        return audio.readframes(audio.getnframes())


def build(script: Path) -> None:
    sample = json.loads(script.read_text(encoding="utf-8"))
    pause = b"\x00\x00" * int(RATE * PAUSE_SECONDS)
    samples = bytearray()
    with tempfile.TemporaryDirectory() as tmp:
        for index, segment in enumerate(sample["segments"]):
            spoken = _say(segment["text"], sample["voice"], Path(tmp) / f"{index}.wav")
            segment["start"] = round(len(samples) / 2 / RATE, 2)
            samples += spoken
            segment["end"] = round(len(samples) / 2 / RATE, 2)
            samples += pause
        joined = Path(tmp) / "meeting.wav"
        with wave.open(str(joined), "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(RATE)
            audio.writeframes(bytes(samples))
        target = script.parent / sample["audio"]
        subprocess.run(
            ["afconvert", "-f", "m4af", "-d", "aac", "-b", "32000", str(joined), str(target)], check=True
        )
    lines = ",\n".join(f"    {json.dumps(s, ensure_ascii=False)}" for s in sample["segments"])
    header = {key: value for key, value in sample.items() if key != "segments"}
    head = json.dumps(header, ensure_ascii=False, indent=2).removesuffix("\n}")
    script.write_text(f'{head},\n  "segments": [\n{lines}\n  ]\n}}\n', encoding="utf-8")
    print(f"{target.name}: {len(samples) / 2 / RATE:.1f} s, {target.stat().st_size // 1024} KB")


def main() -> None:
    for script in sorted(SEED_DIR.glob("*.json")):
        build(script)


if __name__ == "__main__":
    main()
