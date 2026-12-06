from __future__ import annotations

import base64
import json

from parser.handwriting import HandwritingService, quota_snapshot
from parser.handwriting.base import build_field_prompt, clean_name_text, extraction_from_row
from parser.handwriting.gemini import GeminiProvider
from shared.models import HandwritingConfig


def _gemini_reply(rows: list[dict]) -> dict:
    return {"candidates": [{"content": {"parts": [{"text": json.dumps({"results": rows}, ensure_ascii=False)}]}}]}


class FakeGemini:
    def __init__(self, rows: list[dict] | None = None, confidence: float = 0.95) -> None:
        self.calls: list[tuple[str, dict, int]] = []
        self._rows = rows
        self._confidence = confidence

    def __call__(self, url: str, payload: dict, timeout: int) -> dict:
        self.calls.append((url, payload, timeout))
        if self._rows is not None:
            return _gemini_reply(self._rows)
        images = sum(1 for part in payload["contents"][0]["parts"] if "inline_data" in part)
        return _gemini_reply(
            [{"index": i, "ho_va_ten": f"Nguyễn Văn {i}", "confidence": self._confidence} for i in range(images)]
        )


def _config(*, gemini: dict | None = None, **overrides) -> HandwritingConfig:
    data = {
        "provider_order": ["gemini"],
        "min_confidence": 0.85,
        "min_similarity": 0.45,
        "cache_enabled": True,
        "gemini": {
            "enabled": False,
            "api_key": "test-key",
            "model": "gemini-test",
            "batch_size": 10,
            "max_requests_per_day": 100,
            "max_requests_per_minute": 100,
            "timeout_seconds": 5,
        },
    }
    if gemini:
        data["gemini"] = {**data["gemini"], **gemini}
    data.update(overrides)
    return HandwritingConfig.from_dict(data)


def test_gemini_batches_and_only_receives_name_crops(tmp_path):
    transport = FakeGemini()
    service = HandwritingService(_config(gemini={"enabled": True}), tmp_path, transports={"gemini": transport})
    crops = [b"a", b"b", b"c"]
    results = service.extract([None, None, None], crops)

    assert len(transport.calls) == 1
    assert [item.name for item in results] == ["Nguyễn Văn 0", "Nguyễn Văn 1", "Nguyễn Văn 2"]
    parts = transport.calls[0][1]["contents"][0]["parts"]
    assert [p["inline_data"]["data"] for p in parts if "inline_data" in p] == [
        base64.b64encode(c).decode("ascii") for c in crops
    ]


def test_cache_avoids_second_request(tmp_path):
    transport = FakeGemini()
    service = HandwritingService(_config(gemini={"enabled": True}), tmp_path, transports={"gemini": transport})
    first = service.extract([None], [b"same-image"])
    second = service.extract([None], [b"same-image"])
    assert len(transport.calls) == 1
    assert first[0].name == second[0].name == "Nguyễn Văn 0"


def test_quota_stops_requests_and_returns_errors(tmp_path):
    transport = FakeGemini()
    service = HandwritingService(
        _config(gemini={"enabled": True, "batch_size": 2, "max_requests_per_day": 1}),
        tmp_path,
        transports={"gemini": transport},
    )
    results = service.extract([None] * 4, [b"1", b"2", b"3", b"4"])
    assert len(transport.calls) == 1
    assert results[0].is_usable() and results[1].is_usable()
    assert all(not item.is_usable() for item in results[2:])


def test_json_fence_is_accepted(tmp_path):
    def transport(url: str, payload: dict, timeout: int) -> dict:
        return _gemini_reply_raw('```json\n{"results":[{"index":0,"ho_va_ten":"Lê Minh Trí","confidence":0.9}]}\n```')

    service = HandwritingService(_config(gemini={"enabled": True}), tmp_path, transports={"gemini": transport})
    assert service.extract([None], [b"x"])[0].name == "Lê Minh Trí"


def _gemini_reply_raw(text: str) -> dict:
    return {"candidates": [{"content": {"parts": [{"text": text}]}}]}


def test_gemini_provider_test_connection():
    provider = GeminiProvider("key", "model", transport=lambda _u, _p, _t: _gemini_reply_raw("OK"))
    assert provider.test_connection() == "OK"


