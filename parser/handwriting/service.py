"""Orchestrates Gemini crop-only handwriting extraction, cache, and quota."""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from parser.handwriting.base import FormExtraction, HandwritingError, QuotaExceeded, build_field_prompt
from parser.handwriting.gemini import GeminiProvider
from shared.models import HandwritingConfig
from shared.paths import atomic_write_json, resolve_data_path

PACIFIC_TZ = "America/Los_Angeles"
PROMPT_VERSION = "v1"
_DEFAULT_NAME_PROMPT = (
    'Đọc họ tên viết tay trong ảnh crop.\n'
    'Chỉ trả về JSON: {"results":[{"index":0,"ho_va_ten":"","confidence":0.0,"raw_text":""}]}'
)


def _pacific_date(now: datetime | None = None) -> str:
    now = now or datetime.now()
    try:
        from zoneinfo import ZoneInfo

        return now.astimezone(ZoneInfo(PACIFIC_TZ)).date().isoformat()
    except Exception:  # noqa: BLE001
        return now.date().isoformat()


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _safe_write_json(path: Path, payload: dict) -> None:
    try:
        atomic_write_json(path, payload)
    except OSError:
        pass


def _hydrate_extraction(raw: dict) -> FormExtraction:
    raw_fields = raw.get("fields")
    raw_confs = raw.get("field_confidences")
    return FormExtraction(
        name=str(raw.get("name") or ""),
        student_phone=str(raw.get("student_phone") or ""),
        parent_phone=str(raw.get("parent_phone") or ""),
        confidence=float(raw.get("confidence") or 0.0),
        raw_text=str(raw.get("raw_text") or ""),
        notes=str(raw.get("notes") or ""),
        provider=str(raw.get("provider") or ""),
        model=str(raw.get("model") or ""),
        fields={str(k): str(v) for k, v in raw_fields.items()} if isinstance(raw_fields, dict) else {},
        field_confidences={str(k): float(v) for k, v in raw_confs.items()} if isinstance(raw_confs, dict) else {},
    )


def quota_snapshot(output_dir: str | Path = "output", provider: str = "gemini") -> dict:
    """Read today's quota without constructing providers."""
    entry = _read_json(resolve_data_path(output_dir) / ".handwriting_quota.json").get(provider)
    today = _pacific_date()
    if not isinstance(entry, dict) or entry.get("date") != today:
        return {"date": today, "requests": 0, "images": 0, "limit": 0}
    return {
        "date": today,
        "requests": int(entry.get("requests") or 0),
        "images": int(entry.get("images") or 0),
        "limit": 0,
    }


