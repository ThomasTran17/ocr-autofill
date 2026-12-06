"""Data models shared by the parser, autofill, and GUI layers."""

from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import MISSING, dataclass, field, fields, is_dataclass
from pathlib import Path
from typing import Any, Union, get_args, get_origin, get_type_hints

from shared.constants import (
    DEFAULT_BROWSER_PROFILE_DIR,
    DEFAULT_CONFIDENCE_THRESHOLD,
    DEFAULT_MAX_IMAGE_SIDE_PX,
    DEFAULT_OUTPUT_DIR,
)

_TYPE_HINTS_CACHE: dict[type, dict[str, Any]] = {}


def normalize_text(text: str | None, *, keep_spaces: bool = True) -> str:
    """Fold Vietnamese diacritics/đ and strip non-alphanumeric characters."""
    raw = (text or "").replace("đ", "d").replace("Đ", "D")
    ascii_text = "".join(ch for ch in unicodedata.normalize("NFKD", raw) if not unicodedata.combining(ch)).lower()
    cleaned = re.sub(r"[^a-z0-9]+", " " if keep_spaces else "", ascii_text)
    return cleaned.strip() if keep_spaces else cleaned


def _coerce(ann: Any, raw: Any, default: Any) -> Any:
    origin = get_origin(ann)
    if origin is Union:
        args = [a for a in get_args(ann) if a is not type(None)]
        if raw is None:
            return None if type(None) in get_args(ann) else default
        ann, origin = (args[0] if args else str), get_origin(args[0] if args else str)

    if is_dataclass(ann):
        return _from_dict(ann, raw)
    if origin is list:
        if not raw:
            return [] if isinstance(raw, list) else default
        item_t = get_args(ann)[0]
        if is_dataclass(item_t):
            return [_from_dict(item_t, x) for x in raw]
        seq = [p.strip() for p in raw.split(",")] if isinstance(raw, str) else list(raw)
        if item_t is float:
            out: list[float] = []
            for x in seq:
                try:
                    out.append(float(x))
                except (TypeError, ValueError):
                    pass
            return out
        return [str(x).strip() for x in seq if str(x).strip()]
    if origin is dict:
        val_t = get_args(ann)[1]
        if isinstance(raw, str):
            pairs = (p.split("=", 1) for p in re.split(r"[,;\n]+", raw) if "=" in p)
            return {k.strip(): v.strip() for k, v in pairs if k.strip() and v.strip()}
        if not isinstance(raw, dict):
            return {}
        if is_dataclass(val_t):
            return {str(k): _from_dict(val_t, v) for k, v in raw.items()}
        if val_t is str:
            return {str(k).strip(): str(v).strip() for k, v in raw.items() if str(k).strip() and str(v).strip()}
        return dict(raw)
    if raw is None:
        return default
    if ann is bool:
        return raw.strip().lower() in {"1", "true", "yes", "on"} if isinstance(raw, str) else bool(raw)
    if ann in (int, float):
        try:
            return ann(raw)
        except (TypeError, ValueError):
            return default
    return str(raw)


def _from_dict(cls: type, data: dict[str, Any] | None) -> Any:
    data = data or {}
    hints = _TYPE_HINTS_CACHE.setdefault(cls, get_type_hints(cls))
    kwargs: dict[str, Any] = {}
    for f in fields(cls):
        default = f.default_factory() if f.default_factory is not MISSING else (None if f.default is MISSING else f.default)
        if f.name in data:
            kwargs[f.name] = _coerce(hints[f.name], data[f.name], default)
        elif is_dataclass(hints.get(f.name)):
            kwargs[f.name] = _from_dict(hints[f.name], None)
    return cls(**kwargs)


