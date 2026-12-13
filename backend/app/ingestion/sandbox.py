"""Parse uploaded files outside the api process.

A small file can make the PDF or image decoder allocate gigabytes (a huge embedded image, a compressed
content or object stream) or run for minutes, whatever the page size says. So every parse runs in a child
process (`app.ingestion.worker`) with a memory limit (Linux) and a time limit, one at a time: such a file
fails as a document error instead of taking the api down, and several of them cannot add up.
"""

import asyncio
import json
import os
import signal
import sys
import tempfile
import weakref
from contextlib import suppress
from pathlib import Path
from typing import Any, Literal

from app.core.settings import get_settings
from app.ingestion.extract import PageContent

INGEST_MEMORY_BYTES = 1536 * 1024 * 1024
"""Enough for the largest accepted image (50 million pixels needs about 0.6 GB) with a wide margin."""
COUNT_MEMORY_BYTES = 512 * 1024 * 1024
INGEST_TIMEOUT_S = 900.0
DEMO_INGEST_TIMEOUT_S = 180.0
"""Public demo (at most 10 pages): shorter, because the other uploads wait behind a slow one."""
COUNT_TIMEOUT_S = 30.0
MAX_IMAGES_BYTES = 512 * 1024 * 1024
"""Page PNGs of one document that the api is willing to hold while storing them."""

_BACKEND_DIR = Path(__file__).resolve().parents[2]
Mode = Literal["pages", "count"]


class SandboxError(RuntimeError):
    """The file could not be parsed within the limits. The message is safe to store and log."""


# Counting pages has a slot of its own, so that an upload never waits behind a long OCR job.
_slots: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[Mode, asyncio.Semaphore]]" = (
    weakref.WeakKeyDictionary()
)


def _slot(mode: Mode) -> asyncio.Semaphore:
    slots = _slots.setdefault(asyncio.get_running_loop(), {})
    return slots.setdefault(mode, asyncio.Semaphore(1))


def _command(mode: Mode, source: Path, out_dir: Path, memory: int) -> list[str]:
    # Absolute: the worker runs in another directory, and DATA_DIR may be relative.
    return [
        sys.executable,
        "-m",
        "app.ingestion.worker",
        str(memory),
        mode,
        str(source.absolute()),
        str(out_dir),
    ]


async def _run(mode: Mode, source: Path, out_dir: Path, *, memory: int, seconds: float) -> Any:
    """Run the worker on `source` → the content of its `result.json`."""
    async with _slot(mode):
        process = await asyncio.create_subprocess_exec(
            *_command(mode, source, out_dir, memory),
            cwd=_BACKEND_DIR,
            stdout=asyncio.subprocess.DEVNULL,
            start_new_session=True,  # its own group, so Tesseract goes with it
        )
        try:
            async with asyncio.timeout(seconds):
                code = await process.wait()
        except TimeoutError as exc:
            raise SandboxError(f"reading the file took more than {seconds:.0f} seconds") from exc
        finally:
            if process.returncode != 0:  # timed out, cancelled or failed: leave nothing running
                with suppress(ProcessLookupError, PermissionError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.wait()
    if code != 0:
        error = out_dir / "error.txt"
        reason = error.read_text(encoding="utf-8") if error.is_file() else ""
        raise SandboxError(reason or f"reading the file needs too much memory (worker exit {code})")
    return json.loads((out_dir / "result.json").read_text(encoding="utf-8"))


def _load_pages(out_dir: Path, pages: list[dict[str, Any]]) -> list[PageContent]:
    images = [out_dir / f"{int(page['page_no'])}.png" for page in pages]
    if sum(image.stat().st_size for image in images) > MAX_IMAGES_BYTES:
        raise SandboxError("the page images of this file are too large")
    return [
        PageContent(**page, image_png_bytes=image.read_bytes())
        for page, image in zip(pages, images, strict=True)
    ]


async def extract_pages(path: Path) -> list[PageContent]:
    """Every page of a PDF (text layer or OCR) or the one OCR'd page of a PNG/JPEG."""
    seconds = DEMO_INGEST_TIMEOUT_S if get_settings().public_demo else INGEST_TIMEOUT_S
    with tempfile.TemporaryDirectory(prefix="ingest-") as name:
        out_dir = Path(name)
        pages = await _run("pages", path, out_dir, memory=INGEST_MEMORY_BYTES, seconds=seconds)
        return await asyncio.to_thread(_load_pages, out_dir, pages)


async def count_pdf_pages(path: Path) -> int:
    """Page count of a PDF. Opening a file can already inflate its compressed object streams."""
    with tempfile.TemporaryDirectory(prefix="count-") as name:
        count = await _run("count", path, Path(name), memory=COUNT_MEMORY_BYTES, seconds=COUNT_TIMEOUT_S)
    return int(count)