class HandwritingService:
    def __init__(self, config: HandwritingConfig, output_dir: str | Path = "output", transports: dict | None = None) -> None:
        self.config = config
        self.output_dir = resolve_data_path(output_dir)
        self.cache_path = self.output_dir / ".handwriting_cache.json"
        self.quota_path = self.output_dir / ".handwriting_quota.json"
        self._cache = _read_json(self.cache_path) if config.cache_enabled else {}
        self._quota = _read_json(self.quota_path)
        self._rate_times: list[float] = []
        self._transports = transports or {}
        self.providers: dict[str, GeminiProvider] = {}
        self.errors: list[str] = []
        if "gemini" in config.enabled_providers():
            cfg = config.gemini
            try:
                self.providers["gemini"] = GeminiProvider(
                    api_key=cfg.resolved_api_key(),
                    model=cfg.model,
                    image_scope=cfg.image_scope,
                    batch_size=cfg.batch_size,
                    timeout=cfg.timeout_seconds,
                    transport=self._transports.get("gemini"),
                )
            except Exception as exc:  # noqa: BLE001
                self.errors.append(f"gemini: {exc}")

    def enabled(self) -> bool:
        return bool(self.providers)

    def provider_order(self) -> list[str]:
        return list(self.providers)

    def _name_prompt(self) -> str:
        path_str = self.config.gemini.prompt_file.strip() or "parser/handwriting/prompts/name_crop_gemini_vi.txt"
        path = Path(path_str).expanduser()
        if not path.is_absolute():
            path = resolve_data_path(path)
        try:
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return text
        except OSError:
            pass
        return _DEFAULT_NAME_PROMPT

    def _quota_entry(self) -> dict:
        today = _pacific_date()
        entry = self._quota.get("gemini")
        if not isinstance(entry, dict) or entry.get("date") != today:
            entry = {"date": today, "requests": 0, "images": 0}
            self._quota["gemini"] = entry
        return entry

    def quota_snapshot(self, provider: str = "gemini") -> dict:
        entry = self._quota_entry()
        limit = self.config.gemini.max_requests_per_day if provider == "gemini" else 0
        return {"date": entry["date"], "requests": int(entry["requests"]), "images": int(entry["images"]), "limit": limit}

    def _consume_quota(self, images: int) -> None:
        limit = self.config.gemini.max_requests_per_day
        entry = self._quota_entry()
        if limit > 0 and int(entry["requests"]) >= limit:
            raise QuotaExceeded(f"Đã dùng {entry['requests']}/{limit} request Gemini hôm nay.")
        now = time.monotonic()
        rpm = max(1, self.config.gemini.max_requests_per_minute)
        times = [t for t in self._rate_times if now - t < 60]
        if len(times) >= rpm:
            sleep_for = 60 - (now - times[0]) + 0.05
            if sleep_for > 0:
                time.sleep(min(sleep_for, 60))
            now = time.monotonic()
            times = [t for t in times if now - t < 60]
        times.append(now)
        self._rate_times = times
        entry["requests"] = int(entry["requests"]) + 1
        entry["images"] = int(entry["images"]) + images
        _safe_write_json(self.quota_path, self._quota)

    def _cache_key(self, image: bytes, model: str, scope: str, prompt: str) -> str:
        return f"{hashlib.sha256(image).hexdigest()}|gemini|{model}|{scope}|{PROMPT_VERSION}|{hashlib.sha256(prompt.encode('utf-8')).hexdigest()[:12]}"

    def _run_batches(self, *, provider: GeminiProvider, scope: str, prompt: str, items: list[tuple[int, str, bytes]], on_result) -> None:
        uncached: list[tuple[int, str, bytes]] = []
        for idx, key_name, image in items:
            raw = self._cache.get(self._cache_key(image, provider.model, scope, prompt))
            if isinstance(raw, dict):
                on_result(idx, key_name, _hydrate_extraction(raw))
            else:
                uncached.append((idx, key_name, image))

        batch_size = max(1, provider.batch_size)
        for start in range(0, len(uncached), batch_size):
            chunk = uncached[start : start + batch_size]
            try:
                self._consume_quota(len(chunk))
                extracted = provider.extract([item[2] for item in chunk], prompt)
            except Exception as exc:  # noqa: BLE001
                self.errors.append(str(exc) if isinstance(exc, QuotaExceeded) else f"gemini: {exc}")
                for idx, key_name, _ in chunk:
                    on_result(idx, key_name, FormExtraction(provider="gemini", model=provider.model, error=str(exc), notes=str(exc)))
                if isinstance(exc, QuotaExceeded):
                    break
                continue

            for (idx, key_name, image), extraction in zip(chunk, extracted):
                on_result(idx, key_name, extraction)
                if extraction.is_usable():
                    data = asdict(extraction)
                    data.pop("error", None)
                    self._cache[self._cache_key(image, provider.model, scope, prompt)] = data
                    if len(self._cache) > 50000:
                        for old_key in list(self._cache)[:10000]:
                            self._cache.pop(old_key, None)

    def extract(self, full_images: list[bytes | None], name_crops: list[bytes | None]) -> list[FormExtraction]:
        if len(full_images) != len(name_crops):
            raise ValueError("full_images và name_crops phải cùng độ dài.")
        results: list[FormExtraction | None] = [None] * len(full_images)
        provider = self.providers.get("gemini")
        if provider is not None:
            items = [(i, "ho_ten", crop) for i, crop in enumerate(name_crops) if crop]
            if items:
                self._run_batches(
                    provider=provider,
                    scope=provider.image_scope,
                    prompt=self._name_prompt(),
                    items=items,
                    on_result=lambda idx, _k, ext: results.__setitem__(idx, ext),
                )
        if self.config.cache_enabled:
            _safe_write_json(self.cache_path, self._cache)
        return [r or FormExtraction(provider="none", error="Không có provider handwriting nào trả kết quả.") for r in results]

    def extract_fields_batch(
        self,
        full_images: list[bytes | None],
        field_crops: list[dict[str, bytes]],
        key_labels: dict[str, str],
        *,
        name_keys: set[str] | None = None,
        key_value_types: dict[str, str] | None = None,
        key_options: dict[str, list[str]] | None = None,
    ) -> list[dict[str, FormExtraction]]:
        if len(full_images) != len(field_crops):
            raise ValueError("full_images và field_crops phải cùng độ dài.")
        if not field_crops:
            return []
        name_key_set = set(name_keys or set())
        requested_keys = {k for crops in field_crops for k in crops}
        results: list[dict[str, FormExtraction]] = [{} for _ in full_images]
        if requested_keys and requested_keys <= name_key_set and len(requested_keys) == 1:
            only_key = next(iter(requested_keys))
            extracted = self.extract(full_images, [crops.get(only_key) for crops in field_crops])
            for idx, ext in enumerate(extracted):
                if only_key in field_crops[idx]:
                    results[idx][only_key] = ext
            return results

        provider = self.providers.get("gemini")
        if provider is None:
            return results

        def store(idx: int, key_name: str, ext: FormExtraction) -> None:
            if key_name not in ext.fields and ext.name:
                ext.fields[key_name] = ext.name
            results[idx][key_name] = ext

        for key_name in sorted(requested_keys):
            prompt = (
                self._name_prompt()
                if key_name in name_key_set
                else build_field_prompt(
                    key_name,
                    key_labels.get(key_name, key_name),
                    value_type=(key_value_types or {}).get(key_name, ""),
                    options=(key_options or {}).get(key_name),
                )
            )
            items = [(i, key_name, crops[key_name]) for i, crops in enumerate(field_crops) if crops.get(key_name)]
            if items:
                self._run_batches(
                    provider=provider,
                    scope=provider.image_scope if key_name in name_key_set else f"field_crop:{key_name}",
                    prompt=prompt,
                    items=items,
                    on_result=store,
                )
        if self.config.cache_enabled:
            _safe_write_json(self.cache_path, self._cache)
        return results

    def test_provider(self, provider_name: str) -> str:
        provider = self.providers.get(provider_name)
        if provider is None:
            raise HandwritingError(f"Provider '{provider_name}' chưa được bật/cấu hình.")
        return provider.test_connection()

    def release(self) -> None:
        for provider in self.providers.values():
            provider.release()

    def close(self) -> None:
        if self.config.cache_enabled:
            _safe_write_json(self.cache_path, self._cache)
        _safe_write_json(self.quota_path, self._quota)
        self.release()
