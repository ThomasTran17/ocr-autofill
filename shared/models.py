"""Data models shared by the parser, autofill and GUI layers.

The models are intentionally plain dataclasses (no heavy dependencies) so that
they can be imported by every layer and serialized to/from JSON easily.
"""

from __future__ import annotations

import json
import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from shared.constants import (
    DEFAULT_BROWSER_PROFILE_DIR,
    DEFAULT_CONFIDENCE_THRESHOLD,
    DEFAULT_MAX_IMAGE_SIDE_PX,
    DEFAULT_OUTPUT_DIR,
)


def _str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    return str(value)


def _bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _float(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _list_str(value: Any) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return [str(item).strip() for item in value if str(item).strip()]


def _dict_str(value: Any) -> dict[str, str]:
    if not value:
        return {}
    if isinstance(value, dict):
        return {
            str(k).strip(): str(v).strip()
            for k, v in value.items()
            if str(k).strip() and str(v).strip()
        }
    if isinstance(value, str):
        result: dict[str, str] = {}
        for part in re.split(r"[,;\n]+", value):
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            k, v = k.strip(), v.strip()
            if k and v:
                result[k] = v
        return result
    return {}


def _list_float(value: Any) -> list[float]:
    if not value:
        return []
    if isinstance(value, str):
        parts = [part.strip() for part in value.split(",")]
    else:
        parts = list(value)
    result: list[float] = []
    for item in parts:
        try:
            result.append(float(item))
        except (TypeError, ValueError):
            continue
    return result


# Bundled prompt files.  When a config still points at one of these, treat it
# as "auto" so the prompt is chosen from the provider's image scope instead.
_BUNDLED_PROMPT_FILES = {
    "parser/handwriting/prompts/full_form_vi.txt",
    "parser/handwriting/prompts/name_crop_vi.txt",
}


def _prompt_override(value: Any) -> str:
    text = _str(value).strip()
    if text in _BUNDLED_PROMPT_FILES:
        return ""
    return text


# ---------------------------------------------------------------------------
# Config models
# ---------------------------------------------------------------------------


@dataclass
class InputTarget:
    selector: str = ""
    xpath: str = ""
    url_pattern: str = ""
    input_type: str = "auto"

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "InputTarget":
        data = data or {}
        input_type = _str(data.get("input_type"), "auto").strip().lower()
        if input_type not in {"auto", "text", "checkbox", "radio", "select", "file"}:
            input_type = "auto"
        return cls(
            selector=_str(data.get("selector")),
            xpath=_str(data.get("xpath")),
            url_pattern=_str(data.get("url_pattern")),
            input_type=input_type,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "selector": self.selector,
            "xpath": self.xpath,
            "url_pattern": self.url_pattern,
            "input_type": self.input_type,
        }

    def is_configured(self) -> bool:
        return bool(self.selector.strip() or self.xpath.strip())


@dataclass
class SubmitTarget:
    selector: str = ""
    xpath: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "SubmitTarget":
        data = data or {}
        return cls(selector=_str(data.get("selector")), xpath=_str(data.get("xpath")))

    def to_dict(self) -> dict[str, Any]:
        return {"selector": self.selector, "xpath": self.xpath}

    def is_configured(self) -> bool:
        return bool(self.selector.strip() or self.xpath.strip())


@dataclass
class ParseRule:
    match_strategy: str = "contains"
    value_position: str = "right_or_below"
    postprocess: list[str] = field(default_factory=lambda: ["trim", "normalize_spaces"])
    value_type: str = ""
    handwriting_mode: str = "auto"
    # Optional relative ROI (x0, y0, x1, y1) in 0..1 coordinates. Used for the
    # cloud name crop when the printed/handwritten label is unreadable.
    roi: list[float] = field(default_factory=list)
    options: list[str] = field(default_factory=list)
    value_aliases: dict[str, str] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "ParseRule":
        data = data or {}
        mode = _str(data.get("handwriting_mode"), "auto").strip().lower()
        if mode not in {"auto", "always", "never"}:
            mode = "auto"
        return cls(
            match_strategy=_str(data.get("match_strategy"), "contains"),
            value_position=_str(data.get("value_position"), "right_or_below"),
            postprocess=_list_str(data.get("postprocess")) or ["trim", "normalize_spaces"],
            value_type=_str(data.get("value_type")),
            handwriting_mode=mode,
            roi=_list_float(data.get("roi")),
            options=_list_str(data.get("options")),
            value_aliases=_dict_str(data.get("value_aliases")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "match_strategy": self.match_strategy,
            "value_position": self.value_position,
            "postprocess": list(self.postprocess),
            "value_type": self.value_type,
            "handwriting_mode": self.handwriting_mode,
            "roi": list(self.roi),
            "options": list(self.options),
            "value_aliases": dict(self.value_aliases),
        }


def _normalize_hint(text: str) -> str:
    text = text.replace("đ", "d").replace("Đ", "D")
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_text = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", " ", ascii_text.lower()).strip()


def apply_value_aliases(
    value: Any,
    aliases: dict[str, str] | None,
    *,
    multi: bool = False,
) -> str:
    """Map raw or handwritten values to canonical form values using aliases."""
    text = str(value or "").strip()
    if not text or not aliases:
        return text
    norm_map = {
        _normalize_hint(k): str(v).strip()
        for k, v in aliases.items()
        if _normalize_hint(k) and str(v).strip()
    }
    if not norm_map:
        return text
    if not multi:
        return norm_map.get(_normalize_hint(text), text)
    parts = [p.strip() for p in re.split(r"[,;\n|]+", text) if p.strip()]
    out: list[str] = []
    seen: set[str] = set()
    for part in parts:
        resolved = norm_map.get(_normalize_hint(part), part)
        dedupe_key = _normalize_hint(resolved) or resolved
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        out.append(resolved)
    return ", ".join(out)


def _infer_value_type(key: str, image_label: str, label: str = "") -> str:
    key_norm = key.strip().lower()
    combined = " ".join(_normalize_hint(part) for part in (key, image_label, label) if part)
    tokens = set(combined.split())
    if (
        key_norm in {"so_dien_thoai", "sdt", "phone"}
        or "sdt" in tokens
        or "dien thoai" in combined
        or "phone" in tokens
    ):
        return "phone"
    if (
        key_norm in {"ho_ten", "ho_va_ten", "name", "full_name"}
        or ("ho" in tokens and "ten" in tokens)
        or "name" in tokens
    ):
        return "name"
    return ""


@dataclass
class KeyConfig:
    key: str = ""
    label: str = ""
    image_label: str = ""
    enabled: bool = True
    required: bool = True
    input: InputTarget = field(default_factory=InputTarget)
    parse: ParseRule = field(default_factory=ParseRule)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "KeyConfig":
        data = data or {}
        key = _str(data.get("key"))
        label = _str(data.get("label"))
        image_label = _str(data.get("image_label"))
        parse = ParseRule.from_dict(data.get("parse"))
        if not parse.value_type.strip():
            inferred = _infer_value_type(key, image_label, label)
            if inferred:
                parse.value_type = inferred
        if parse.value_type.strip().lower() == "phone":
            migrated_postprocess: list[str] = []
            for step in parse.postprocess:
                target = "normalize_phone" if step == "digits_only" else step
                if target not in migrated_postprocess:
                    migrated_postprocess.append(target)
            parse.postprocess = migrated_postprocess
        return cls(
            key=key,
            label=label,
            image_label=image_label,
            enabled=_bool(data.get("enabled"), True),
            required=_bool(data.get("required"), True),
            input=InputTarget.from_dict(data.get("input")),
            parse=parse,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "label": self.label,
            "image_label": self.image_label,
            "enabled": self.enabled,
            "required": self.required,
            "input": self.input.to_dict(),
            "parse": self.parse.to_dict(),
        }


@dataclass
class SourceConfig:
    image_folder: str = ""
    recursive: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "SourceConfig":
        data = data or {}
        return cls(
            image_folder=_str(data.get("image_folder")),
            recursive=_bool(data.get("recursive")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {"image_folder": self.image_folder, "recursive": self.recursive}


@dataclass
class TargetConfig:
    url: str = ""
    url_pattern: str = ""
    submit: SubmitTarget = field(default_factory=SubmitTarget)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "TargetConfig":
        data = data or {}
        return cls(
            url=_str(data.get("url")),
            url_pattern=_str(data.get("url_pattern")),
            submit=SubmitTarget.from_dict(data.get("submit")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "url_pattern": self.url_pattern,
            "submit": self.submit.to_dict(),
        }


@dataclass
class RuntimeConfig:
    auto_submit: bool = False
    headless: bool = False
    ocr_engine: str = "rapidocr"
    language: list[str] = field(default_factory=lambda: ["vi", "en"])
    max_image_side_px: int = DEFAULT_MAX_IMAGE_SIDE_PX
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD
    browser_profile_dir: str = DEFAULT_BROWSER_PROFILE_DIR
    output_dir: str = DEFAULT_OUTPUT_DIR
    picker_timeout_seconds: int = 180

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "RuntimeConfig":
        data = data or {}
        return cls(
            auto_submit=_bool(data.get("auto_submit"), False),
            headless=_bool(data.get("headless"), False),
            ocr_engine=_str(data.get("ocr_engine"), "rapidocr"),
            language=_list_str(data.get("language")) or ["vi", "en"],
            max_image_side_px=_int(data.get("max_image_side_px"), DEFAULT_MAX_IMAGE_SIDE_PX),
            confidence_threshold=_float(
                data.get("confidence_threshold"), DEFAULT_CONFIDENCE_THRESHOLD
            ),
            browser_profile_dir=_str(
                data.get("browser_profile_dir"), DEFAULT_BROWSER_PROFILE_DIR
            ),
            output_dir=_str(data.get("output_dir"), DEFAULT_OUTPUT_DIR),
            picker_timeout_seconds=_int(data.get("picker_timeout_seconds"), 180),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "auto_submit": self.auto_submit,
            "headless": self.headless,
            "ocr_engine": self.ocr_engine,
            "language": list(self.language),
            "max_image_side_px": self.max_image_side_px,
            "confidence_threshold": self.confidence_threshold,
            "browser_profile_dir": self.browser_profile_dir,
            "output_dir": self.output_dir,
            "picker_timeout_seconds": self.picker_timeout_seconds,
        }


@dataclass
class OllamaConfig:
    """Local handwriting OCR through an Ollama server/package."""

    enabled: bool = True
    base_url: str = "http://127.0.0.1:11434"
    model: str = "glm-ocr:q8_0"
    # A name-only crop is far faster than a full form on CPU, so it is the
    # sensible local default.  `full_form` stays available as an override.
    image_scope: str = "name_crop"
    batch_size: int = 1
    keep_alive: str = "5m"
    timeout_seconds: int = 120
    num_ctx: int = 4096
    # The installer can ship a bundled Ollama runtime + model blobs.  When that
    # binary exists the app starts/stops it automatically; an external server
    # already listening on base_url is never touched.
    manage_sidecar: bool = True
    startup_timeout_seconds: int = 60
    prompt_file: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "OllamaConfig":
        data = data or {}
        return cls(
            enabled=_bool(data.get("enabled"), True),
            base_url=_str(data.get("base_url"), "http://127.0.0.1:11434").rstrip("/"),
            model=_str(data.get("model"), "glm-ocr:q8_0"),
            image_scope=_str(data.get("image_scope"), "name_crop"),
            batch_size=max(1, _int(data.get("batch_size"), 1)),
            keep_alive=str(data.get("keep_alive", "5m")),
            timeout_seconds=max(5, _int(data.get("timeout_seconds"), 120)),
            num_ctx=max(512, _int(data.get("num_ctx"), 4096)),
            manage_sidecar=_bool(data.get("manage_sidecar"), True),
            startup_timeout_seconds=max(
                5, _int(data.get("startup_timeout_seconds"), 60)
            ),
            prompt_file=_prompt_override(data.get("prompt_file")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "base_url": self.base_url,
            "model": self.model,
            "image_scope": self.image_scope,
            "batch_size": self.batch_size,
            "keep_alive": self.keep_alive,
            "timeout_seconds": self.timeout_seconds,
            "num_ctx": self.num_ctx,
            "manage_sidecar": self.manage_sidecar,
            "startup_timeout_seconds": self.startup_timeout_seconds,
            "prompt_file": self.prompt_file,
        }


@dataclass
class GeminiConfig:
    """Free cloud fallback. Only the name crop is ever sent."""

    enabled: bool = False
    api_key: str = ""
    model: str = "gemini-3.5-flash-lite"
    fallback_model: str = ""
    image_scope: str = "name_crop"
    batch_size: int = 10
    max_requests_per_day: int = 100
    max_requests_per_minute: int = 10
    timeout_seconds: int = 60
    min_confidence: float = 0.85
    prompt_file: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "GeminiConfig":
        data = data or {}
        return cls(
            enabled=_bool(data.get("enabled"), False),
            api_key=_str(data.get("api_key")),
            model=_str(data.get("model"), "gemini-3.5-flash-lite"),
            fallback_model=_str(data.get("fallback_model")),
            image_scope=_str(data.get("image_scope"), "name_crop"),
            batch_size=max(1, _int(data.get("batch_size"), 10)),
            max_requests_per_day=max(0, _int(data.get("max_requests_per_day"), 100)),
            max_requests_per_minute=max(1, _int(data.get("max_requests_per_minute"), 10)),
            timeout_seconds=max(5, _int(data.get("timeout_seconds"), 60)),
            min_confidence=_float(data.get("min_confidence"), 0.85),
            prompt_file=_prompt_override(data.get("prompt_file")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "api_key": self.api_key,
            "model": self.model,
            "fallback_model": self.fallback_model,
            "image_scope": self.image_scope,
            "batch_size": self.batch_size,
            "max_requests_per_day": self.max_requests_per_day,
            "max_requests_per_minute": self.max_requests_per_minute,
            "timeout_seconds": self.timeout_seconds,
            "min_confidence": self.min_confidence,
            "prompt_file": self.prompt_file,
        }

    def resolved_api_key(self) -> str:
        return self.api_key.strip() or os.environ.get("GEMINI_API_KEY", "").strip()


@dataclass
class HandwritingConfig:
    """Provider-agnostic handwriting extraction (cloud primary, local fallback).

    Gemini only ever receives a cropped name region and is the only source that
    may auto-submit a handwritten name.  The local Ollama model is kept as an
    offline fallback but its names always require human review.
    """

    provider_order: list[str] = field(
        default_factory=lambda: ["gemini", "ollama"]
    )
    min_confidence: float = 0.85
    min_similarity: float = 0.45
    cache_enabled: bool = True
    ollama: OllamaConfig = field(default_factory=OllamaConfig)
    gemini: GeminiConfig = field(default_factory=GeminiConfig)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "HandwritingConfig":
        data = data or {}
        # Backward compatibility with the old flat "cloud" block.
        legacy = data.get("cloud") if isinstance(data.get("cloud"), dict) else None
        if legacy and "gemini" not in data:
            data = {
                **data,
                "gemini": {
                    "enabled": legacy.get("enabled", False),
                    "api_key": legacy.get("api_key", ""),
                    "model": legacy.get("model", "gemini-3.5-flash-lite"),
                    "fallback_model": legacy.get("fallback_model", ""),
                    "batch_size": legacy.get("batch_size", 10),
                    "max_requests_per_day": legacy.get("max_requests_per_day", 100),
                    "max_requests_per_minute": legacy.get(
                        "max_requests_per_minute", 10
                    ),
                    "timeout_seconds": legacy.get("timeout_seconds", 60),
                    "min_confidence": legacy.get("min_confidence", 0.85),
                },
            }
        order = _list_str(data.get("provider_order")) or ["gemini", "ollama"]
        return cls(
            provider_order=[item.strip().lower() for item in order if item.strip()],
            min_confidence=_float(data.get("min_confidence"), 0.85),
            min_similarity=_float(data.get("min_similarity"), 0.45),
            cache_enabled=_bool(data.get("cache_enabled"), True),
            ollama=OllamaConfig.from_dict(data.get("ollama")),
            gemini=GeminiConfig.from_dict(data.get("gemini")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider_order": list(self.provider_order),
            "min_confidence": self.min_confidence,
            "min_similarity": self.min_similarity,
            "cache_enabled": self.cache_enabled,
            "ollama": self.ollama.to_dict(),
            "gemini": self.gemini.to_dict(),
        }

    def enabled_providers(self) -> list[str]:
        known = {"ollama", "gemini"}
        return [
            name
            for name in self.provider_order
            if name in known and getattr(self, name).enabled
        ]


@dataclass
class AppConfig:
    version: int = 1
    profile_name: str = "default"
    source: SourceConfig = field(default_factory=SourceConfig)
    target: TargetConfig = field(default_factory=TargetConfig)
    runtime: RuntimeConfig = field(default_factory=RuntimeConfig)
    handwriting: HandwritingConfig = field(default_factory=HandwritingConfig)
    keys: list[KeyConfig] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "AppConfig":
        data = data or {}
        handwriting_data = data.get("handwriting")
        if handwriting_data is None:
            handwriting_data = (
                {"cloud": data["cloud"]} if isinstance(data.get("cloud"), dict) else {}
            )
        return cls(
            version=_int(data.get("version"), 1),
            profile_name=_str(data.get("profile_name"), "default"),
            source=SourceConfig.from_dict(data.get("source")),
            target=TargetConfig.from_dict(data.get("target")),
            runtime=RuntimeConfig.from_dict(data.get("runtime")),
            handwriting=HandwritingConfig.from_dict(handwriting_data),
            keys=[KeyConfig.from_dict(item) for item in data.get("keys") or []],
        )

    @classmethod
    def load(cls, path: str | Path) -> "AppConfig":
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(payload)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "profile_name": self.profile_name,
            "source": self.source.to_dict(),
            "target": self.target.to_dict(),
            "runtime": self.runtime.to_dict(),
            "handwriting": self.handwriting.to_dict(),
            "keys": [item.to_dict() for item in self.keys],
        }

    def save(self, path: str | Path) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(self.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    def enabled_keys(self) -> list[KeyConfig]:
        return [item for item in self.keys if item.enabled]

    def required_keys(self) -> list[KeyConfig]:
        return [item for item in self.enabled_keys() if item.required]

    def key_map(self) -> dict[str, KeyConfig]:
        return {item.key: item for item in self.keys}


def validate_config(config: AppConfig) -> list[str]:
    """Return human readable validation errors for a config."""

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
            errors.append(
                f"Key '{key.key or index}': 'parse.roi' phải có đúng 4 số (x0, y0, x1, y1)."
            )
        if (
            key.enabled
            and config.target.url.strip()
            and not key.input.is_configured()
        ):
            errors.append(
                f"Key '{key.key or index}': cần 'input.selector' hoặc 'input.xpath'."
            )

    if not config.enabled_keys():
        errors.append("Cần ít nhất một key đang bật.")

    if config.target.url.strip():
        if not config.target.submit.is_configured():
            errors.append(
                "Cần cấu hình 'target.submit.selector' hoặc 'target.submit.xpath'."
            )
    elif config.runtime.auto_submit:
        errors.append("Auto Submit cần 'target.url' của trang đích.")

    handwriting = config.handwriting
    valid_providers = {"ollama", "gemini"}
    for name in handwriting.provider_order:
        if name not in valid_providers:
            errors.append(
                f"Handwriting: provider '{name}' chưa hỗ trợ "
                f"(hợp lệ: {', '.join(sorted(valid_providers))})."
            )

    if handwriting.ollama.enabled:
        if not handwriting.ollama.base_url.strip():
            errors.append("Handwriting/Ollama: thiếu 'base_url'.")
        if not handwriting.ollama.model.strip():
            errors.append("Handwriting/Ollama: thiếu 'model'.")
        if handwriting.ollama.image_scope not in {"full_form", "name_crop"}:
            errors.append("Handwriting/Ollama: image_scope phải là full_form hoặc name_crop.")
        if handwriting.ollama.batch_size < 1:
            errors.append("Handwriting/Ollama: batch_size phải >= 1.")

    if handwriting.gemini.enabled:
        if not handwriting.gemini.resolved_api_key():
            errors.append(
                "Handwriting/Gemini đang bật nhưng chưa có API key (nhập trong tab "
                "Cấu hình hoặc đặt biến môi trường GEMINI_API_KEY)."
            )
        if handwriting.gemini.image_scope != "name_crop":
            errors.append(
                "Handwriting/Gemini: chỉ cho phép image_scope='name_crop' để bảo vệ dữ liệu."
            )
        if handwriting.gemini.batch_size < 1:
            errors.append("Handwriting/Gemini: batch_size phải >= 1.")
        if not (0.0 <= handwriting.gemini.min_confidence <= 1.0):
            errors.append("Handwriting/Gemini: min_confidence phải trong khoảng 0..1.")

    if not (0.0 <= handwriting.min_confidence <= 1.0):
        errors.append("Handwriting: min_confidence phải trong khoảng 0..1.")
    if not (0.0 <= handwriting.min_similarity <= 1.0):
        errors.append("Handwriting: min_similarity phải trong khoảng 0..1.")

    return errors


# ---------------------------------------------------------------------------
# Result models
# ---------------------------------------------------------------------------


@dataclass
class FieldMeta:
    confidence: float = 0.0
    source_label: str = ""
    raw_text: str = ""
    needs_review: bool = False
    error: str | None = None
    source: str = "local"
    provider: str = ""
    similarity: float = 0.0
    notes: str = ""

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "FieldMeta":
        data = data or {}
        return cls(
            confidence=_float(data.get("confidence"), 0.0),
            source_label=_str(data.get("source_label")),
            raw_text=_str(data.get("raw_text")),
            needs_review=_bool(data.get("needs_review"), False),
            error=data.get("error"),
            source=_str(data.get("source"), "local"),
            provider=_str(data.get("provider")),
            similarity=_float(data.get("similarity"), 0.0),
            notes=_str(data.get("notes")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "confidence": round(self.confidence, 4),
            "source_label": self.source_label,
            "raw_text": self.raw_text,
            "needs_review": self.needs_review,
            "error": self.error,
            "source": self.source,
            "provider": self.provider,
            "similarity": round(self.similarity, 4),
            "notes": self.notes,
        }


@dataclass
class ItemResult:
    id: str = ""
    file_name: str = ""
    file_path: str = ""
    status: str = "pending"
    confidence: float = 0.0
    fields: dict[str, str | None] = field(default_factory=dict)
    field_meta: dict[str, FieldMeta] = field(default_factory=dict)
    error: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "ItemResult":
        data = data or {}
        return cls(
            id=_str(data.get("id")),
            file_name=_str(data.get("file_name")),
            file_path=_str(data.get("file_path")),
            status=_str(data.get("status"), "pending"),
            confidence=_float(data.get("confidence"), 0.0),
            fields=dict(data.get("fields") or {}),
            field_meta={
                key: FieldMeta.from_dict(value)
                for key, value in (data.get("field_meta") or {}).items()
            },
            error=data.get("error"),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "file_name": self.file_name,
            "file_path": self.file_path,
            "status": self.status,
            "confidence": round(self.confidence, 4),
            "fields": dict(self.fields),
            "field_meta": {key: value.to_dict() for key, value in self.field_meta.items()},
            "error": self.error,
        }

    def needs_review(self, threshold: float, required_keys: list[KeyConfig]) -> bool:
        if not required_keys:
            return False
        for key in required_keys:
            value = self.fields.get(key.key)
            meta = self.field_meta.get(key.key)
            if not value:
                return True
            if meta is None or meta.needs_review:
                return True
            if meta.confidence < threshold:
                return True
        return False


@dataclass
class ParseResult:
    job_id: str = ""
    created_at: str = ""
    source_dir: str = ""
    config_version: int = 1
    summary: dict[str, int] = field(default_factory=dict)
    items: list[ItemResult] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "ParseResult":
        data = data or {}
        return cls(
            job_id=_str(data.get("job_id")),
            created_at=_str(data.get("created_at")),
            source_dir=_str(data.get("source_dir")),
            config_version=_int(data.get("config_version"), 1),
            summary=dict(data.get("summary") or {}),
            items=[ItemResult.from_dict(item) for item in data.get("items") or []],
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "created_at": self.created_at,
            "source_dir": self.source_dir,
            "config_version": self.config_version,
            "summary": dict(self.summary),
            "items": [item.to_dict() for item in self.items],
        }

    def recompute_summary(self) -> None:
        counts: dict[str, int] = {"total": len(self.items)}
        for item in self.items:
            counts[item.status] = counts.get(item.status, 0) + 1
        self.summary = counts


@dataclass
class JobStatus:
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

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> "JobStatus":
        data = data or {}
        return cls(
            job_id=_str(data.get("job_id")),
            state=_str(data.get("state"), "pending"),
            total=_int(data.get("total"), 0),
            processed=_int(data.get("processed"), 0),
            current_index=_int(data.get("current_index"), 0),
            current_file=_str(data.get("current_file")),
            current_image_path=_str(data.get("current_image_path")),
            current_item_status=_str(data.get("current_item_status")),
            message=_str(data.get("message")),
            updated_at=_str(data.get("updated_at")),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "state": self.state,
            "total": self.total,
            "processed": self.processed,
            "current_index": self.current_index,
            "current_file": self.current_file,
            "current_image_path": self.current_image_path,
            "current_item_status": self.current_item_status,
            "message": self.message,
            "updated_at": self.updated_at,
        }
