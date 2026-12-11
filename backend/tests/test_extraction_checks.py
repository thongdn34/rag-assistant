from datetime import date

from app.extraction.checks import date_in_text, fuzzy_contains, normalize, parse_date, result_in_text

TEXT = normalize(
    """BIÊN BẢN NGHIỆM THU CÔNG VIỆC XÂY DỰNG
Số: 002/BBNT-MHC-A
3. Vị trí: Sàn tầng 5, trục B-C / 3-5
4. Thời gian nghiệm thu: bắt đầu 14 giờ 00 ngày 05/11/2026
1 Trần Minh Khoa Công ty TNHH Tư vấn Giám sát Minh
Họa
– Tiêu chuẩn: TCVN 4453:1995; TCVN 5574:2018;
9. Kết luận: ĐẠT CÓ ĐIỀU KIỆN
"""
)


def test_normalize_folds_diacritics_and_punctuation() -> None:
    assert normalize("Đạt  CÓ điều-kiện!") == "dat co dieu kien"


def test_fuzzy_contains_exact_and_across_line_breaks() -> None:
    assert fuzzy_contains(TEXT, "002/BBNT-MHC-A")
    assert fuzzy_contains(TEXT, "Sàn tầng 5, trục B-C / 3-5")
    assert fuzzy_contains(TEXT, "Công ty TNHH Tư vấn Giám sát Minh Họa")
    assert fuzzy_contains(TEXT, "tcvn 4453:1995")


def test_fuzzy_contains_tolerates_ocr_noise_but_not_other_values() -> None:
    noisy = normalize("Cong ty TNHH Tu van Giam sat Mmh Hoa")
    assert fuzzy_contains(noisy, "Công ty TNHH Tư vấn Giám sát Minh Họa")
    assert not fuzzy_contains(TEXT, "Lê Quốc Huy")
    assert not fuzzy_contains(TEXT, "003/BBNT-MHC-A")
    assert not fuzzy_contains(TEXT, "MHC-B")


def test_parse_date_formats() -> None:
    assert parse_date("2026-11-05") == date(2026, 11, 5)
    assert parse_date("05/11/2026") == date(2026, 11, 5)
    assert parse_date("ngày 5 tháng 11 năm 2026") == date(2026, 11, 5)
    assert parse_date("31/02/2026") is None
    assert parse_date("không rõ") is None


def test_date_in_text() -> None:
    assert date_in_text(date(2026, 11, 5), TEXT)
    assert not date_in_text(date(2026, 11, 6), TEXT)


def test_result_in_text_reads_the_conclusion() -> None:
    assert result_in_text("dat_co_dieu_kien", TEXT)
    assert not result_in_text("dat", TEXT)
    assert not result_in_text("khong_dat", TEXT)
    assert result_in_text("dat", normalize("9. Kết luận: ĐẠT\n10. Yêu cầu"))
    assert result_in_text("khong_dat", normalize("Kết luận: KHÔNG ĐẠT"))
