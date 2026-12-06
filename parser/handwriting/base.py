"""Shared primitives for Gemini crop-only handwriting extraction."""

from __future__ import annotations

import base64
import json
import re
import unicodedata
from dataclasses import dataclass, field

import numpy as np


class HandwritingError(RuntimeError):
    pass


class QuotaExceeded(HandwritingError):
    pass


@dataclass
class FormExtraction:
    """One provider response for one image."""

    name: str = ""
    student_phone: str = ""
    parent_phone: str = ""
    confidence: float = 0.0
    raw_text: str = ""
    notes: str = ""
    provider: str = ""
    model: str = ""
    error: str | None = None
    fields: dict[str, str] = field(default_factory=dict)
    field_confidences: dict[str, float] = field(default_factory=dict)

    def has_name(self) -> bool:
        return bool(self.name.strip()) and not self.error

    def is_usable(self) -> bool:
        return (
            self.has_name()
            or bool(self.student_phone or self.parent_phone)
            or any(str(v).strip() for v in self.fields.values())
        )

    def value_for(self, key: str, value_type: str = "") -> str:
        if key in self.fields and str(self.fields[key]).strip():
            return str(self.fields[key]).strip()
        vtype = (value_type or "").strip().lower()
        key_lower = key.strip().lower()
        if vtype == "name" or key_lower in {"ho_ten", "ho_va_ten", "name", "full_name"}:
            return self.name.strip()
        if vtype == "phone" or key_lower in {"so_dien_thoai", "sdt", "phone"}:
            return self.student_phone.strip()
        return self.name.strip() if (self.name.strip() and not self.fields) else ""

    def confidence_for(self, key: str) -> float:
        return self.field_confidences.get(key, self.confidence)


