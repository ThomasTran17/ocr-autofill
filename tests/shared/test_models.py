from __future__ import annotations

from shared.models import (
    AppConfig,
    FieldMeta,
    InputTarget,
    ItemResult,
    KeyConfig,
    ParseRule,
    SubmitTarget,
    TargetConfig,
    validate_config,
)


def _key(key: str = "ho_ten", selector: str = "#name") -> KeyConfig:
    return KeyConfig(
        key=key,
        label=key,
        image_label="Họ và tên",
        input=InputTarget(selector=selector),
        parse=ParseRule(value_position="right", value_type="name"),
    )


def test_config_roundtrip(tmp_path):
    config = AppConfig(
        target=TargetConfig(
            url="https://example.com/form",
            submit=SubmitTarget(selector="button[type='submit']"),
        ),
        keys=[_key()],
    )
    path = tmp_path / "config.json"
    config.save(path)

    loaded = AppConfig.load(path)
    assert loaded.to_dict() == config.to_dict()
    assert loaded.keys[0].parse.value_position == "right"


def test_validate_accepts_default_shape():
    config = AppConfig(keys=[_key()])
    assert validate_config(config) == []


def test_validate_reports_duplicate_and_missing_selector():
    config = AppConfig(
        target=TargetConfig(url="https://example.com/form"),
        keys=[_key("ho_ten"), _key("ho_ten", selector="")],
    )
    errors = validate_config(config)
    assert any("bị trùng" in error for error in errors)
    assert any("input.selector" in error or "input.xpath" in error for error in errors)


def test_validate_requires_submit_target_for_web_target():
    config = AppConfig(
        target=TargetConfig(url="https://example.com/form"),
        keys=[_key()],
    )
    errors = validate_config(config)
    assert any("target.submit" in error for error in errors)


def test_item_needs_review_for_missing_low_confidence_and_flag():
    required = [_key("ho_ten"), _key("so_dien_thoai")]

    item = ItemResult(fields={"ho_ten": "Nguyen Van A"}, field_meta={})
    assert item.needs_review(0.75, required) is True

    item = ItemResult(
        fields={"ho_ten": "Nguyen Van A", "so_dien_thoai": "0912345678"},
        field_meta={
            "ho_ten": FieldMeta(confidence=0.9),
            "so_dien_thoai": FieldMeta(confidence=0.4),
        },
    )
    assert item.needs_review(0.75, required) is True

    item.field_meta["so_dien_thoai"] = FieldMeta(confidence=0.9, needs_review=True)
    assert item.needs_review(0.75, required) is True

    item.field_meta["so_dien_thoai"] = FieldMeta(confidence=0.9)
    assert item.needs_review(0.75, required) is False


def test_legacy_key_config_migrates_value_type_and_phone_postprocess():
    raw = {
        "keys": [
            {
                "key": "ho_ten",
                "label": "Họ tên",
                "image_label": "Họ và tên",
                "parse": {
                    "value_position": "right",
                    "postprocess": ["trim", "normalize_spaces"],
                    "value_type": "",
                },
            },
            {
                "key": "so_dien_thoai",
                "label": "Số điện thoại",
                "image_label": "SĐT HỌC SINH",
                "parse": {
                    "value_position": "below",
                    "postprocess": ["trim", "digits_only"],
                    "value_type": "",
                },
            },
        ]
    }
    config = AppConfig.from_dict(raw)
    assert config.keys[0].parse.value_type == "name"
    assert config.keys[1].parse.value_type == "phone"
    assert config.keys[1].parse.postprocess == ["trim", "normalize_phone"]


def test_parse_rule_options_and_value_aliases():
    from shared.models import apply_value_aliases

    raw = {
        "keys": [
            {
                "key": "nganh_quan_tam",
                "label": "Ngành quan tâm",
                "image_label": "NGÀNH HỌC QUAN TÂM",
                "parse": {
                    "value_type": "multi_choice",
                    "options": ["Tiếng Anh", "Truyền Thông Đa Phương Tiện"],
                    "value_aliases": {"Ngôn ngữ Anh": "Tiếng Anh"},
                },
            }
        ]
    }
    config = AppConfig.from_dict(raw)
    rule = config.keys[0].parse
    assert rule.options == ["Tiếng Anh", "Truyền Thông Đa Phương Tiện"]
    assert rule.value_aliases == {"Ngôn ngữ Anh": "Tiếng Anh"}
    assert (
        apply_value_aliases(
            "ngon ngu anh, Truyền thông đa phương tiện, Ngôn ngữ Anh",
            rule.value_aliases,
            multi=True,
        )
        == "Tiếng Anh, Truyền thông đa phương tiện"
    )
    assert config.to_dict()["keys"][0]["parse"]["options"] == [
        "Tiếng Anh",
        "Truyền Thông Đa Phương Tiện",
    ]


def test_legacy_config_with_removed_fields_loads_cleanly():
    raw = {
        "version": 1,
        "profile_name": "default",
        "runtime": {"picker_timeout_seconds": 180},
        "handwriting": {
            "provider_order": ["gemini", "ollama"],
            "ollama": {"enabled": True, "model": "glm-ocr:q8_0"},
            "gemini": {"enabled": False, "fallback_model": "old"},
        },
        "keys": [_key().to_dict()],
    }
    config = AppConfig.from_dict(raw)
    assert config.handwriting.provider_order == ["gemini"]
    assert validate_config(config) == []
