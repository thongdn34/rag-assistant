"""Child process of `app.ingestion.sandbox`: parses one untrusted file under a memory limit.

    python -m app.ingestion.worker MEMORY_BYTES pages|count FILE OUT_DIR

Success leaves `OUT_DIR/result.json` (the page count, or the pages without their images) and, for `pages`,
one `<page_no>.png` per page. A failure exits non-zero and, when there is still memory to do so, leaves the
reason in `OUT_DIR/error.txt`. Only JSON and image bytes go back: the parent never unpickles anything from a
process that has parsed an untrusted file.
"""

import json
import resource
import sys
from pathlib import Path

from app.ingestion.extract import PDF_MIME, count_pages, extract_pages_sync


def _limit_memory(limit: int) -> None:
    """Cap this process (and each Tesseract it starts). Linux counts private writable mappings against
    RLIMIT_DATA; macOS does not enforce it, so a development host is not limited."""
    if sys.platform != "linux":
        return
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))  # an abort on a failed allocation must not dump 1.5 GB
    _, hard = resource.getrlimit(resource.RLIMIT_DATA)
    if hard != resource.RLIM_INFINITY:
        limit = min(limit, hard)
    resource.setrlimit(resource.RLIMIT_DATA, (limit, limit))


def _pages(source: Path, out_dir: Path) -> list[dict[str, object]]:
    pages: list[dict[str, object]] = []
    for page in extract_pages_sync(source):
        (out_dir / f"{page.page_no}.png").write_bytes(page.image_png_bytes)
        pages.append(
            {
                "page_no": page.page_no,
                "text": page.text,
                "ocr_used": page.ocr_used,
                "ocr_confidence": page.ocr_confidence,
            }
        )
    return pages


def main(argv: list[str]) -> int:
    memory, mode, source, out_dir = int(argv[0]), argv[1], Path(argv[2]), Path(argv[3])
    _limit_memory(memory)
    try:
        result = count_pages(source, PDF_MIME) if mode == "count" else _pages(source, out_dir)
        (out_dir / "result.json").write_text(json.dumps(result), encoding="utf-8")
    except Exception as exc:
        (out_dir / "error.txt").write_text(f"{type(exc).__name__}: {exc}"[:500], encoding="utf-8")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
