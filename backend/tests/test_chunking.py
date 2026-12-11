import unicodedata

from app.core.text import fold_diacritics, tidy_text
from app.ingestion.chunking import Chunk, chunk_pages, embedding_text, split_text
from app.ingestion.extract import PageContent


def _page(page_no: int, text: str) -> PageContent:
    return PageContent(page_no=page_no, text=text, ocr_used=False, ocr_confidence=None, image_png_bytes=b"")


def _paragraphs(prefix: str, count: int) -> str:
    return "\n".join(
        f"{i}.{j} {prefix} dòng số {i}-{j}: bê tông móng phải được bảo dưỡng ẩm liên tục tối thiểu bảy ngày."
        for i in range(1, count + 1)
        for j in range(1, 4)
    )


def test_chunks_never_cross_pages_and_ord_is_sequential() -> None:
    pages = [_page(2, _paragraphs("Trang hai", 12)), _page(1, "Trang một ngắn."), _page(3, "")]
    chunks = chunk_pages(pages)
    assert [c.ord for c in chunks] == list(range(len(chunks)))
    assert chunks[0] == Chunk(page_no=1, ord=0, text="Trang một ngắn.")
    page_two = [c for c in chunks if c.page_no == 2]
    assert len(page_two) >= 2
    assert all("Trang hai" in c.text for c in page_two)
    assert not any(c.page_no == 3 for c in chunks)  # empty page → no chunk
    assert [c.page_no for c in chunks] == sorted(c.page_no for c in chunks)


def test_chunk_size_and_overlap() -> None:
    text = _paragraphs("Mục", 20)
    parts = split_text(text, size=600, overlap=120)
    assert len(parts) > 3
    assert all(len(p) <= 600 for p in parts)
    for previous, current in zip(parts, parts[1:], strict=False):
        first_line = current.split("\n")[0]
        assert first_line in previous, "next chunk should start with the tail of the previous one"
        overlap = current[: current.find(previous.split("\n")[-1]) + len(previous.split("\n")[-1])]
        assert 0 < len(overlap) <= 120 + 1
    # Every source line survives somewhere.
    joined = "\n".join(parts)
    assert all(line in joined for line in text.split("\n"))


def test_long_lines_are_split_at_word_boundaries() -> None:
    line = " ".join(["cốt-thép"] * 400)  # 3,599 chars, no newline
    parts = split_text(line, size=500, overlap=50)
    assert all(len(p) <= 500 for p in parts)
    assert all(not p.startswith(" ") and not p.endswith(" ") for p in parts)
    assert {w for p in parts for w in p.split()} == {"cốt-thép"}


def test_chunks_prefer_heading_boundaries() -> None:
    body = "\n".join("bê tông được đầm kỹ bằng đầm dùi đến khi nổi nước xi măng." for _ in range(20))
    assert 1800 * 0.6 < len(body) < 1800
    text = f"{body}\n9. Tiêu chí nghiệm thu\n{body}"
    first, second, *_ = split_text(text, size=1800, overlap=200)
    assert "9. Tiêu chí" not in first  # cut before the heading although the line would still fit
    assert 0 < second.index("9. Tiêu chí nghiệm thu") <= 200  # only the overlap precedes it


def test_output_is_nfc() -> None:
    decomposed = unicodedata.normalize("NFD", "Nghiệm thu bê tông móng")
    assert decomposed != "Nghiệm thu bê tông móng"
    [chunk] = chunk_pages([_page(1, decomposed)])
    assert chunk.text == "Nghiệm thu bê tông móng"
    assert unicodedata.is_normalized(
        "NFC", embedding_text(unicodedata.normalize("NFD", "Tiêu đề"), chunk.text)
    )


def test_embedding_text_prefixes_title() -> None:
    assert embedding_text("Quy chế nghỉ phép", "Điều 3") == "Quy chế nghỉ phép\n\nĐiều 3"
    assert embedding_text("  ", "Điều 3") == "Điều 3"


def test_tidy_text() -> None:
    raw = "Bê  tông móng\r\nđược bảo dư-\nỡng   ẩm\r\n\r\n\r\n\r\nMHC-\nA\x00 xong  "
    assert tidy_text(raw) == "Bê tông móng\nđược bảo dưỡng ẩm\n\nMHC-\nA xong"
    assert unicodedata.is_normalized("NFC", tidy_text(unicodedata.normalize("NFD", "Cốt thép")))


def test_fold_diacritics_preserves_length() -> None:
    text = "Độ sụt BÊ TÔNG đạt 12±2 cm"
    folded = fold_diacritics(text)
    assert folded == "do sut be tong dat 12±2 cm"
    assert len(folded) == len(text)


def test_no_early_cut_when_the_rest_of_the_page_fits() -> None:
    body = "\n".join("bê tông được đầm kỹ bằng đầm dùi đến khi nổi nước xi măng." for _ in range(20))
    text = f"{body}\n9. Tiêu chí nghiệm thu\nCường độ nén tuổi 28 ngày ≥ B30."
    assert split_text(text, size=1800, overlap=200) == [text]
