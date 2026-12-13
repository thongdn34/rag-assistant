"""Per-page text extraction: PDF text layer via pypdfium2, Tesseract OCR (`vie+eng`) for pages without one.

Pure CPU/subprocess work. The api never runs it in its own process:
`app.ingestion.sandbox.extract_pages` runs it in a child with memory and time limits. pdfium is not
thread-safe, so all pdfium calls for one document happen in a single thread; only the Tesseract subprocesses
run in parallel.

What we allocate ourselves is bounded: a rendered page is at most `MAX_VIEW_PX` (viewer) / `MAX_OCR_PX` (OCR)
on its longest side, at most `OCR_WORKERS` OCR bitmaps exist at a time, images above `MAX_IMAGE_PIXELS` are
refused and a PDF may carry at most `MAX_TEXT_CHARS` of text. What the decoders allocate while reading a file
(embedded images, compressed streams) is not bounded here; only the child process's limit does that.
"""

import io
import os
import threading
from collections import defaultdict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pypdfium2 as pdfium  # pyright: ignore[reportMissingTypeStubs]
import pytesseract  # pyright: ignore[reportMissingTypeStubs]
from PIL import Image, ImageOps

from app.core.text import tidy_text

MIN_TEXT_CHARS = 30
"""A page whose text layer has fewer non-space characters than this is OCR'd."""
VIEW_DPI = 150
OCR_DPI = 300
OCR_LANG = "vie+eng"
OCR_WORKERS = 4
MAX_VIEW_PX = 2000
"""Longest side of the stored viewer PNG. An A4 page at 150 dpi (1754 px) is not scaled down."""
MAX_OCR_PX = 5000
"""Longest side of the image given to Tesseract. A4 and A3 pages at 300 dpi (3508, 4961 px) fit."""
MAX_IMAGE_PIXELS = 50_000_000
"""Largest accepted PNG/JPEG upload (an A4 scan at 600 dpi is 35 million pixels)."""
MAX_TEXT_CHARS = 5_000_000
"""Most text-layer characters one PDF may carry (over 1000 dense pages): all of it is chunked and embedded."""
_PDFIUM_LOCK = threading.Lock()
"""pdfium is not thread-safe, so every use of it holds this lock."""

PDF_MIME = "application/pdf"
PNG_MIME = "image/png"
JPEG_MIME = "image/jpeg"
SUPPORTED_MIMES = (PDF_MIME, PNG_MIME, JPEG_MIME)


class UnsupportedFileError(ValueError):
    """The bytes are not a PDF, PNG or JPEG."""


class ImageTooLargeError(ValueError):
    """The image declares more than `MAX_IMAGE_PIXELS` pixels."""


class TooMuchTextError(ValueError):
    """The text layer of a PDF holds more than `MAX_TEXT_CHARS` characters."""


@dataclass(frozen=True, slots=True)
class PageContent:
    page_no: int
    """1-based."""
    text: str
    ocr_used: bool
    ocr_confidence: float | None
    """Mean Tesseract word confidence scaled to 0–1 (None when the text layer was used)."""
    image_png_bytes: bytes
    """Page rendered at ~150 dpi for the page viewer."""


def sniff_mime(head: bytes) -> str | None:
    """MIME type from magic bytes (the client-supplied content type is not trusted)."""
    if head.startswith(b"%PDF-"):
        return PDF_MIME
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return PNG_MIME
    if head.startswith(b"\xff\xd8\xff"):
        return JPEG_MIME
    return None


