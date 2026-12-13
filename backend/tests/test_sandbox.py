"""Uploaded files are parsed in a child process: a file that needs too much memory or time fails on its own,
without touching this process."""

import asyncio
import io
import sys
import zlib
from pathlib import Path
from typing import Any

import pytest

from app.core.settings import Settings
from app.ingestion import sandbox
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


async def test_the_child_returns_what_parsing_here_would() -> None:
    pages = await extract_pages(TEXT_PDF)
    assert pages == extract_pages_sync(TEXT_PDF)
    assert await count_pdf_pages(TEXT_PDF) == len(pages)


async def test_a_broken_file_reports_why(tmp_path: Path) -> None:
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.7\nnot a pdf")
    with pytest.raises(SandboxError, match="PdfiumError"):
        await extract_pages(broken)
    with pytest.raises(SandboxError, match="PdfiumError"):
        await count_pdf_pages(broken)


async def test_a_file_that_takes_too_long_is_stopped(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sandbox, "INGEST_TIMEOUT_S", 0.05)
    with pytest.raises(SandboxError, match="took more than"):
        await extract_pages(TEXT_PDF)


@pytest.mark.skipif(not LINUX, reason="the memory limit is enforced on Linux only")
async def test_a_file_that_needs_too_much_memory_fails_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bomb = _content_bomb(tmp_path / "bomb.pdf", 50)  # about 1 GB of page objects from a 0.1 MB file
    assert bomb.stat().st_size < 1024 * 1024
    monkeypatch.setattr(sandbox, "INGEST_MEMORY_BYTES", 384 * 1024 * 1024)
    with pytest.raises(SandboxError):
        await extract_pages(bomb)
    assert await extract_pages(TEXT_PDF), "an ordinary file still fits in the same limit"


async def test_files_are_parsed_one_at_a_time(monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = asyncio.create_subprocess_exec
    running: list[asyncio.subprocess.Process] = []
    alive_at_start: list[int] = []

    async def counting_spawn(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
        alive_at_start.append(sum(process.returncode is None for process in running))
        running.append(await spawn(*args, **kwargs))
        return running[-1]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", counting_spawn)
    await asyncio.gather(*(extract_pages(TEXT_PDF) for _ in range(3)))
    assert alive_at_start == [0, 0, 0]