def encode_jpeg(
    image: np.ndarray, max_side: int = 1600, quality: int = 90, upscale_below: int = 0
) -> bytes:
    """Encode an image as JPEG, optionally upscaling small crops."""
    import cv2

    crop = image
    height, width = crop.shape[:2]
    longest = max(height, width)
    if upscale_below and longest and longest < upscale_below:
        scale = upscale_below / float(longest)
        crop = cv2.resize(
            crop, (max(1, int(width * scale)), max(1, int(height * scale))), interpolation=cv2.INTER_CUBIC
        )
    elif longest > max_side:
        scale = max_side / float(longest)
        crop = cv2.resize(
            crop, (max(1, int(width * scale)), max(1, int(height * scale))), interpolation=cv2.INTER_AREA
        )
    ok, encoded = cv2.imencode(".jpg", crop, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise HandwritingError("Không nén được ảnh để gửi OCR.")
    return encoded.tobytes()


def image_b64(image: bytes) -> str:
    return base64.b64encode(image).decode("ascii")


_NAME_LABEL_RE = re.compile(r"t\s*e\s*n")
_NUM_PREFIX_RE = re.compile(r"^\s*\d+\s*[\.\)\-:]\s*")


def clean_name_text(text: str) -> str:
    """Pull the handwritten name out of a free-form model line."""
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    if not lines:
        return ""
    chosen = lines[0]
    chars: list[str] = []
    index_map: list[int] = []
    for index, char in enumerate(chosen):
        base = "".join(
            c for c in unicodedata.normalize("NFD", char) if unicodedata.category(c) != "Mn"
        ).replace("đ", "d").replace("Đ", "D").lower()
        for item in base:
            chars.append(item)
            index_map.append(index)
    match = _NAME_LABEL_RE.search("".join(chars))
    if match:
        chosen = chosen[index_map[match.end() - 1] + 1 :]
    chosen = _NUM_PREFIX_RE.sub("", chosen.strip()).strip(" .:;,-")
    return re.sub(r"\s+", " ", chosen).strip()


def parse_json_payload(text: str) -> dict | list:
    """Extract a JSON object/array from a model response (fences included)."""
    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
    start, list_start = cleaned.find("{"), cleaned.find("[")
    if list_start >= 0 and (start < 0 or list_start < start):
        end = cleaned.rfind("]")
        if end > list_start:
            return json.loads(cleaned[list_start : end + 1])
    if start >= 0:
        end = cleaned.rfind("}")
        if end > start:
            return json.loads(cleaned[start : end + 1])
    return json.loads(cleaned)


def rows_from_payload(payload: dict | list) -> list[dict]:
    rows = payload if isinstance(payload, list) else (payload.get("results") or payload.get("data") or [payload])
    return [row for row in rows if isinstance(row, dict)]


_RESERVED_ROW_KEYS = {
    "index", "confidence", "confidences", "raw_text", "notes", "text", "fields",
    "ho_va_ten", "ho_ten", "name", "sdt_hoc_sinh", "so_dien_thoai", "phone",
    "sdt_phu_huynh", "parent_phone",
}


def extraction_from_row(
    row: dict, provider: str, model: str, fallback_index: int = 0
) -> tuple[int, FormExtraction]:
    try:
        index = int(row.get("index", fallback_index))
    except (TypeError, ValueError):
        index = fallback_index
    try:
        confidence = max(0.0, min(1.0, float(row.get("confidence") or 0.0)))
    except (TypeError, ValueError):
        confidence = 0.0

    name = str(row.get("ho_va_ten") or row.get("ho_ten") or row.get("name") or "").strip()
    if not name:
        name = clean_name_text(row.get("text") or "")

    fields: dict[str, str] = {}
    if isinstance(row.get("fields"), dict):
        fields = {str(k): str(v).strip() for k, v in row["fields"].items() if v is not None and str(v).strip()}
    for k, v in row.items():
        if k not in _RESERVED_ROW_KEYS and v is not None and str(v).strip():
            fields.setdefault(str(k), str(v).strip())

    field_confidences: dict[str, float] = {}
    if isinstance(row.get("confidences"), dict):
        for k, v in row["confidences"].items():
            try:
                field_confidences[str(k)] = max(0.0, min(1.0, float(v)))
            except (TypeError, ValueError):
                pass

    return index, FormExtraction(
        name=name,
        student_phone=str(row.get("sdt_hoc_sinh") or row.get("so_dien_thoai") or row.get("phone") or "").strip(),
        parent_phone=str(row.get("sdt_phu_huynh") or row.get("parent_phone") or "").strip(),
        confidence=confidence,
        raw_text=str(row.get("raw_text") or ""),
        notes=str(row.get("notes") or ""),
        provider=provider,
        model=model,
        fields=fields,
        field_confidences=field_confidences,
    )


def build_field_prompt(
    key_name: str,
    key_label: str,
    provider_name: str = "gemini",
    value_type: str = "",
    options: list[str] | None = None,
) -> str:
    del provider_name
    label_hint = key_label or key_name
    vtype = (value_type or "").strip().lower()
    cleaned_opts = [str(o).strip() for o in (options or []) if str(o).strip()]
    opts_hint = ""
    if cleaned_opts:
        extra = " Nếu có nhiều mục, nối lại bằng dấu phẩy ', '." if vtype == "multi_choice" else ""
        opts_hint = (
            f"\nDanh sách lựa chọn chuẩn trên form (phân tách bởi '|'): {' | '.join(cleaned_opts)}.\n"
            f"Hãy ánh xạ mỗi giá trị về ĐÚNG tên chuẩn trong danh sách trên.{extra}"
            " Nếu không khớp mục nào thì giữ nguyên chữ đọc được."
        )
    if vtype in {"choice", "multi_choice"}:
        return (
            "Bạn là bộ đọc phiếu khảo sát tiếng Việt chính xác.\n"
            f"Mỗi ảnh là vùng cắt của mục '{label_hint}' chứa các ô chọn (checkbox/radio) hoặc chữ viết tay.\n"
            "Hãy đọc các mục được đánh dấu tick (✓, ✗, tô đậm) hoặc viết tay, bỏ qua ô trống. "
            "Nếu có nhiều mục được chọn, nối lại bằng dấu phẩy ', '."
            f"{opts_hint}\n"
            'Trả về JSON theo schema:\n{"results": [{"index": 0, "text": "<mục 1, mục 2>", "confidence": 0.95}]}\n'
            '- confidence từ 0.0 đến 1.0; nếu không có mục nào để text = "" và confidence = 0.0.'
        )
    return (
        "Bạn là bộ đọc OCR chữ viết tay tiếng Việt chính xác.\n"
        f"Mỗi ảnh là vùng cắt chứa nhãn '{label_hint}' và giá trị điền của người dùng.\n"
        f"Hãy đọc chính xác phần giá trị (bỏ phần nhãn in sẵn nếu có, giữ nguyên dấu tiếng Việt).{opts_hint}\n"
        'Trả về JSON theo schema:\n{"results": [{"index": 0, "text": "<giá trị>", "confidence": 0.95}]}\n'
        '- confidence từ 0.0 đến 1.0; nếu trống hoặc không đọc được để text = "" và confidence = 0.0.'
    )
