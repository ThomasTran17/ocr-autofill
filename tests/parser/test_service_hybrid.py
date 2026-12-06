from __future__ import annotations

from pathlib import Path

import pytest

from app.services.config_store import default_config
from parser.handwriting.base import FormExtraction
from parser.service import ParserService
from shared.models import AppConfig, FieldMeta, ItemResult


class _DummyOcr:
    def recognize(self, image):  # pragma: no cover - never called here
        raise AssertionError("OCR should not be called in merge tests")

    def release(self) -> None:
        return None


def _service() -> ParserService:
    config = default_config()
    config.handwriting.ollama.enabled = False
    config.handwriting.gemini.enabled = False
    return ParserService(config, ocr=_DummyOcr())


def _name_item(local_name: str, confidence: float = 0.7) -> ItemResult:
    return ItemResult(
        fields={"ho_ten": local_name},
        field_meta={
            "ho_ten": FieldMeta(confidence=confidence, source="local")
        },
    )


def test_high_confidence_provider_name_overrides_garbage_local_ocr():
    service = _service()
    key = service._name_key()
    item = _name_item("Biu.hi.oLuph")
    extraction = FormExtraction(
        name="Bùi Nhã Uyên", confidence=0.93, provider="gemini", model="mock"
    )

    service._merge_name(item, key, extraction)
    service._finalize_item(item)

    meta = item.field_meta["ho_ten"]
    assert item.fields["ho_ten"] == "Bùi Nhã Uyên"
    assert meta.source == "gemini"
    assert meta.needs_review is False
    # Similarity is recorded for the audit log but must not block the result.
    assert "ưu tiên kết quả provider" in meta.notes


def test_low_confidence_provider_name_requires_review():
    service = _service()
    key = service._name_key()
    item = _name_item("Lê Minh Trí")
    extraction = FormExtraction(
        name="Lê Minh Trí", confidence=0.3, provider="ollama", model="mock"
    )

    service._merge_name(item, key, extraction)
    service._finalize_item(item)

    assert item.field_meta["ho_ten"].needs_review is True


def test_local_name_without_provider_always_requires_review():
    service = _service()
    item = _name_item("Nguyễn Hoàng Nam", confidence=0.99)
    item.field_meta["ho_ten"].source = "local"

    service._finalize_item(item)

    assert item.field_meta["ho_ten"].needs_review is True


def test_high_confidence_ollama_name_still_requires_review():
    service = _service()
    key = service._name_key()
    item = _name_item("Biu.hi.oLuph")
    extraction = FormExtraction(
        name="Bùi Nhã Uyên", confidence=0.99, provider="ollama", model="mock"
    )

    service._merge_name(item, key, extraction)
    service._finalize_item(item)

    assert item.fields["ho_ten"] == "Bùi Nhã Uyên"
    assert item.field_meta["ho_ten"].needs_review is True


def test_provider_phone_fills_invalid_local_phone():
    service = _service()
    key = service._phone_key()
    item = ItemResult(
        fields={"so_dien_thoai": "12ab"},
        field_meta={
            "so_dien_thoai": FieldMeta(confidence=0.4, source="local")
        },
    )
    extraction = FormExtraction(
        name="Nguyễn Hoàng Nam",
        student_phone="0799 769 482",
        confidence=0.95,
        provider="ollama",
        model="mock",
    )

    service._merge_phone(item, key, extraction)
    service._finalize_item(item)

    assert item.fields["so_dien_thoai"] == "0799769482"
    assert item.field_meta["so_dien_thoai"].source == "ollama"


def test_different_provider_phone_does_not_override_valid_local_phone():
    service = _service()
    key = service._phone_key()
    item = ItemResult(
        fields={"so_dien_thoai": "0912345678"},
        field_meta={
            "so_dien_thoai": FieldMeta(confidence=0.9, source="local")
        },
    )
    extraction = FormExtraction(
        name="Lê Minh Trí",
        student_phone="0912345679",
        confidence=0.95,
        provider="ollama",
        model="mock",
    )

    service._merge_phone(item, key, extraction)

    assert item.fields["so_dien_thoai"] == "0912345678"
    assert "giữ kết quả local" in item.field_meta["so_dien_thoai"].notes


def test_prompt_echo_is_not_accepted_as_name():
    from parser.service import _looks_like_name

    assert _looks_like_name("Bạn là bộ trích xuất dữ liệu") is False
    assert _looks_like_name("Lê Minh Trí") is True
    assert _looks_like_name("Nguyễn Hoàng Nam") is True


def test_real_batch4_phone_accuracy(sandbox_dir: Path):
    folder = sandbox_dir / "batch4"
    if not folder.is_dir():
        pytest.skip("sandbox/batch4 không tồn tại")
    truth = {
        "1.jpeg": "0384920175",
        "2.jpeg": "0912345678",
        "3.jpeg": "0945678901",
        "4.jpeg": "0799769482",
    }
    config = default_config()
    config.handwriting.ollama.enabled = False
    config.handwriting.gemini.enabled = False
    service = ParserService(config)

    try:
        for name, expected in truth.items():
            path = folder / name
            if not path.exists():
                pytest.skip(f"Thiếu ảnh {name}")
            item = service.parse_image(path)
            assert item.fields["so_dien_thoai"] == expected, name
    finally:
        service.release()


