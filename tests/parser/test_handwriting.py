from __future__ import annotations

import base64
import json

import pytest

from parser.handwriting import HandwritingService, quota_snapshot
from parser.handwriting.gemini import GeminiProvider


def _gemini_reply(rows: list[dict]) -> dict:
    return {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {"text": json.dumps({"results": rows}, ensure_ascii=False)}
                    ]
                }
            }
        ]
    }


def _ollama_reply(rows: list[dict]) -> dict:
    return {
        "message": {
            "content": json.dumps({"results": rows}, ensure_ascii=False)
        }
    }


class FakeGemini:
    def __init__(self, rows: list[dict] | None = None, confidence: float = 0.95) -> None:
        self.calls: list[tuple[str, dict, int]] = []
        self._rows = rows
        self._confidence = confidence

    def __call__(self, url: str, payload: dict, timeout: int) -> dict:
        self.calls.append((url, payload, timeout))
        if self._rows is not None:
            return _gemini_reply(self._rows)
        images = sum(
            1 for part in payload["contents"][0]["parts"] if "inline_data" in part
        )
        rows = [
            {
                "index": index,
                "ho_va_ten": f"Nguyễn Văn {index}",
                "confidence": self._confidence,
            }
            for index in range(images)
        ]
        return _gemini_reply(rows)


class FakeOllama:
    def __init__(self, rows: list[dict] | None = None, confidence: float = 0.95) -> None:
        self.calls: list[tuple[str, dict, int]] = []
        self._rows = rows
        self._confidence = confidence

    def __call__(self, url: str, payload: dict, timeout: int) -> dict:
        self.calls.append((url, payload, timeout))
        if url.endswith("/api/chat"):
            if self._rows is not None:
                return _ollama_reply(self._rows)
            rows = [
                {
                    "index": 0,
                    "ho_va_ten": "Bùi Nhã Uyên",
                    "sdt_hoc_sinh": "0799769482",
                    "confidence": self._confidence,
                }
            ]
            return _ollama_reply(rows)
        return {"done": True}


def _config(*, ollama: dict | None = None, gemini: dict | None = None, **overrides):
    data = {
        "provider_order": ["ollama", "gemini"],
        "min_confidence": 0.85,
        "min_similarity": 0.45,
        "cache_enabled": True,
        "ollama": {
            "enabled": False,
            "base_url": "http://127.0.0.1:9",
            "model": "glm-test",
            "image_scope": "full_form",
            "batch_size": 1,
            "timeout_seconds": 5,
        },
        "gemini": {
            "enabled": False,
            "api_key": "test-key",
            "model": "gemini-test",
            "fallback_model": "",
            "batch_size": 10,
            "max_requests_per_day": 100,
            "max_requests_per_minute": 100,
            "timeout_seconds": 5,
        },
    }
    if ollama:
        data["ollama"] = {**data["ollama"], **ollama}
    if gemini:
        data["gemini"] = {**data["gemini"], **gemini}
    data.update(overrides)
    from shared.models import HandwritingConfig

    return HandwritingConfig.from_dict(data)


@pytest.fixture(autouse=True)
def _force_http_ollama(monkeypatch):
    # The optional ollama package must never hit a real server during tests.
    import parser.handwriting.ollama as ollama_module

    monkeypatch.setattr(ollama_module, "_ollama", None)


def test_gemini_batches_and_only_receives_name_crops(tmp_path):
    transport = FakeGemini()
    service = HandwritingService(
        _config(gemini={"enabled": True}),
        tmp_path,
        transports={"gemini": transport},
    )

    crops = [b"a", b"b", b"c"]
    results = service.extract([None, None, None], crops)

    assert len(transport.calls) == 1
    assert [item.name for item in results] == [
        "Nguyễn Văn 0",
        "Nguyễn Văn 1",
        "Nguyễn Văn 2",
    ]
    parts = transport.calls[0][1]["contents"][0]["parts"]
    sent = [part["inline_data"]["data"] for part in parts if "inline_data" in part]
    assert sent == [base64.b64encode(crop).decode("ascii") for crop in crops]


def test_cache_avoids_second_request(tmp_path):
    transport = FakeGemini()
    service = HandwritingService(
        _config(gemini={"enabled": True}), tmp_path, transports={"gemini": transport}
    )

    first = service.extract([None], [b"same-image"])
    second = service.extract([None], [b"same-image"])

    assert len(transport.calls) == 1
    assert first[0].name == second[0].name == "Nguyễn Văn 0"


