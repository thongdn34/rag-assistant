"""Extraction memory bounds: the pixels of a page or image come from the file, so they are capped."""

import io
import struct
import sys
import weakref
import zlib
from pathlib import Path
from typing import cast

import pypdfium2 as pdfium  # pyright: ignore[reportMissingTypeStubs]
import pytest
from PIL import Image

from app.core.settings import Settings
from app.ingestion import extract, sandbox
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


def _zeros(size: int) -> bytes:
    compressor = zlib.compressobj(1)
    block = bytes(1 << 20)
    parts = [compressor.compress(block[: min(size - at, len(block))]) for at in range(0, size, len(block))]
    return b"".join([*parts, compressor.flush()])


def _image_cell(n: int) -> tuple[int, int]:
    """Bottom left corner, in points, of the 30-point square where the n-th image is drawn."""
    return 20 + (n % 16) * 35, 20 + (n // 16) * 35


def _pdf_with_images(path: Path, images: list[tuple[int, int]], *, deep: bool | None = None) -> Path:
    """A one-page PDF drawing images that *declare* these sizes (their data is a few bytes).

    With `deep` set they carry real data for one size: black RGB pictures, and for `deep=True` 16 bits a
    channel with an opaque 16-bit soft mask, the costliest kind to draw that was measured.
    """
    data = zlib.compress(b"\0" * 16)
    per_image = 2 if deep else 1
    color, bits, mask = b"/DeviceGray", 8, b""
    if deep is not None:
        [(width, height)] = set(images)
        color, bits = b"/DeviceRGB", 16 if deep else 8
        data = _zeros(width * height * 3 * bits // 8)
        if deep:
            compressor = zlib.compressobj(1)
            rows = [compressor.compress(b"\xff" * (width * 2)) for _ in range(height)]
            mask = b"".join([*rows, compressor.flush()])
    names = b" ".join(b"/Im%d %d 0 R" % (n, 5 + n * per_image) for n in range(len(images)))
    content = b"".join(
        b"q 30 0 0 30 %d %d cm /Im%d Do Q\n" % (*_image_cell(n), n) for n in range(len(images))
    )
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R "
        b"/Resources << /XObject << " + names + b" >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream",
    ]
    for width, height in images:
        soft = b"/SMask %d 0 R " % (len(objects) + 2) if mask else b""
        head = (
            b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace %s "
            b"/BitsPerComponent %d %s/Filter /FlateDecode /Length %d >>"
            % (width, height, color, bits, soft, len(data))
        )
        objects.append(head + b"\nstream\n" + data + b"\nendstream")
        if mask:
            head = (
                b"<< /Type /XObject /Subtype /Image /Width %d /Height %d /ColorSpace /DeviceGray "
                b"/BitsPerComponent 16 /Filter /FlateDecode /Length %d >>" % (width, height, len(mask))
            )
            objects.append(head + b"\nstream\n" + mask + b"\nendstream")
    out = io.BytesIO()
    out.write(b"%PDF-1.7\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n%s\nendobj\n" % (number, body))
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    out.writelines(b"%010d 00000 n \n" % offset for offset in offsets)
    out.write(b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref))
    path.write_bytes(out.getvalue())
    return path


def _no_ocr(images: list[Image.Image]) -> OcrResults:
    return [("", None) for _ in images]


@pytest.mark.parametrize(
    "images",
    [
        [(30000, 30000)],  # pdfium drops this one without an error: the page came out blank
        [(11000, 11000), (11000, 11000)],  # each fits, together they are over the page's budget
        [(4400, 4400)] * 48,  # 929 million pixels in pictures of ordinary size: 22 of them were left out
    ],
)
def test_a_pdf_with_images_too_large_to_decode_is_refused(
    tmp_path: Path, images: list[tuple[int, int]]
) -> None:
    path = _pdf_with_images(tmp_path / "large.pdf", images)
    with pytest.raises(extract.EmbeddedImageTooLargeError):
        extract_pdf_pages(path, ocr=_no_ocr)


@pytest.mark.parametrize("images", [[(9933, 14043)], [(1000, 1000)] * 150])  # an A0 scan at 300 dpi; tiles
def test_ordinary_embedded_images_are_accepted(tmp_path: Path, images: list[tuple[int, int]]) -> None:
    path = _pdf_with_images(tmp_path / "ok.pdf", images)
    assert len(extract_pdf_pages(path, ocr=_no_ocr)) == 1


@pytest.mark.skipif(sys.platform != "linux", reason="the memory limit is enforced on Linux only")
@pytest.mark.parametrize(
    ("count", "deep", "may_refuse"),
    [
        (48, False, True),  # over the budget: pdfium had drawn 26 of these and reported nothing
        (10, True, False),  # within the budget, in the costliest format: it has to fit
    ],
)
async def test_the_images_of_a_page_are_all_drawn_or_the_file_is_refused(
    tmp_path: Path, count: int, deep: bool, may_refuse: bool
) -> None:
    path = _pdf_with_images(tmp_path / "many.pdf", [(4400, 4400)] * count, deep=deep)
    try:
        await sandbox.extract_pages(path, tmp_path / "pages")
    except sandbox.SandboxError as exc:
        assert may_refuse and exc.user_message == sandbox.IMAGE_TOO_LARGE, exc
        return
    with Image.open(tmp_path / "pages" / "1.png") as opened:
        view = opened.convert("L")
    scale = view.height / 842
    centres = [(x + 15, y + 15) for x, y in (_image_cell(n) for n in range(count))]
    drawn = sum(cast(int, view.getpixel((int(x * scale), int((842 - y) * scale)))) < 128 for x, y in centres)
    assert drawn == count


def test_page_images_are_written_as_they_are_rendered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _blank_pdf(tmp_path / "pages.pdf", [(200, 200)] * 3)
    written_at_ocr: list[int] = []

    def fake_ocr(images: list[Image.Image]) -> OcrResults:
        written_at_ocr.append(len(list(tmp_path.glob("*.png"))))
        return _no_ocr(images)

    pages = extract_pdf_pages(path, ocr=fake_ocr, image_dir=tmp_path)
    assert written_at_ocr == [3]
    assert [page.image_png_bytes for page in pages] == [b""] * 3
    assert sorted(p.name for p in tmp_path.glob("*.png")) == ["1.png", "2.png", "3.png"]

    monkeypatch.setattr(extract, "MAX_IMAGES_BYTES", (tmp_path / "1.png").stat().st_size)  # room for one
    (tmp_path / "bounded").mkdir()
    with pytest.raises(extract.PageImagesTooLargeError):
        extract_pdf_pages(path, ocr=_no_ocr, image_dir=tmp_path / "bounded")
    assert len(list((tmp_path / "bounded").iterdir())) == 1, "it stops at the page that crosses the bound"