def test_real_batch4_phone_accuracy_with_legacy_config(sandbox_dir: Path):
    folder = sandbox_dir / "batch4"
    if not folder.is_dir():
        pytest.skip("sandbox/batch4 không tồn tại")
    truth = {
        "1.jpeg": "0384920175",
        "2.jpeg": "0912345678",
        "3.jpeg": "0945678901",
        "4.jpeg": "0799769482",
    }
    raw = default_config().to_dict()
    raw["handwriting"]["ollama"]["enabled"] = False
    raw["handwriting"]["gemini"]["enabled"] = False
    for key_dict in raw["keys"]:
        key_dict["parse"]["value_type"] = ""
        if key_dict["key"] == "so_dien_thoai":
            key_dict["parse"]["postprocess"] = ["trim", "digits_only"]

    config = AppConfig.from_dict(raw)
    assert config.keys[0].parse.value_type == "name"
    assert config.keys[1].parse.value_type == "phone"
    assert "normalize_phone" in config.keys[1].parse.postprocess

    service = ParserService(config)
    try:
        for name, expected in truth.items():
            path = folder / name
            if not path.exists():
                pytest.skip(f"Thiếu ảnh {name}")
            item = service.parse_image(path)
            assert item.fields["so_dien_thoai"] == expected, name
            assert item.field_meta["ho_ten"].needs_review is True, name
    finally:
        service.release()


def test_generic_field_routing_and_merge():
    from shared.models import InputTarget, KeyConfig, ParseRule

    cfg = default_config()
    cfg.keys.append(
        KeyConfig(
            key="truong",
            label="Trường",
            image_label="Trường",
            input=InputTarget(selector="#schoolInput"),
            parse=ParseRule(value_position="right", handwriting_mode="auto"),
        )
    )
    cfg.keys.append(
        KeyConfig(
            key="ma_ho_so",
            label="Mã hồ sơ",
            image_label="Mã",
            input=InputTarget(selector="#codeInput"),
            parse=ParseRule(value_position="right", handwriting_mode="never"),
        )
    )
    service = ParserService(cfg, ocr=_DummyOcr())

    name_key = cfg.keys[0]
    phone_key = cfg.keys[1]
    school_key = cfg.keys[2]
    code_key = cfg.keys[3]

    assert service._should_use_handwriting(name_key, "ap nhat", FieldMeta(confidence=0.9)) is True
    assert service._should_use_handwriting(phone_key, "0384920175", FieldMeta(confidence=0.74)) is False
    assert service._should_use_handwriting(phone_key, "3849", FieldMeta(confidence=0.9)) is True
    assert service._should_use_handwriting(school_key, "THPT", FieldMeta(confidence=0.6)) is True
    assert service._should_use_handwriting(school_key, "THPT Sa Đéc", FieldMeta(confidence=0.92)) is False
    assert service._should_use_handwriting(code_key, "", FieldMeta(confidence=0.1)) is False

    item = ItemResult(fields={"truong": ""}, field_meta={})
    service._merge_key_extraction(
        item,
        school_key,
        FormExtraction(
            fields={"truong": "  THPT   Sa Đéc "},
            confidence=0.93,
            provider="gemini",
            model="m",
        ),
    )
    assert item.fields["truong"] == "THPT Sa Đéc"
    assert item.field_meta["truong"].needs_review is False

    service._merge_key_extraction(
        item,
        school_key,
        FormExtraction(
            fields={"truong": "THPT Sa Đéc"},
            confidence=0.99,
            provider="ollama",
            model="m",
        ),
    )
    assert item.field_meta["truong"].needs_review is True


def test_field_crop_extends_right_bound_for_trailing_handwriting():
    import numpy as np
    from parser.ocr_engine import OcrBlock, OcrResult
    from shared.models import KeyConfig, ParseRule

    config = default_config()
    school_key = KeyConfig(
        key="truong",
        label="Trường",
        image_label="2.TRƯỜNG",
        parse=ParseRule(value_position="right", handwriting_mode="always"),
    )
    config.keys = [school_key]
    service = ParserService(config)

    image = np.zeros((2048, 1536, 3), dtype=np.uint8)
    ocr_result = OcrResult(
        [OcrBlock("2.TRuoNe.Trung Ho.. PT. La. ung", 0.61, (138.0, 560.0, 1021.0, 707.0))]
    )
    cropped = service._field_crop(image, ocr_result, school_key)
    assert cropped is not None
    # Must extend well past OCR x1=1021 to capture trailing handwritten digits (e.g. "1").
    assert cropped.shape[1] >= 1300


def test_field_crop_falls_back_to_neighbor_section_when_label_unreadable():
    import numpy as np
    from parser.ocr_engine import OcrBlock, OcrResult
    from shared.models import KeyConfig, ParseRule

    config = default_config()
    name_key = KeyConfig(
        key="ho_ten",
        label="Họ tên",
        image_label="1.Họ và tên",
        parse=ParseRule(value_position="right", value_type="name", handwriting_mode="auto"),
    )
    school_key = KeyConfig(
        key="truong",
        label="Trường",
        image_label="2.TRƯỜNG",
        parse=ParseRule(value_position="right", handwriting_mode="always"),
    )
    config.keys = [name_key, school_key]
    service = ParserService(config)

    image = np.zeros((1120, 840, 3), dtype=np.uint8)
    ocr_result = OcrResult(
        [
            OcrBlock("Aoi m a  H!", 0.28, (84.0, 269.0, 624.0, 367.0)),
            OcrBlock("2.TRUONG..THPT. Lap.Vo.1", 0.75, (80.0, 330.0, 518.0, 400.0)),
        ]
    )
    cropped = service._field_crop(image, ocr_result, name_key)
    assert cropped is not None
    assert cropped.shape[0] >= 70 and cropped.shape[1] >= 700
