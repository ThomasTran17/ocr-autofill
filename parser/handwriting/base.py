"""Shared primitives for handwriting extraction providers."""

from __future__ import annotations

import base64
import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

import numpy as np

from shared.paths import resolve_data_path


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
        if self.name.strip() and not self.fields:
            return self.name.strip()
        return ""

    def confidence_for(self, key: str) -> float:
        if key in self.field_confidences:
            return self.field_confidences[key]
        return self.confidence


# Backwards-compatible alias used by the parser/review code.
NameExtraction = FormExtraction


class HandwritingProvider(Protocol):
    name: str
    model: str
    image_scope: str
    batch_size: int

    def extract(self, images: list[bytes], prompt: str) -> list[FormExtraction]: ...

    def test_connection(self) -> str: ...

    def release(self) -> None: ...


def load_prompt(path: str, fallback: str) -> str:
    """Load a configurable prompt file, falling back to a built-in default."""

    if not path.strip():
        return fallback
    resolved = Path(path).expanduser()
    if not resolved.is_absolute():
        resolved = resolve_data_path(path)
    try:
        text = resolved.read_text(encoding="utf-8").strip()
    except OSError:
        return fallback
    return text or fallback


def encode_jpeg(
    image: np.ndarray,
    max_side: int = 1600,
    quality: int = 90,
    upscale_below: int = 0,
) -> bytes:
    """Encode an image as JPEG, keeping uploads small for free tiers.

    ``upscale_below`` enlarges small crops (for example a tight handwriting
    line) so the vision model has more pixels to read.
    """

    import cv2

    crop = image
    height, width = crop.shape[:2]
    longest = max(height, width)
    if upscale_below and longest and longest < upscale_below:
        scale = upscale_below / float(longest)
        crop = cv2.resize(
            crop,
            (max(1, int(width * scale)), max(1, int(height * scale))),
            interpolation=cv2.INTER_CUBIC,
        )
    elif longest > max_side:
        scale = max_side / float(longest)
        crop = cv2.resize(
            crop,
            (max(1, int(width * scale)), max(1, int(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    ok, encoded = cv2.imencode(".jpg", crop, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise HandwritingError("Không nén được ảnh để gửi OCR.")
    return encoded.tobytes()


def image_b64(image: bytes) -> str:
    return base64.b64encode(image).decode("ascii")


def _ascii_with_map(text: str) -> tuple[str, list[int]]:
    """Lower-case ASCII view of ``text`` plus a map back to source indices."""

    chars: list[str] = []
    index_map: list[int] = []
    for index, char in enumerate(text):
        decomposed = unicodedata.normalize("NFD", char)
        base = "".join(
            item for item in decomposed if unicodedata.category(item) != "Mn"
        )
        base = base.replace("đ", "d").replace("Đ", "D").lower()
        for item in base:
            chars.append(item)
            index_map.append(index)
    return "".join(chars), index_map


# Models often echo the printed label ("HỌ VÀ TÊN", "HQ VÀ TÊN"...) before the
# handwritten value.  "ten" is a robust anchor after diacritic folding.
_NAME_LABEL_RE = re.compile(r"t\s*e\s*n")
_NUM_PREFIX_RE = re.compile(r"^\s*\d+\s*[\.\)\-:]\s*")


def clean_name_text(text: str) -> str:
    """Pull the handwritten name out of a free-form model line."""

    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    if not lines:
        return ""
    chosen = lines[0]
    ascii_text, index_map = _ascii_with_map(chosen)
    match = _NAME_LABEL_RE.search(ascii_text)
    if match:
        end = index_map[match.end() - 1] + 1
        chosen = chosen[end:]
    chosen = _NUM_PREFIX_RE.sub("", chosen.strip())
    chosen = chosen.strip(" .:;,-")
    return re.sub(r"\s+", " ", chosen).strip()


def parse_json_payload(text: str) -> dict | list:
    """Extract a JSON object/array from a model response (fences included)."""

    cleaned = (text or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.strip("`")
        if cleaned.lower().startswith("json"):
            cleaned = cleaned[4:]
    start = cleaned.find("{")
    list_start = cleaned.find("[")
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
    if isinstance(payload, list):
        rows = payload
    else:
        rows = payload.get("results") or payload.get("data") or [payload]
    return [row for row in rows if isinstance(row, dict)]


def extraction_from_row(
    row: dict, provider: str, model: str, fallback_index: int = 0
) -> tuple[int, FormExtraction]:
    index = row.get("index", fallback_index)
    try:
        index = int(index)
    except (TypeError, ValueError):
        index = fallback_index
    try:
        confidence = float(row.get("confidence") or 0.0)
    except (TypeError, ValueError):
        confidence = 0.0
    name = str(
        row.get("ho_va_ten") or row.get("ho_ten") or row.get("name") or ""
    ).strip()
    if not name:
        # Some models (and the plain ``text`` prompt) return the raw line.
        name = clean_name_text(row.get("text") or "")

    fields: dict[str, str] = {}
    raw_fields = row.get("fields")
    if isinstance(raw_fields, dict):
        for k, v in raw_fields.items():
            if v is not None and str(v).strip():
                fields[str(k)] = str(v).strip()
    reserved = {
        "index",
        "confidence",
        "confidences",
        "raw_text",
        "notes",
        "text",
        "fields",
        "ho_va_ten",
        "ho_ten",
        "name",
        "sdt_hoc_sinh",
        "so_dien_thoai",
        "phone",
        "sdt_phu_huynh",
        "parent_phone",
    }
    for k, v in row.items():
        if k not in reserved and v is not None and str(v).strip():
            fields.setdefault(str(k), str(v).strip())

    field_confidences: dict[str, float] = {}
    raw_confs = row.get("confidences")
    if isinstance(raw_confs, dict):
        for k, v in raw_confs.items():
            try:
                field_confidences[str(k)] = max(0.0, min(1.0, float(v)))
            except (TypeError, ValueError):
                pass

    return index, FormExtraction(
        name=name,
        student_phone=str(
            row.get("sdt_hoc_sinh")
            or row.get("so_dien_thoai")
            or row.get("phone")
            or ""
        ).strip(),
        parent_phone=str(row.get("sdt_phu_huynh") or row.get("parent_phone") or "").strip(),
        confidence=max(0.0, min(1.0, confidence)),
        raw_text=str(row.get("raw_text") or ""),
        notes=str(row.get("notes") or ""),
        provider=provider,
        model=model,
        fields=fields,
        field_confidences=field_confidences,
    )


def _options_instruction(options: list[str] | None, *, multi: bool) -> str:
    cleaned = [str(opt).strip() for opt in (options or []) if str(opt).strip()]
    if not cleaned:
        return ""
    joined = " | ".join(cleaned)
    extra = (
        " Nếu có nhiều mục, nối lại bằng dấu phẩy ', '."
        if multi
        else ""
    )
    return (
        f"\nDanh sách lựa chọn chuẩn trên form (phân tách bởi '|'): {joined}.\n"
        "Hãy ánh xạ mỗi giá trị viết tay hoặc ô được chọn (kể cả viết tắt hoặc tên gọi tương đương, "
        "vd 'Ngôn ngữ Anh' -> 'Tiếng Anh', 'Kế toán' -> 'Kế toán doanh nghiệp') về ĐÚNG tên chuẩn "
        f"trong danh sách trên.{extra}"
        " Nếu giá trị không khớp mục nào trong danh sách thì giữ nguyên chữ đọc được."
    )


def build_field_prompt(
    key_name: str,
    key_label: str,
    provider_name: str,
    value_type: str = "",
    options: list[str] | None = None,
) -> str:
    label_hint = key_label or key_name
    vtype = (value_type or "").strip().lower()
    opts_hint = _options_instruction(options, multi=(vtype == "multi_choice"))
    if vtype in {"choice", "multi_choice"}:
        if provider_name == "ollama":
            return (
                f"Đọc các mục được đánh dấu tick (✓/✗) hoặc viết tay ở phần '{label_hint}' trong ảnh cắt.{opts_hint}\n"
                "Chỉ trả về đúng 1 dòng theo định dạng:\n"
                "text: <các mục được chọn, phân tách bằng dấu phẩy; để trống nếu không có>"
            )
        return (
            "Bạn là bộ đọc phiếu khảo sát tiếng Việt chính xác.\n"
            f"Mỗi ảnh là vùng cắt của mục '{label_hint}' chứa các ô chọn (checkbox/radio) hoặc chữ viết tay.\n"
            "Hãy đọc các mục được đánh dấu tick (✓, ✗, tô đậm) hoặc các mục viết tay, bỏ qua ô trống.\n"
            "Nếu có nhiều mục được chọn, nối lại bằng dấu phẩy ', '."
            f"{opts_hint}\n"
            "Trả về JSON theo schema:\n"
            '{"results": [{"index": 0, "text": "<mục 1, mục 2>", "confidence": 0.95}]}\n'
            "- confidence: mức độ chắc chắn thực tế từ 0.0 đến 1.0 (nếu mờ hoặc không chắc, đặt < 0.7).\n"
            '- Nếu không có mục nào được chọn/viết, để text = "" và confidence = 0.0.'
        )
    if provider_name == "ollama":
        return (
            "Đọc chính xác giá trị viết tay hoặc in trên dòng tương ứng với nhãn "
            f"'{label_hint}' trong ảnh cắt.{opts_hint}\n"
            "Chỉ trả về đúng 1 dòng theo định dạng:\n"
            "text: <giá trị đọc được hoặc để trống nếu không đọc được>"
        )
    return (
        "Bạn là bộ đọc OCR chữ viết tay tiếng Việt chính xác.\n"
        f"Mỗi ảnh là vùng cắt chứa nhãn '{label_hint}' và giá trị điền của người dùng.\n"
        f"Hãy đọc chính xác phần giá trị (bỏ phần nhãn in sẵn nếu có, giữ nguyên dấu tiếng Việt).{opts_hint}\n"
        "Trả về JSON theo schema:\n"
        '{"results": [{"index": 0, "text": "<giá trị>", "confidence": 0.95}]}\n'
        "- confidence: mức độ chắc chắn thực tế từ 0.0 đến 1.0 (nếu mờ hoặc không chắc, đặt < 0.7).\n"
        "- Nếu không đọc được hoặc trống, để text = \"\" và confidence = 0.0."
    )


def build_multi_field_prompt(
    keys: list[tuple[str, str]],
    provider_name: str,
    key_options: dict[str, list[str]] | None = None,
) -> str:
    lines: list[str] = []
    for key_name, label in keys:
        opts = (key_options or {}).get(key_name) or []
        opts_clean = [str(o).strip() for o in opts if str(o).strip()]
        if opts_clean:
            lines.append(
                f"- {key_name}: {label or key_name} (ánh xạ về đúng tên trong: {' | '.join(opts_clean)})"
            )
        else:
            lines.append(f"- {key_name}: {label or key_name}")
    fields_desc = "\n".join(lines)
    if provider_name == "ollama":
        return (
            "Đọc các trường thông tin sau từ phiếu trong ảnh:\n"
            f"{fields_desc}\n"
            "Trả về JSON thuần gồm các key trên, để chuỗi rỗng nếu không đọc được."
        )
    return (
        "Đọc các trường thông tin sau từ ảnh:\n"
        f"{fields_desc}\n"
        "Trả về JSON theo schema:\n"
        '{"results": [{"index": 0, "fields": {<key>: <value>}, "confidence": 0.95}]}'
    )