def test_quota_stops_requests_and_returns_errors(tmp_path):
    transport = FakeGemini()
    service = HandwritingService(
        _config(
            gemini={"enabled": True, "batch_size": 2, "max_requests_per_day": 1}
        ),
        tmp_path,
        transports={"gemini": transport},
    )

    results = service.extract([None] * 4, [b"1", b"2", b"3", b"4"])

    assert len(transport.calls) == 1
    assert results[0].is_usable()
    assert results[1].is_usable()
    assert all(not item.is_usable() for item in results[2:])


def test_json_fence_is_accepted(tmp_path):
    def transport(url: str, payload: dict, timeout: int) -> dict:
        return {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {
                                "text": '```json\n{"results":[{"index":0,"ho_va_ten":"Lê Minh Trí","confidence":0.9}]}\n```'
                            }
                        ]
                    }
                }
            ]
        }

    service = HandwritingService(
        _config(gemini={"enabled": True}), tmp_path, transports={"gemini": transport}
    )
    results = service.extract([None], [b"x"])

    assert results[0].name == "Lê Minh Trí"


def test_ollama_full_form_returns_name_and_phone_and_unloads(tmp_path):
    transport = FakeOllama()
    service = HandwritingService(
        _config(ollama={"enabled": True}), tmp_path, transports={"ollama": transport}
    )

    results = service.extract([b"full-image"], [None])

    assert results[0].name == "Bùi Nhã Uyên"
    assert results[0].student_phone == "0799769482"
    assert results[0].provider == "ollama"
    assert transport.calls[0][0].endswith("/api/chat")
    images = transport.calls[0][1]["messages"][0]["images"]
    assert images == [base64.b64encode(b"full-image").decode("ascii")]

    service.release()
    unload = [call for call in transport.calls if call[0].endswith("/api/generate")]
    assert unload and unload[-1][1]["keep_alive"] == 0


def test_low_confidence_ollama_falls_back_to_gemini_crop(tmp_path):
    ollama = FakeOllama(
        rows=[{"index": 0, "ho_va_ten": "Sai Tên", "confidence": 0.2}]
    )
    gemini = FakeGemini(
        rows=[{"index": 0, "ho_va_ten": "Đúng Tên", "confidence": 0.95}]
    )
    service = HandwritingService(
        _config(ollama={"enabled": True}, gemini={"enabled": True}),
        tmp_path,
        transports={"ollama": ollama, "gemini": gemini},
    )

    results = service.extract([b"full"], [b"crop"])

    assert results[0].name == "Đúng Tên"
    assert results[0].provider == "gemini"
    assert len(ollama.calls) == 1
    assert len(gemini.calls) == 1


def test_sidecar_restarts_for_the_next_chunk(tmp_path, monkeypatch):
    import parser.handwriting.service as service_module

    starts: list[object] = []

    class FakeSidecar:
        managed = True
        process = object()
        message = ""

        def stop(self) -> None:
            return None

    def fake_start(config):
        starts.append(config)
        return FakeSidecar()

    monkeypatch.setattr(service_module, "maybe_start_ollama", fake_start)
    transport = FakeOllama()
    service = HandwritingService(
        _config(ollama={"enabled": True}), tmp_path, transports={"ollama": transport}
    )

    service.extract([b"first"], [None])
    service.release()
    service.extract([b"second"], [None])

    assert len(starts) == 2


def test_gemini_provider_test_connection():
    provider = GeminiProvider(
        "key",
        "model",
        transport=lambda url, payload, timeout: {
            "candidates": [{"content": {"parts": [{"text": "OK"}]}}]
        },
    )
    assert provider.test_connection() == "OK"


def test_quota_snapshot_function_handles_missing_file(tmp_path):
    snapshot = quota_snapshot(tmp_path)

    assert snapshot["requests"] == 0
    assert snapshot["images"] == 0


def test_clean_name_text_strips_label_and_numbering():
    from parser.handwriting.base import clean_name_text

    assert clean_name_text("1.HQ VÀ TÊN. Lê Minh Trí") == "Lê Minh Trí"
    assert clean_name_text("1.Hợp VÀ Tên. Nguyên Hoàng Nam") == "Nguyên Hoàng Nam"
    assert clean_name_text("Trần Khánh Vy") == "Trần Khánh Vy"
    assert clean_name_text("Tên: Bùi Nhã Uyên") == "Bùi Nhã Uyên"
    assert clean_name_text("") == ""


