from __future__ import annotations

import numpy as np

from parser.extractor import (
    extract_field,
    extract_fields,
    find_label_block,
    label_remainder,
    normalize_match,
)
from parser.ocr_engine import OcrBlock, OcrResult
from shared.models import InputTarget, KeyConfig, ParseRule


class EmptyOcr:
    name = "empty"

    def load(self) -> None:
        return None

    def recognize(self, image, **options) -> OcrResult:
        return OcrResult([])


def _image() -> np.ndarray:
    return np.zeros((300, 900, 3), dtype=np.uint8)


def test_normalize_match_ignores_case_diacritics_and_punctuation():
    assert normalize_match("SĐT HỌC SINH") == "sdthocsinh"
    assert normalize_match("4. SĐT-HỌC SINH") == "4sdthocsinh"


def test_label_remainder_returns_value_after_merged_label():
    assert label_remainder("1.Họ và tên: Nguyễn Văn A", "Họ và tên") == "Nguyễn Văn A"
    assert label_remainder("4.SĐTHOCSINH 0799769482", "SĐT HỌC SINH") == "0799769482"
    assert label_remainder("4.SĐT HỌC SINH", "SĐT HỌC SINH") == ""


def test_find_label_block_prefers_containing_block():
    blocks = [
        OcrBlock("Tiêu đề", 0.9, (0, 0, 100, 30)),
        OcrBlock("4.SĐT HỌC SINH", 0.8, (100, 100, 320, 140)),
    ]
    block = find_label_block(blocks, "SĐT HỌC SINH")
    assert block is not None
    assert block.text == "4.SĐT HỌC SINH"


def test_extract_field_uses_merged_label_remainder():
    key = KeyConfig(
        key="ho_ten",
        label="Họ tên",
        image_label="Họ và tên",
        input=InputTarget(selector="#name"),
        parse=ParseRule(value_position="right"),
    )
    result = OcrResult(
        [OcrBlock("1.Họ và tên: Nguyễn Văn A", 0.9, (20, 20, 500, 70))]
    )

    value, meta = extract_field(_image(), result, EmptyOcr(), key, ["Họ và tên"])
    assert value == "Nguyễn Văn A"
    assert meta.confidence == 0.9
    assert meta.needs_review is False


def test_extract_field_finds_value_below_label_and_postprocesses_phone():
    key = KeyConfig(
        key="so_dien_thoai",
        label="Số điện thoại",
        image_label="SĐT HỌC SINH",
        input=InputTarget(selector="#phone"),
        parse=ParseRule(value_position="below", postprocess=["trim", "digits_only"]),
    )
    result = OcrResult(
        [
            OcrBlock("4.SĐT HỌC SINH", 0.85, (100, 100, 330, 140)),
            OcrBlock("079 976 9482", 0.88, (120, 150, 430, 195)),
        ]
    )

    value, meta = extract_field(_image(), result, EmptyOcr(), key, ["SĐT HỌC SINH"])
    assert value == "0799769482"
    assert meta.needs_review is False


def test_extract_field_missing_label_is_review():
    key = KeyConfig(
        key="ho_ten",
        label="Họ tên",
        image_label="Họ và tên",
        input=InputTarget(selector="#name"),
    )
    value, meta = extract_field(_image(), OcrResult([]), EmptyOcr(), key, ["Họ và tên"])
    assert value is None
    assert meta.needs_review is True
    assert meta.error


def test_find_label_block_prefers_numbered_field_over_header():
    from parser.extractor import find_label_block

    blocks = [
        OcrBlock("TRƯỜNG CAO ĐẲNG TÂY ĐÔ", 0.98, (100, 20, 450, 60)),
        OcrBlock("2.TRƯỜNG Trung Học PT Sa Đéc", 0.90, (50, 220, 500, 260)),
    ]
    matched = find_label_block(blocks, "TRƯỜNG")
    assert matched is not None
    assert matched.text.startswith("2.TRƯỜNG")


def test_find_label_block_prefers_garbled_numbered_label_over_header_or_footer():
    from parser.extractor import find_label_block

    blocks = [
        OcrBlock("TRUONG CAO DANG TAY DO", 0.85, (309, 88, 580, 149)),
        OcrBlock("z.rRuone..Thung Hoc.PT.chuyen.Nguyen Quang Dieu", 0.79, (82, 327, 780, 421)),
        OcrBlock("Toidongycung cap thong tin de Truong Caodang Tay Do", 0.86, (120, 875, 751, 924)),
    ]
    matched = find_label_block(blocks, "2.TRƯỜNG")
    assert matched is not None
    assert matched.text.startswith("z.rRuone")


def test_find_label_block_prefers_exact_section_number_even_when_short_label_garbled():
    from parser.extractor import find_label_block

    blocks = [
        OcrBlock("z.rRuone..Thung Hoc.PT.chuyen.Nguyen Quang Dieu", 0.79, (82, 327, 780, 421)),
        OcrBlock("3.Io.---.2. chuyen. Anh", 0.69, (78, 390, 443, 447)),
        OcrBlock("O Tim hieu hoc phr", 0.82, (609, 634, 766, 663)),
    ]
    matched = find_label_block(blocks, "3.LỚP")
    assert matched is not None
    assert matched.text.startswith("3.Io.")


def test_find_label_block_rejects_other_section_digit_and_below_section_two():
    from parser.extractor import find_label_block

    blocks = [
        OcrBlock(".Ho a e...Nguyen.Hoang. Nam", 0.65, (88, 273, 616, 356)),
        OcrBlock("2.rRuoNe...Trung..Htoc.. PT...Sa. Dec", 0.76, (85, 335, 604, 400)),
        OcrBlock("7.NGANHHOCQUANTAM", 0.88, (49, 754, 347, 787)),
    ]
    matched = find_label_block(blocks, "1.Họ và tên")
    assert matched is not None
    assert matched.text.startswith(".Ho a e")

    # Even if row 1 OCR text is totally mangled, section 1 must never match
    # something far below section 2 (such as section 6 checkboxes).
    mangled = [
        OcrBlock("Aoi m a  H!", 0.28, (84, 269, 624, 367)),
        OcrBlock("2.TRUONG..THPT. Lap.Vo.1", 0.75, (80, 330, 518, 400)),
        OcrBlock("VTuvan tuyen sinh", 0.82, (357, 675, 560, 710)),
    ]
    assert find_label_block(mangled, "1.Họ và tên") is None


def test_extract_fields_marks_low_confidence_for_review():
    keys = [
        KeyConfig(
            key="ho_ten",
            label="Họ tên",
            image_label="Họ và tên",
            required=True,
            input=InputTarget(selector="#name"),
            parse=ParseRule(value_position="right"),
        )
    ]
    result = OcrResult(
        [OcrBlock("1.Họ và tên: Nguyễn Văn A", 0.4, (20, 20, 500, 70))]
    )
    fields, meta, overall = extract_fields(
        _image(), result, EmptyOcr(), keys, confidence_threshold=0.75
    )
    assert fields["ho_ten"] == "Nguyễn Văn A"
    assert meta["ho_ten"].needs_review is True
    assert 0 < overall < 0.75