def test_quota_snapshot_function_handles_missing_file(tmp_path):
    snapshot = quota_snapshot(tmp_path)
    assert snapshot["requests"] == 0 and snapshot["images"] == 0


def test_clean_name_text_strips_label_and_numbering():
    assert clean_name_text("1.HQ VÀ TÊN. Lê Minh Trí") == "Lê Minh Trí"
    assert clean_name_text("1.Hợp VÀ Tên. Nguyên Hoàng Nam") == "Nguyên Hoàng Nam"
    assert clean_name_text("Trần Khánh Vy") == "Trần Khánh Vy"
    assert clean_name_text("Tên: Bùi Nhã Uyên") == "Bùi Nhã Uyên"
    assert clean_name_text("") == ""


def test_text_row_is_parsed_as_name():
    _, extraction = extraction_from_row({"index": 0, "text": "1.HQ VÀ TÊN. Bùi Nhã Uyên"}, "gemini", "m")
    assert extraction.name == "Bùi Nhã Uyên"


def test_gemini_name_crop_prompt_requests_confidence(tmp_path):
    service = HandwritingService(_config(gemini={"enabled": True}), tmp_path, transports={"gemini": FakeGemini()})
    prompt = service._name_prompt()
    assert '"ho_va_ten"' in prompt and '"confidence"' in prompt and "sdt_hoc_sinh" not in prompt


def test_extract_fields_batch_supports_multiple_custom_keys(tmp_path):
    class DynamicGemini:
        def __init__(self):
            self.calls = []

        def __call__(self, url, payload, timeout):
            self.calls.append((url, payload))
            prompt_text = payload["contents"][0]["parts"][0]["text"]
            rows = (
                [{"index": 0, "text": "THPT Sa Đéc", "confidence": 0.94}]
                if "Trường" in prompt_text
                else [{"index": 0, "ho_va_ten": "Nguyễn Hoàng Nam", "confidence": 0.97}]
            )
            return _gemini_reply(rows)

    gemini = DynamicGemini()
    service = HandwritingService(_config(gemini={"enabled": True}), tmp_path, transports={"gemini": gemini})
    out = service.extract_fields_batch(
        full_images=[None],
        field_crops=[{"ho_ten": b"crop_name", "truong": b"crop_school"}],
        key_labels={"ho_ten": "Họ và tên", "truong": "Trường"},
        name_keys={"ho_ten"},
    )
    assert len(gemini.calls) == 2
    assert out[0]["ho_ten"].value_for("ho_ten", "name") == "Nguyễn Hoàng Nam"
    assert out[0]["truong"].value_for("truong") == "THPT Sa Đéc"
    assert out[0]["truong"].confidence_for("truong") == 0.94


def test_build_field_prompt_for_multi_choice():
    prompt = build_field_prompt(
        "nhu_cau",
        "Nhu cầu học tập",
        "gemini",
        value_type="multi_choice",
        options=["Tiếng Anh", "Truyền Thông Đa Phương Tiện"],
    )
    assert ("checkbox" in prompt or "tick" in prompt) and "Nhu cầu học tập" in prompt
    assert "Tiếng Anh | Truyền Thông Đa Phương Tiện" in prompt


def test_extract_fields_batch_includes_key_options_in_prompt(tmp_path):
    class CaptureGemini:
        def __init__(self):
            self.prompts = []

        def __call__(self, _url, payload, _timeout):
            self.prompts.append(payload["contents"][0]["parts"][0]["text"])
            return _gemini_reply([{"index": 0, "text": "Tiếng Anh", "confidence": 0.96}])

    gemini = CaptureGemini()
    service = HandwritingService(_config(gemini={"enabled": True}), tmp_path, transports={"gemini": gemini})
    out = service.extract_fields_batch(
        full_images=[None],
        field_crops=[{"nganh_quan_tam": b"crop_major"}],
        key_labels={"nganh_quan_tam": "Ngành quan tâm"},
        key_value_types={"nganh_quan_tam": "multi_choice"},
        key_options={"nganh_quan_tam": ["Tiếng Anh", "Kế toán doanh nghiệp"]},
    )
    assert len(gemini.prompts) == 1
    assert "Tiếng Anh | Kế toán doanh nghiệp" in gemini.prompts[0]
    assert out[0]["nganh_quan_tam"].value_for("nganh_quan_tam") == "Tiếng Anh"
