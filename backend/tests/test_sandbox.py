"""Uploaded files are parsed in a child process: a file that needs too much memory or time fails on its own,
without touching this process."""

import asyncio
import errno
import io
import json
import sys
import zlib
from pathlib import Path
from typing import Any

import pytesseract  # pyright: ignore[reportMissingTypeStubs]
import pytest
from PIL import Image

from app.core.settings import Settings
from app.ingestion import sandbox, worker
from app.ingestion.extract import extract_pages_sync
from app.ingestion.sandbox import SandboxError, count_pdf_pages, extract_pages

SEED = Settings(_env_file=None).seed_dir  # pyright: ignore[reportCallIssue]
TEXT_PDF = SEED / "safety-plan-mhc-b.pdf"  # has a text layer: no Tesseract needed
LINUX = sys.platform == "linux"  # macOS does not enforce the memory limit


def _content_bomb(path: Path, megabytes: int) -> Path:
    """A well-formed one-page PDF of well under 1 MB whose content stream inflates to `megabytes` of path
    operators, each of which pdfium keeps as an object."""
    compressor = zlib.compressobj(9)
    chunk = b"0 0 m 1 1 l S\n" * 74_898  # about 1 MiB
    data = b"".join([compressor.compress(chunk) for _ in range(megabytes)] + [compressor.flush()])
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R >>",
        b"<< /Filter /FlateDecode /Length %d >>\nstream\n" % len(data) + data + b"\nendstream",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n%s\nendobj\n" % (number, body))
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    out.writelines(b"%010d 00000 n \n" % offset for offset in offsets)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref))
    path.write_bytes(out.getvalue())
    return path


async def test_the_child_returns_what_parsing_here_would(tmp_path: Path) -> None:
    pages = await extract_pages(TEXT_PDF, tmp_path)
    here = extract_pages_sync(TEXT_PDF)
    assert [(p.page_no, p.text, p.ocr_used) for p in pages] == [(p.page_no, p.text, p.ocr_used) for p in here]
    images = [(tmp_path / f"{p.page_no}.png").read_bytes() for p in pages]
    assert images == [p.image_png_bytes for p in here]
    assert await count_pdf_pages(TEXT_PDF) == len(pages)


def _fake_worker(monkeypatch: pytest.MonkeyPatch, script: str) -> None:
    """Run `script` (which gets OUT_DIR as its argument) in place of the parsing worker."""
    monkeypatch.setattr(
        sandbox,
        "_command",
        lambda mode, source, out_dir, memory: [sys.executable, "-c", script, str(out_dir)],
    )


