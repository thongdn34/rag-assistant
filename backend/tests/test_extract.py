import io
import shutil
from pathlib import Path

import pytest
from PIL import Image

from app.core.settings import Settings
from app.ingestion.extract import (
    JPEG_MIME,
    PDF_MIME,
    PNG_MIME,
    UnsupportedFileError,
    extract_pages_sync,
    extract_pdf_pages,
    sniff_mime,
)

SEED = Settings(_env_file=None).seed_dir  # pyright: ignore[reportCallIssue]
HAS_TESSERACT = shutil.which("tesseract") is not None


def test_sniff_mime() -> None:
    assert sniff_mime(b"%PDF-1.7\n") == PDF_MIME
    assert sniff_mime(b"\x89PNG\r\n\x1a\n") == PNG_MIME
    assert sniff_mime(b"\xff\xd8\xff\xe0") == JPEG_MIME
    assert sniff_mime(b"hello") is None


def test_unsupported_file(tmp_path: Path) -> None:
    path = tmp_path / "x.txt"
    path.write_text("not a pdf")
    with pytest.raises(UnsupportedFileError):
        extract_pages_sync(path)


def test_text_layer_pages_skip_ocr() -> None:
    def no_ocr(images: list[Image.Image]) -> list[tuple[str, float | None]]:
        assert images == [], "text-layer pages must not be OCR'd"
        return []

    pages = extract_pdf_pages(SEED / "method-statement-rebar.pdf", ocr=no_ocr)
    assert [p.page_no for p in pages] == [1, 2, 3, 4, 5]
    assert all(not p.ocr_used and p.ocr_confidence is None for p in pages)
    assert "cốt thép" in pages[0].text.lower()
    with Image.open(io.BytesIO(pages[0].image_png_bytes)) as img:
        assert img.format == "PNG"
        assert 1100 < img.width < 1400  # A4 at ~150 dpi


def test_scanned_pages_are_routed_to_ocr() -> None:
    seen: list[tuple[int, int]] = []

    def fake_ocr(images: list[Image.Image]) -> list[tuple[str, float | None]]:
        first = len(seen)
        seen.extend(img.size for img in images)
        return [
            (f"trang {i} văn bản nhận dạng quang học đủ dài để dùng", 0.9) for i in range(first, len(seen))
        ]

    pages = extract_pdf_pages(SEED / "spec-mhc-a-concrete-foundation-scan.pdf", ocr=fake_ocr)
    assert len(pages) == 8 and len(seen) == 8
    assert all(p.ocr_used and p.ocr_confidence == 0.9 for p in pages)
    assert all(w > 2000 for w, _ in seen)  # rendered at ~300 dpi for OCR
    assert pages[6].text.startswith("trang 6")


@pytest.mark.skipif(
    not HAS_TESSERACT, reason="tesseract binary not installed on this host (runs in the api image)"
)
def test_real_ocr_on_scanned_spec_page() -> None:
    pages = extract_pages_sync(SEED / "spec-mhc-a-concrete-foundation-scan.pdf")
    page7 = pages[6]
    assert page7.ocr_used
    assert page7.ocr_confidence is not None and 0.5 < page7.ocr_confidence <= 1.0
    lowered = page7.text.lower()
    assert "nghiệm thu" in lowered and "bê tông" in lowered