def non_space_len(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


def _png_bytes(image: Image.Image) -> bytes:
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return buf.getvalue()


def ocr_image(image: Image.Image) -> tuple[str, float | None]:
    """OCR one image → (tidied text with line/paragraph breaks, mean word confidence 0–1 or None)."""
    data = cast(
        dict[str, list[object]],
        pytesseract.image_to_data(  # pyright: ignore[reportUnknownMemberType]
            image.convert("L"), lang=OCR_LANG, output_type=pytesseract.Output.DICT
        ),
    )
    lines: dict[tuple[int, int, int], list[str]] = defaultdict(list)
    confidences: list[float] = []
    for i, raw_word in enumerate(data.get("text", [])):
        word = str(raw_word).strip()
        if not word:
            continue
        key = (int(str(data["block_num"][i])), int(str(data["par_num"][i])), int(str(data["line_num"][i])))
        lines[key].append(word)
        try:
            conf = float(str(data["conf"][i]))
        except ValueError:
            continue
        if conf >= 0:
            confidences.append(conf)
    parts: list[str] = []
    previous_par: tuple[int, int] | None = None
    for key in sorted(lines):
        par = key[:2]
        if previous_par is not None:
            parts.append("\n\n" if par != previous_par else "\n")
        parts.append(" ".join(lines[key]))
        previous_par = par
    mean = round(sum(confidences) / len(confidences) / 100.0, 4) if confidences else None
    return tidy_text("".join(parts)), mean


def _ocr_many(images: list[Image.Image]) -> list[tuple[str, float | None]]:
    if len(images) <= 1:
        return [ocr_image(img) for img in images]
    # Tesseract is a subprocess per call; run a few in parallel, each single-threaded.
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")
    with ThreadPoolExecutor(max_workers=min(OCR_WORKERS, len(images))) as pool:
        return list(pool.map(ocr_image, images))


def _render(page: pdfium.PdfPage, dpi: int, max_px: int, *, grayscale: bool = False) -> Image.Image:
    """Render at `dpi`, scaled down when the longest side would exceed `max_px`.

    The page size is whatever the file says (a few hundred bytes can declare a 5 m page), so it must not
    decide how much memory the bitmap takes.
    """
    # pypdfium2's render() is only partially annotated (scale: int, Unknown return); fractional scales work.
    render = cast(Callable[..., Any], page.render)  # pyright: ignore[reportUnknownMemberType]
    scale = min(dpi / 72, max_px / max(page.get_size()))
    bitmap = render(scale=scale, grayscale=grayscale)
    try:
        return cast(Image.Image, bitmap.to_pil()).copy()
    finally:
        bitmap.close()


OcrMany = Callable[[list[Image.Image]], list[tuple[str, float | None]]]


def count_pages(path: Path, mime: str) -> int:
    """Number of pages of a PDF; an image is one page."""
    if mime != PDF_MIME:
        return 1
    with _PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(str(path))
        try:
            return len(pdf)
        finally:
            pdf.close()


def extract_pdf_pages(path: Path, ocr: OcrMany = _ocr_many) -> list[PageContent]:
    texts: list[str] = []
    views: list[bytes] = []
    ocr_results: dict[int, tuple[str, float | None]] = {}
    pending: dict[int, Image.Image] = {}

    def run_ocr() -> None:
        """OCR the waiting pages and drop their bitmaps (outside the pdfium lock)."""
        if pending:
            ocr_results.update(zip(pending, ocr(list(pending.values())), strict=True))
            pending.clear()

    with _PDFIUM_LOCK:
        pdf = pdfium.PdfDocument(str(path))
        page_count = len(pdf)
    chars = 0
    try:
        for index in range(page_count):
            with _PDFIUM_LOCK:
                text, view, ocr_input = _read_page(pdf, index)
            chars += len(text)
            if chars > MAX_TEXT_CHARS:
                raise TooMuchTextError(f"the PDF holds more than {MAX_TEXT_CHARS} characters of text")
            texts.append(text)
            views.append(view)
            if ocr_input is not None:
                pending[index] = ocr_input
                del ocr_input
            if len(pending) >= OCR_WORKERS:
                run_ocr()
        run_ocr()
    finally:
        with _PDFIUM_LOCK:
            pdf.close()
    return _merge_pages(texts, views, ocr_results)


def _read_page(pdf: pdfium.PdfDocument, index: int) -> tuple[str, bytes, Image.Image | None]:
    """Text layer, viewer PNG and, for a page without enough text, the bitmap to OCR."""
    page = pdf[index]
    try:
        textpage = page.get_textpage()
        try:
            text = tidy_text(textpage.get_text_range())
        finally:
            textpage.close()
        view = _png_bytes(_render(page, VIEW_DPI, MAX_VIEW_PX))
        ocr_input = None
        if non_space_len(text) < MIN_TEXT_CHARS:
            ocr_input = _render(page, OCR_DPI, MAX_OCR_PX, grayscale=True)
        return text, view, ocr_input
    finally:
        page.close()


def _merge_pages(
    texts: list[str], views: list[bytes], ocr_results: dict[int, tuple[str, float | None]]
) -> list[PageContent]:
    pages: list[PageContent] = []
    for index, text in enumerate(texts):
        if index in ocr_results:
            ocr_text, confidence = ocr_results[index]
            # Keep whatever the text layer had if OCR found even less.
            use_ocr = non_space_len(ocr_text) >= non_space_len(text)
            pages.append(
                PageContent(
                    page_no=index + 1,
                    text=ocr_text if use_ocr else text,
                    ocr_used=True,
                    ocr_confidence=confidence,
                    image_png_bytes=views[index],
                )
            )
        else:
            pages.append(PageContent(index + 1, text, False, None, views[index]))
    return pages


def check_image_size(path: Path) -> None:
    """Raise `ImageTooLargeError` from the header alone, before any pixel is decoded."""
    try:
        with Image.open(path) as opened:
            width, height = opened.size
    except Image.DecompressionBombError as exc:
        raise ImageTooLargeError(str(exc)) from exc
    if width * height > MAX_IMAGE_PIXELS:
        raise ImageTooLargeError(f"image is {width}x{height} pixels (limit {MAX_IMAGE_PIXELS})")


def extract_image_page(path: Path) -> list[PageContent]:
    check_image_size(path)
    with Image.open(path) as opened:
        oriented = ImageOps.exif_transpose(opened)
        image = oriented.convert("RGB") if oriented.mode not in ("RGB", "L") else oriented.copy()
    image.thumbnail((MAX_OCR_PX, MAX_OCR_PX))  # only ever shrinks
    text, confidence = ocr_image(image)
    view = image.copy()
    view.thumbnail((MAX_VIEW_PX, MAX_VIEW_PX))
    return [PageContent(1, text, True, confidence, _png_bytes(view))]


def extract_pages_sync(path: Path) -> list[PageContent]:
    with path.open("rb") as fh:
        mime = sniff_mime(fh.read(8))
    if mime == PDF_MIME:
        return extract_pdf_pages(path)
    if mime in (PNG_MIME, JPEG_MIME):
        return extract_image_page(path)
    raise UnsupportedFileError(f"unsupported file type: {path.name}")
