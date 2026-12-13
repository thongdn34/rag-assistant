"""Parse uploaded files outside the api process.

A small file can make the PDF or image decoder allocate gigabytes (a huge embedded image, a compressed
content or object stream) or run for minutes, whatever the page size says. So every parse runs in a child
process (`app.ingestion.worker`) with a memory limit (Linux) and a time limit, one at a time: such a file
fails as a document error instead of taking the api down, and several of them cannot add up.

The child gets only the environment variables parsing needs, not the API key or the database URL. That keeps
them out of its memory and of Tesseract's, but it is not isolation: the child runs as the same user.
"""

import asyncio
import json
import os
import shutil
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

EXIT_FILE = 1
"""Exit code of the worker: the file cannot be processed."""
EXIT_SYSTEM = 3
"""Not the file's fault: the operating system (disk, permissions) or Tesseract failed."""
EXIT_MEMORY = 4
"""The memory limit was reached."""

UNREADABLE = "Không đọc được nội dung tệp (tệp hỏng, không đúng định dạng hoặc quá phức tạp)."
TIMED_OUT = "Xử lý tệp mất quá nhiều thời gian. Hãy tách tệp thành các phần nhỏ hơn rồi tải lại."
OUT_OF_MEMORY = "Tệp cần quá nhiều bộ nhớ để xử lý. Hãy giảm độ phân giải ảnh hoặc tách tệp rồi tải lại."
TOO_MUCH_TEXT = "Tệp PDF chứa quá nhiều văn bản. Hãy tách tệp thành các phần nhỏ hơn rồi tải lại."
IMAGE_TOO_LARGE = (
    "Tệp PDF có ảnh quá lớn, không đọc được đầy đủ nội dung. Hãy giảm độ phân giải ảnh rồi tải lại."
)
PAGES_TOO_LARGE = "Ảnh các trang của tệp quá lớn để lưu. Hãy tách tệp thành các phần nhỏ hơn rồi tải lại."
SYSTEM_FAILURE = "Hệ thống gặp lỗi khi xử lý tệp. Vui lòng tải lại sau."
FILE_ERRORS = frozenset(
    {UNREADABLE, TIMED_OUT, OUT_OF_MEMORY, TOO_MUCH_TEXT, IMAGE_TOO_LARGE, PAGES_TOO_LARGE}
)
"""The `documents.error` values that mean the file itself cannot be processed."""
_WORKER_ERRORS = {
    "TooMuchTextError": TOO_MUCH_TEXT,
    "EmbeddedImageTooLargeError": IMAGE_TOO_LARGE,
    "PageImagesTooLargeError": PAGES_TOO_LARGE,
}

_CHILD_ENV = (
    "PATH",
    "PYTHONPATH",
    "PYTHONDONTWRITEBYTECODE",
    "TMPDIR",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "TESSDATA_PREFIX",
    "OMP_THREAD_LIMIT",
)

_BACKEND_DIR = Path(__file__).resolve().parents[2]
Mode = Literal["pages", "count"]


class SandboxError(RuntimeError):
    """The file could not be parsed within the limits. The message is technical (safe to log);
    `user_message` is what the document shows."""

    def __init__(self, message: str, user_message: str = UNREADABLE) -> None:
        super().__init__(message)
        self.user_message = user_message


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
            env={name: os.environ[name] for name in _CHILD_ENV if name in os.environ},
            stdout=asyncio.subprocess.DEVNULL,
            start_new_session=True,  # its own group, so Tesseract goes with it
        )
        try:
            async with asyncio.timeout(seconds):
                code = await process.wait()
        except TimeoutError as exc:
            message = f"reading the file took more than {seconds:.0f} seconds"
            raise SandboxError(message, TIMED_OUT) from exc
        finally:
            if process.returncode != 0:  # timed out, cancelled or failed: leave nothing running
                with suppress(ProcessLookupError, PermissionError):
                    os.killpg(process.pid, signal.SIGKILL)
                await process.wait()
    if code != 0:
        raise _failure(code, out_dir / "error.txt")
    return json.loads((out_dir / "result.json").read_text(encoding="utf-8"))


def _failure(code: int, report: Path) -> SandboxError:
    """Why the worker ended with `code`, from the code and the reason it left in `report`, if any."""
    reason = report.read_text(encoding="utf-8", errors="replace") if report.is_file() else ""
    # Killed or aborted (a negative code) before it could say anything: the memory limit, in practice.
    if code < 0 or code == EXIT_MEMORY:
        return SandboxError(reason or f"reading the file needs too much memory (exit {code})", OUT_OF_MEMORY)
    if code == EXIT_FILE and reason:
        return SandboxError(reason, _WORKER_ERRORS.get(reason.partition(":")[0], UNREADABLE))
    # The worker blames the system, or ended without a report (it did not start, or the disk is full).
    return SandboxError(reason or f"the worker failed without a reason (exit {code})", SYSTEM_FAILURE)


def _move_images(out_dir: Path, image_dir: Path, pages: list[PageContent]) -> None:
    """One file at a time, so the api never holds the images in memory."""
    image_dir.mkdir(parents=True, exist_ok=True)
    for page in pages:
        name = f"{int(page.page_no)}.png"
        shutil.move(out_dir / name, image_dir / name)


async def extract_pages(path: Path, image_dir: Path) -> list[PageContent]:
    """Every page of a PDF (text layer or OCR) or the one OCR'd page of a PNG/JPEG. The viewer images are
    left in `image_dir` as `<page_no>.png`, only when the whole file was read."""
    seconds = DEMO_INGEST_TIMEOUT_S if get_settings().public_demo else INGEST_TIMEOUT_S
    with tempfile.TemporaryDirectory(prefix="ingest-") as name:
        out_dir = Path(name)
        result = await _run("pages", path, out_dir, memory=INGEST_MEMORY_BYTES, seconds=seconds)
        pages = [PageContent(**page) for page in result]
        await asyncio.to_thread(_move_images, out_dir, image_dir, pages)
    return pages


async def count_pdf_pages(path: Path) -> int:
    """Page count of a PDF. Opening a file can already inflate its compressed object streams."""
    with tempfile.TemporaryDirectory(prefix="count-") as name:
        count = await _run("count", path, Path(name), memory=COUNT_MEMORY_BYTES, seconds=COUNT_TIMEOUT_S)
    return int(count)
