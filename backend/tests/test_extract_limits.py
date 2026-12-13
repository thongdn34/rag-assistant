"""Extraction memory bounds: the pixels of a page or image come from the file, so they are capped."""

import io
import struct
import weakref
import zlib
from pathlib import Path

import pypdfium2 as pdfium  # pyright: ignore[reportMissingTypeStubs]
import pytest
from PIL import Image

from app.core.settings import Settings
from app.ingestion import extract
from app.ingestion.extract import (
    MAX_OCR_PX,
    MAX_VIEW_PX,
    OCR_WORKERS,
    ImageTooLargeError,
    TooMuchTextError,
    check_image_size,
    extract_image_page,
    extract_pdf_pages,
)

SEED = Settings(_env_file=None).seed_dir  # pyright: ignore[reportCallIssue]
OcrResults = list[tuple[str, float | None]]


def _blank_pdf(path: Path, sizes: list[tuple[float, float]]) -> Path:
    pdf = pdfium.PdfDocument.new()
    for width, height in sizes:
        pdf.new_page(width, height)
    pdf.save(path)
    pdf.close()
    return path


def _png_header(path: Path, width: int, height: int) -> Path:
    """A few dozen bytes that declare `width` x `height` pixels (no pixel data to decode)."""

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", b"") + chunk(b"IEND", b"")
    )
    return path


def test_huge_pages_are_scaled_down_and_ocrd_in_batches(tmp_path: Path) -> None:
    count = OCR_WORKERS + 2
    path = _blank_pdf(tmp_path / "huge.pdf", [(2000, 2000)] * count)  # 8334 px a side at 300 dpi
    batches: list[int] = []
    sizes: list[tuple[int, int]] = []
    seen: list[weakref.ref[Image.Image]] = []

    def fake_ocr(images: list[Image.Image]) -> OcrResults:
        assert not [ref for ref in seen if ref() is not None], "bitmaps of an earlier batch are still held"
        batches.append(len(images))
        sizes.extend(image.size for image in images)
        seen.extend(weakref.ref(image) for image in images)
        return [("", None) for _ in images]

    pages = extract_pdf_pages(path, ocr=fake_ocr)

    assert [p.page_no for p in pages] == list(range(1, count + 1))
    assert max(batches) <= OCR_WORKERS and sum(batches) == count
    assert all(max(size) <= MAX_OCR_PX + 1 for size in sizes), sizes
    with Image.open(io.BytesIO(pages[0].image_png_bytes)) as view:
        assert max(view.size) <= MAX_VIEW_PX + 1


def test_office_page_sizes_render_at_full_resolution(tmp_path: Path) -> None:
    path = _blank_pdf(tmp_path / "a4-a3.pdf", [(595, 842), (842, 1191)])
    sizes: list[tuple[int, int]] = []

    def fake_ocr(images: list[Image.Image]) -> OcrResults:
        sizes.extend(image.size for image in images)
        return [("", None) for _ in images]

    pages = extract_pdf_pages(path, ocr=fake_ocr)
    assert sizes == [(2480, 3509), (3509, 4963)]  # exactly 300 dpi
    with Image.open(io.BytesIO(pages[0].image_png_bytes)) as view:
        assert view.size == (1240, 1755)  # exactly 150 dpi


def test_a_pdf_with_too_much_text_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(extract, "MAX_TEXT_CHARS", 100)
    path = SEED / "safety-plan-mhc-b.pdf"  # has a text layer
    with pytest.raises(TooMuchTextError):
        extract_pdf_pages(path, ocr=lambda images: [("", None) for _ in images])


def test_oversized_image_is_refused_from_its_header(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def no_ocr(image: Image.Image) -> tuple[str, float | None]:
        raise AssertionError("an oversized image must not be decoded")

    monkeypatch.setattr(extract, "ocr_image", no_ocr)
    for width, height in ((9000, 9000), (20000, 20000)):  # above our limit; above Pillow's own
        path = _png_header(tmp_path / f"{width}.png", width, height)
        with pytest.raises(ImageTooLargeError):
            check_image_size(path)
        with pytest.raises(ImageTooLargeError):
            extract_image_page(path)


@pytest.mark.parametrize(("size", "expected"), [((2480, 3508), (2480, 3508)), ((6000, 3000), (2500, 5000))])
def test_image_uploads_are_bounded_for_ocr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, size: tuple[int, int], expected: tuple[int, int]
) -> None:
    exif = Image.Exif()
    if size != expected:
        exif[0x0112] = 6  # EXIF orientation: rotate 90 degrees
    path = tmp_path / "scan.jpg"
    Image.new("RGB", size, "white").save(path, exif=exif)
    seen: list[tuple[int, int]] = []

    def fake_ocr(image: Image.Image) -> tuple[str, float | None]:
        seen.append(image.size)
        return "", None

    monkeypatch.setattr(extract, "ocr_image", fake_ocr)
    [page] = extract_image_page(path)
    assert seen == [expected]
    with Image.open(io.BytesIO(page.image_png_bytes)) as view:
        assert max(view.size) == MAX_VIEW_PX