def _to_dict(obj: Any) -> Any:
    if is_dataclass(obj):
        return {
            f.name: (round(v, 4) if f.name in {"confidence", "similarity"} and isinstance(v, float) else _to_dict(v))
            for f in fields(obj)
            for v in (getattr(obj, f.name),)
        }
    if isinstance(obj, list):
        return [_to_dict(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _to_dict(v) for k, v in obj.items()}
    return obj


class _JsonModel:
    @classmethod
    def from_dict(cls, data: dict[str, Any] | None):
        return _from_dict(cls, data)

    def to_dict(self) -> dict[str, Any]:
        return _to_dict(self)


def apply_value_aliases(value: Any, aliases: dict[str, str] | None, *, multi: bool = False) -> str:
    """Map raw or handwritten values to canonical form values using aliases."""
    text = str(value or "").strip()
    if not text or not aliases:
        return text
    norm_map = {normalize_text(k): str(v).strip() for k, v in aliases.items() if normalize_text(k) and str(v).strip()}
    if not norm_map:
        return text
    if not multi:
        return norm_map.get(normalize_text(text), text)
    out, seen = [], set()
    for part in (p.strip() for p in re.split(r"[,;\n|]+", text) if p.strip()):
        resolved = norm_map.get(normalize_text(part), part)
        key = normalize_text(resolved) or resolved
        if key not in seen:
            seen.add(key)
            out.append(resolved)
    return ", ".join(out)


def _infer_value_type(key: str, image_label: str, label: str = "") -> str:
    key_norm = key.strip().lower()
    combined = " ".join(normalize_text(p) for p in (key, image_label, label) if p)
    tokens = set(combined.split())
    if key_norm in {"so_dien_thoai", "sdt", "phone"} or "sdt" in tokens or "dien thoai" in combined or "phone" in tokens:
        return "phone"
    if key_norm in {"ho_ten", "ho_va_ten", "name", "full_name"} or ("ho" in tokens and "ten" in tokens) or "name" in tokens:
        return "name"
    return ""


@dataclass
class InputTarget(_JsonModel):
    selector: str = ""
    xpath: str = ""
    url_pattern: str = ""
    input_type: str = "auto"

    def __post_init__(self) -> None:
        self.input_type = self.input_type.strip().lower()
        if self.input_type not in {"auto", "text", "checkbox", "radio", "select", "file"}:
            self.input_type = "auto"

    def is_configured(self) -> bool:
        return bool(self.selector.strip() or self.xpath.strip())


@dataclass
class SubmitTarget(_JsonModel):
    selector: str = ""
    xpath: str = ""

    def is_configured(self) -> bool:
        return bool(self.selector.strip() or self.xpath.strip())


@dataclass
class ParseRule(_JsonModel):
    match_strategy: str = "contains"
    value_position: str = "right_or_below"
    postprocess: list[str] = field(default_factory=lambda: ["trim", "normalize_spaces"])
    value_type: str = ""
    handwriting_mode: str = "auto"
    roi: list[float] = field(default_factory=list)
    options: list[str] = field(default_factory=list)
    value_aliases: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.handwriting_mode = self.handwriting_mode.strip().lower()
        if self.handwriting_mode not in {"auto", "always", "never"}:
            self.handwriting_mode = "auto"
        if not self.postprocess:
            self.postprocess = ["trim", "normalize_spaces"]


@dataclass
class KeyConfig(_JsonModel):
    key: str = ""
    label: str = ""
    image_label: str = ""
    enabled: bool = True
    required: bool = True
    input: InputTarget = field(default_factory=InputTarget)
    parse: ParseRule = field(default_factory=ParseRule)

    def __post_init__(self) -> None:
        if not self.parse.value_type.strip():
            self.parse.value_type = _infer_value_type(self.key, self.image_label, self.label)
        if self.parse.value_type.strip().lower() == "phone":
            migrated: list[str] = []
            for step in self.parse.postprocess:
                target = "normalize_phone" if step == "digits_only" else step
                if target not in migrated:
                    migrated.append(target)
            self.parse.postprocess = migrated


@dataclass
class SourceConfig(_JsonModel):
    image_folder: str = ""
    recursive: bool = False


@dataclass
class TargetConfig(_JsonModel):
    url: str = ""
    url_pattern: str = ""
    submit: SubmitTarget = field(default_factory=SubmitTarget)


@dataclass
class RuntimeConfig(_JsonModel):
    auto_submit: bool = False
    headless: bool = False
    ocr_engine: str = "rapidocr"
    language: list[str] = field(default_factory=lambda: ["vi", "en"])
    max_image_side_px: int = DEFAULT_MAX_IMAGE_SIDE_PX
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD
    browser_profile_dir: str = DEFAULT_BROWSER_PROFILE_DIR
    output_dir: str = DEFAULT_OUTPUT_DIR

    def __post_init__(self) -> None:
        if not self.language:
            self.language = ["vi", "en"]


@dataclass
class GeminiConfig(_JsonModel):
    enabled: bool = False
    api_key: str = ""
    model: str = "gemini-3.5-flash-lite"
    image_scope: str = "name_crop"
    batch_size: int = 10
    max_requests_per_day: int = 100
    max_requests_per_minute: int = 10
    timeout_seconds: int = 60
    min_confidence: float = 0.85
    prompt_file: str = ""

    def __post_init__(self) -> None:
        self.batch_size = max(1, self.batch_size)
        self.max_requests_per_day = max(0, self.max_requests_per_day)
        self.max_requests_per_minute = max(1, self.max_requests_per_minute)
        self.timeout_seconds = max(5, self.timeout_seconds)

    def resolved_api_key(self) -> str:
        return self.api_key.strip() or os.environ.get("GEMINI_API_KEY", "").strip()


@dataclass
class HandwritingConfig(_JsonModel):
    provider_order: list[str] = field(default_factory=lambda: ["gemini"])
    min_confidence: float = 0.85
    min_similarity: float = 0.45
    cache_enabled: bool = True
    gemini: GeminiConfig = field(default_factory=GeminiConfig)

    def __post_init__(self) -> None:
        cleaned = [x.strip().lower() for x in self.provider_order if x.strip() and x.strip().lower() != "ollama"]
        self.provider_order = cleaned or ["gemini"]

    def enabled_providers(self) -> list[str]:
        return ["gemini"] if (self.gemini.enabled and "gemini" in self.provider_order) else []


@dataclass
class AppConfig(_JsonModel):
    version: int = 1
    profile_name: str = "default"
    source: SourceConfig = field(default_factory=SourceConfig)
    target: TargetConfig = field(default_factory=TargetConfig)
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
    handwriting: HandwritingConfig = field(default_factory=HandwritingConfig)
    keys: list[KeyConfig] = field(default_factory=list)

    @classmethod
    def load(cls, path: str | Path) -> "AppConfig":
        return cls.from_dict(json.loads(Path(path).read_text(encoding="utf-8")))

    def save(self, path: str | Path) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    def enabled_keys(self) -> list[KeyConfig]:
        return [item for item in self.keys if item.enabled]

    def required_keys(self) -> list[KeyConfig]:
        return [item for item in self.enabled_keys() if item.required]

    def key_map(self) -> dict[str, KeyConfig]:
        return {item.key: item for item in self.keys}


def validate_config(config: AppConfig) -> list[str]:
    """Return human-readable validation errors for a config."""
    errors: list[str] = []
    if not config.version:
        errors.append("Thiếu 'version' trong config.")
    if not config.profile_name.strip():
        errors.append("Thiếu 'profile_name' trong config.")

    seen: set[str] = set()
    for index, key in enumerate(config.keys, start=1):
        if not key.key.strip():
            errors.append(f"Key #{index}: 'key' không được rỗng.")
        elif key.key in seen:
            errors.append(f"Key #{index}: 'key' bị trùng '{key.key}'.")
        seen.add(key.key)
        if key.enabled and not key.image_label.strip():
            errors.append(f"Key '{key.key or index}': 'image_label' không được rỗng.")
        if key.parse.roi and len(key.parse.roi) != 4:
            errors.append(f"Key '{key.key or index}': 'parse.roi' phải có đúng 4 số (x0, y0, x1, y1).")
        if key.enabled and config.target.url.strip() and not key.input.is_configured():
            errors.append(f"Key '{key.key or index}': cần 'input.selector' hoặc 'input.xpath'.")

    if not config.enabled_keys():
        errors.append("Cần ít nhất một key đang bật.")
    if config.target.url.strip() and not config.target.submit.is_configured():
        errors.append("Cần cấu hình 'target.submit.selector' hoặc 'target.submit.xpath'.")
    elif not config.target.url.strip() and config.runtime.auto_submit:
        errors.append("Auto Submit cần 'target.url' của trang đích.")

    hw = config.handwriting
    for name in hw.provider_order:
        if name != "gemini":
            errors.append(f"Handwriting: provider '{name}' chưa hỗ trợ (hợp lệ: gemini).")
    if hw.gemini.enabled:
        if not hw.gemini.resolved_api_key():
            errors.append("Handwriting/Gemini đang bật nhưng chưa có API key.")
        if hw.gemini.image_scope != "name_crop":
            errors.append("Handwriting/Gemini: chỉ cho phép image_scope='name_crop' để bảo vệ dữ liệu.")
        if not (0.0 <= hw.gemini.min_confidence <= 1.0):
            errors.append("Handwriting/Gemini: min_confidence phải trong khoảng 0..1.")
    if not (0.0 <= hw.min_confidence <= 1.0):
        errors.append("Handwriting: min_confidence phải trong khoảng 0..1.")
    if not (0.0 <= hw.min_similarity <= 1.0):
        errors.append("Handwriting: min_similarity phải trong khoảng 0..1.")
    return errors


@dataclass
class FieldMeta(_JsonModel):
    confidence: float = 0.0
    source_label: str = ""
    raw_text: str = ""
    needs_review: bool = False
    error: str | None = None
    source: str = "local"
    provider: str = ""
    similarity: float = 0.0
    notes: str = ""


@dataclass
class ItemResult(_JsonModel):
    id: str = ""
    file_name: str = ""
    file_path: str = ""
    status: str = "pending"
    confidence: float = 0.0
    fields: dict[str, str | None] = field(default_factory=dict)
    field_meta: dict[str, FieldMeta] = field(default_factory=dict)
    error: str | None = None

    def needs_review(self, threshold: float, required_keys: list[KeyConfig]) -> bool:
        for key in required_keys:
            meta = self.field_meta.get(key.key)
            if not self.fields.get(key.key) or meta is None or meta.needs_review or meta.confidence < threshold:
                return True
        return False


@dataclass
class ParseResult(_JsonModel):
    job_id: str = ""
    created_at: str = ""
    source_dir: str = ""
    config_version: int = 1
    summary: dict[str, int] = field(default_factory=dict)
    items: list[ItemResult] = field(default_factory=list)

    def recompute_summary(self) -> None:
        counts: dict[str, int] = {"total": len(self.items)}
        for item in self.items:
            counts[item.status] = counts.get(item.status, 0) + 1
        self.summary = counts


@dataclass
class JobStatus(_JsonModel):
    job_id: str = ""
    state: str = "pending"
    total: int = 0
    processed: int = 0
    current_index: int = 0
    current_file: str = ""
    current_image_path: str = ""
    current_item_status: str = ""
    message: str = ""
    updated_at: str = ""