def test_text_row_is_parsed_as_name():
    from parser.handwriting.base import extraction_from_row

    _, extraction = extraction_from_row(
        {"index": 0, "text": "1.HQ VÀ TÊN. Bùi Nhã Uyên"}, "ollama", "m"
    )

    assert extraction.name == "Bùi Nhã Uyên"


def test_name_crop_scope_uses_the_name_crop_prompt(tmp_path):
    service = HandwritingService(
        _config(ollama={"enabled": True, "image_scope": "name_crop"}),
        tmp_path,
        transports={"ollama": FakeOllama()},
    )

    prompt = service._prompt_for("ollama")

    assert '"text"' in prompt
    assert "sdt_hoc_sinh" not in prompt


def test_full_form_scope_uses_the_full_form_prompt(tmp_path):
    service = HandwritingService(
        _config(ollama={"enabled": True, "image_scope": "full_form"}),
        tmp_path,
        transports={"ollama": FakeOllama()},
    )

    prompt = service._prompt_for("ollama")

    assert "sdt_hoc_sinh" in prompt


def test_gemini_name_crop_prompt_requests_confidence(tmp_path):
    service = HandwritingService(
        _config(gemini={"enabled": True, "image_scope": "name_crop"}),
        tmp_path,
        transports={"gemini": FakeGemini()},
    )

    prompt = service._prompt_for("gemini")

    assert '"ho_va_ten"' in prompt
    assert '"confidence"' in prompt
    assert "sdt_hoc_sinh" not in prompt


def test_trusted_gemini_name_is_not_replaced_by_ollama(tmp_path):
    gemini = FakeGemini(
        rows=[{"index": 0, "ho_va_ten": "Đúng Tên", "confidence": 0.4}]
    )
    ollama = FakeOllama(
        rows=[{"index": 0, "ho_va_ten": "Sai Tên", "confidence": 0.99}]
    )
    service = HandwritingService(
        _config(
            provider_order=["gemini", "ollama"],
            ollama={"enabled": True, "image_scope": "name_crop"},
            gemini={"enabled": True},
        ),
        tmp_path,
        transports={"gemini": gemini, "ollama": ollama},
    )

    results = service.extract([None], [b"crop"])

    assert results[0].name == "Đúng Tên"
    assert results[0].provider == "gemini"
    # The cloud reading is kept even with low confidence; the local model is
    # never consulted for an image Gemini already read.
    assert ollama.calls == []


def test_extract_fields_batch_supports_multiple_custom_keys(tmp_path):
    class DynamicGemini:
        def __init__(self):
            self.calls = []

        def __call__(self, url, payload, timeout):
            self.calls.append((url, payload))
            parts = payload["contents"][0]["parts"]
            prompt_text = parts[0]["text"]
            if "Trường" in prompt_text:
                rows = [{"index": 0, "text": "THPT Sa Đéc", "confidence": 0.94}]
            else:
                rows = [{"index": 0, "ho_va_ten": "Nguyễn Hoàng Nam", "confidence": 0.97}]
            return {
                "candidates": [
                    {"content": {"parts": [{"text": json.dumps({"results": rows})}]}}
                ]
            }

    gemini = DynamicGemini()
    service = HandwritingService(
        _config(gemini={"enabled": True, "image_scope": "name_crop"}),
        tmp_path,
        transports={"gemini": gemini},
    )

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
    from parser.handwriting.base import build_field_prompt

    prompt = build_field_prompt(
        "nhu_cau",
        "Nhu cầu học tập",
        "gemini",
        value_type="multi_choice",
        options=["Tiếng Anh", "Truyền Thông Đa Phương Tiện"],
    )
    assert "checkbox" in prompt or "tick" in prompt
    assert "Nhu cầu học tập" in prompt
    assert "Tiếng Anh | Truyền Thông Đa Phương Tiện" in prompt


def test_extract_fields_batch_includes_key_options_in_prompt(tmp_path):
    class CaptureGemini:
        def __init__(self):
            self.prompts = []

        def __call__(self, url, payload, timeout):
            self.prompts.append(payload["contents"][0]["parts"][0]["text"])
            rows = [{"index": 0, "text": "Tiếng Anh", "confidence": 0.96}]
            return {
                "candidates": [
                    {"content": {"parts": [{"text": json.dumps({"results": rows})}]}}
                ]
            }

    gemini = CaptureGemini()
    service = HandwritingService(
        _config(gemini={"enabled": True, "image_scope": "name_crop"}),
        tmp_path,
        transports={"gemini": gemini},
    )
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