async def test_page_images_are_handed_over_as_files_not_held_in_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A long PDF of photos within the upload limit has more than 512 MB of page PNGs."""
    size = 600 * 1024 * 1024
    _fake_worker(
        monkeypatch,
        "import json, sys; out = sys.argv[1]\n"
        f"open(out + '/1.png', 'wb').truncate({size})\n"
        "page = {'page_no': 1, 'text': '', 'ocr_used': False, 'ocr_confidence': None}\n"
        "open(out + '/result.json', 'w').write(json.dumps([page]))",
    )
    [page] = await extract_pages(TEXT_PDF, tmp_path / "pages")
    assert page.image_png_bytes == b""
    assert (tmp_path / "pages" / "1.png").stat().st_size == size


async def test_the_child_gets_no_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("ANTHROPIC_API_KEY", "DATABASE_URL", "JWT_SECRET", "ADMIN_PASSWORD", "SOME_NEW_SECRET"):
        monkeypatch.setenv(name, "probe-value")
    monkeypatch.setenv("TESSDATA_PREFIX", "/somewhere")
    _fake_worker(
        monkeypatch,
        "import json, os, sys; open(sys.argv[1] + '/result.json', 'w').write(json.dumps(dict(os.environ)))",
    )
    seen = await sandbox._run("count", TEXT_PDF, tmp_path, memory=0, seconds=30)  # pyright: ignore[reportPrivateUsage]
    assert "probe-value" not in json.dumps(seen)
    assert seen["TESSDATA_PREFIX"] == "/somewhere" and "PATH" in seen


async def test_failures_carry_a_vietnamese_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.7\nnot a pdf")
    with pytest.raises(SandboxError) as failed:
        await extract_pages(broken, tmp_path / "pages")
    assert failed.value.user_message == sandbox.UNREADABLE
    monkeypatch.setattr(sandbox, "INGEST_TIMEOUT_S", 0.05)
    with pytest.raises(SandboxError) as slow:
        await extract_pages(TEXT_PDF, tmp_path / "pages")
    assert slow.value.user_message == sandbox.TIMED_OUT
    _fake_worker(monkeypatch, "import os, signal; os.kill(os.getpid(), signal.SIGKILL)")
    monkeypatch.setattr(sandbox, "INGEST_TIMEOUT_S", 30)
    with pytest.raises(SandboxError) as killed:
        await extract_pages(TEXT_PDF, tmp_path / "pages")
    assert killed.value.user_message == sandbox.OUT_OF_MEMORY


async def test_a_failure_of_the_system_is_not_blamed_on_the_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scan = tmp_path / "scan.png"  # needs OCR
    Image.new("RGB", (60, 20), "white").save(scan)
    monkeypatch.setenv("PATH", str(tmp_path))  # no tesseract to be found
    with pytest.raises(SandboxError, match="TesseractNotFoundError") as missing:
        await extract_pages(scan, tmp_path / "pages")
    assert missing.value.user_message not in sandbox.FILE_ERRORS
    assert "tải lại sau" in missing.value.user_message
    # A worker that ends without saying why, and was not killed: a full disk, a broken installation.
    _fake_worker(monkeypatch, "raise SystemExit(1)")
    with pytest.raises(SandboxError) as silent:
        await extract_pages(scan, tmp_path / "pages")
    assert silent.value.user_message == missing.value.user_message


@pytest.mark.parametrize(
    ("failure", "exit_code"),
    [
        (OSError(errno.ENOSPC, "No space left on device"), 3),
        (pytesseract.TesseractError(-9, "killed"), 3),
        (MemoryError(), 4),
        (OSError("image file is truncated"), 1),  # Pillow: no errno, so it is about the file
        (ValueError("bad file"), 1),
    ],
)
def test_the_worker_says_whose_fault_it_was_even_when_it_cannot_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: Exception, exit_code: int
) -> None:
    def fail(source: Path, image_dir: Path) -> None:
        raise failure

    monkeypatch.setattr(worker, "_limit_memory", lambda limit: None)  # not for the test process
    monkeypatch.setattr(worker, "extract_pages_sync", fail)
    unwritable = tmp_path / "gone"  # as on a full disk, no report can be left
    assert worker.main(["0", "pages", str(TEXT_PDF), str(unwritable)]) == exit_code


@pytest.mark.parametrize("name", ["scan.jpg", "scan.png"])
async def test_a_damaged_image_is_the_files_fault(tmp_path: Path, name: str) -> None:
    path = tmp_path / name
    Image.new("RGB", (400, 400), "white").save(path)
    path.write_bytes(path.read_bytes()[: path.stat().st_size // 2])
    with pytest.raises(SandboxError) as damaged:
        await extract_pages(path, tmp_path / "pages")
    assert damaged.value.user_message == sandbox.UNREADABLE


async def test_a_broken_file_reports_why(tmp_path: Path) -> None:
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.7\nnot a pdf")
    with pytest.raises(SandboxError, match="PdfiumError"):
        await extract_pages(broken, tmp_path)
    with pytest.raises(SandboxError, match="PdfiumError"):
        await count_pdf_pages(broken)


async def test_a_file_that_takes_too_long_is_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox, "INGEST_TIMEOUT_S", 0.05)
    with pytest.raises(SandboxError, match="took more than"):
        await extract_pages(TEXT_PDF, tmp_path)


@pytest.mark.skipif(not LINUX, reason="the memory limit is enforced on Linux only")
async def test_a_file_that_needs_too_much_memory_fails_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bomb = _content_bomb(tmp_path / "bomb.pdf", 50)  # about 1 GB of page objects from a 0.1 MB file
    assert bomb.stat().st_size < 1024 * 1024
    monkeypatch.setattr(sandbox, "INGEST_MEMORY_BYTES", 384 * 1024 * 1024)
    with pytest.raises(SandboxError):
        await extract_pages(bomb, tmp_path)
    assert await extract_pages(TEXT_PDF, tmp_path), "an ordinary file still fits in the same limit"


async def test_files_are_parsed_one_at_a_time(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = asyncio.create_subprocess_exec
    running: list[asyncio.subprocess.Process] = []
    alive_at_start: list[int] = []

    async def counting_spawn(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        alive_at_start.append(sum(process.returncode is None for process in running))
        running.append(await spawn(*args, **kwargs))
        return running[-1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", counting_spawn)
    await asyncio.gather(*(extract_pages(TEXT_PDF, tmp_path / str(n)) for n in range(3)))
    assert alive_at_start == [0, 0, 0]
