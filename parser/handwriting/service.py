"""Orchestrates local Ollama + Gemini fallback, cache and quota."""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime
from pathlib import Path

from parser.handwriting.base import (
    FormExtraction,
    HandwritingError,
    QuotaExceeded,
    build_field_prompt,
    build_multi_field_prompt,
    load_prompt,
)
from parser.handwriting.gemini import GeminiProvider
from parser.handwriting.ollama import OllamaProvider
from parser.handwriting.sidecar import maybe_start_ollama
from shared.models import HandwritingConfig
from shared.paths import resolve_data_path

PACIFIC_TZ = "America/Los_Angeles"
PROMPT_VERSION = "v1"

# A provider whose confidence can be trusted enough to auto-submit a name.
# Everything else (local Ollama) only fills gaps and always needs review.
_TRUSTED_NAME_PROVIDERS = {"gemini"}

_FALLBACK_FULL_FORM = """Trích xuất họ tên và SĐT học sinh từ phiếu đăng ký.
Chỉ trả về JSON: {"results":[{"index":0,"ho_va_ten":"...","sdt_hoc_sinh":"...","confidence":0.0}]}"""

_FALLBACK_NAME_CROP = """Đọc họ tên viết tay trong ảnh crop.
Chỉ trả về JSON: {"results":[{"index":0,"text":"..."}]}"""

_FALLBACK_NAME_CROP_GEMINI = """Đọc họ tên viết tay trong ảnh crop.
Chỉ trả về JSON: {"results":[{"index":0,"ho_va_ten":"...","confidence":0.0}]}"""


def _pacific_date(now: datetime | None = None) -> str:
    now = now or datetime.now()
    try:
        from zoneinfo import ZoneInfo

        return now.astimezone(ZoneInfo(PACIFIC_TZ)).date().isoformat()
    except Exception:  # noqa: BLE001
        return now.date().isoformat()


def _atomic_write_json(path: Path, payload: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        temporary.replace(path)
    except OSError:
        pass


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _extraction_to_dict(result: FormExtraction) -> dict:
    return {
        "name": result.name,
        "student_phone": result.student_phone,
        "parent_phone": result.parent_phone,
        "confidence": result.confidence,
        "raw_text": result.raw_text,
        "notes": result.notes,
        "provider": result.provider,
        "model": result.model,
        "fields": dict(result.fields),
        "field_confidences": dict(result.field_confidences),
    }


def _extraction_from_dict(data: dict) -> FormExtraction:
    raw_fields = data.get("fields")
    raw_confs = data.get("field_confidences")
    return FormExtraction(
        name=str(data.get("name") or ""),
        student_phone=str(data.get("student_phone") or ""),
        parent_phone=str(data.get("parent_phone") or ""),
        confidence=float(data.get("confidence") or 0.0),
        raw_text=str(data.get("raw_text") or ""),
        notes=str(data.get("notes") or ""),
        provider=str(data.get("provider") or ""),
        model=str(data.get("model") or ""),
        fields={str(k): str(v) for k, v in raw_fields.items()}
        if isinstance(raw_fields, dict)
        else {},
        field_confidences={str(k): float(v) for k, v in raw_confs.items()}
        if isinstance(raw_confs, dict)
        else {},
    )


class HandwritingService:
    def __init__(
        self,
        config: HandwritingConfig,
        output_dir: str | Path = "output",
        transports: dict | None = None,
    ) -> None:
        self.config = config
        self.output_dir = resolve_data_path(output_dir)
        self.cache_path = self.output_dir / ".handwriting_cache.json"
        self.quota_path = self.output_dir / ".handwriting_quota.json"
        self._cache = _read_json(self.cache_path) if config.cache_enabled else {}
        self._quota = _read_json(self.quota_path)
        self._rate_times: dict[str, list[float]] = {}
        self._transports = transports or {}
        self.providers: dict[str, object] = {}
        self.errors: list[str] = []
        # The installer can ship Ollama + model blobs.  Start that sidecar only
        # when it exists; a developer's external `ollama serve` is left alone.
        self.sidecar = maybe_start_ollama(config.ollama)
        if self.sidecar is not None and self.sidecar.message and not self.sidecar.managed:
            if self.sidecar.process is None:
                self.errors.append(self.sidecar.message)
        self._build_providers()

    # ------------------------------------------------------------- providers
    def _build_providers(self) -> None:
        for name in self.config.enabled_providers():
            try:
                if name == "ollama":
                    cfg = self.config.ollama
                    self.providers[name] = OllamaProvider(
                        base_url=cfg.base_url,
                        model=cfg.model,
                        image_scope=cfg.image_scope,
                        batch_size=cfg.batch_size,
                        timeout=cfg.timeout_seconds,
                        keep_alive=cfg.keep_alive,
                        num_ctx=cfg.num_ctx,
                        transport=self._transports.get("ollama"),
                    )
                elif name == "gemini":
                    cfg = self.config.gemini
                    self.providers[name] = GeminiProvider(
                        api_key=cfg.resolved_api_key(),
                        model=cfg.model,
                        image_scope=cfg.image_scope,
                        batch_size=cfg.batch_size,
                        timeout=cfg.timeout_seconds,
                        transport=self._transports.get("gemini"),
                    )
            except Exception as exc:  # noqa: BLE001
                self.errors.append(f"{name}: {exc}")

    def _ensure_sidecar(self) -> None:
        """Restart the bundled Ollama server after a RAM-release between chunks."""

        if self.sidecar is not None:
            return
        sidecar = maybe_start_ollama(self.config.ollama)
        if sidecar is not None:
            self.sidecar = sidecar
            if not sidecar.managed and sidecar.message and sidecar.process is None:
                if sidecar.message not in self.errors:
                    self.errors.append(sidecar.message)

    def enabled(self) -> bool:
        return bool(self.providers)

    def provider_order(self) -> list[str]:
        return list(self.providers)

    def _prompt_for(self, provider_name: str) -> str:
        # The prompt must match the provider *and* the image scope:
        # - a name-crop image needs the name-crop prompt (the full-form prompt
        #   includes phone hints and an example name a small model may echo);
        # - Gemini returns a confidence so it can gate auto-submit, while the
        #   local model is asked for plain text only (it copies example values
        #   verbatim, which would fake a high confidence).
        if provider_name == "ollama":
            cfg = self.config.ollama
        else:
            cfg = self.config.gemini
        if getattr(cfg, "image_scope", "name_crop") == "full_form":
            default_file = "parser/handwriting/prompts/full_form_vi.txt"
            fallback = _FALLBACK_FULL_FORM
        elif provider_name == "gemini":
            default_file = "parser/handwriting/prompts/name_crop_gemini_vi.txt"
            fallback = _FALLBACK_NAME_CROP_GEMINI
        else:
            default_file = "parser/handwriting/prompts/name_crop_vi.txt"
            fallback = _FALLBACK_NAME_CROP
        return load_prompt(cfg.prompt_file or default_file, fallback)

    # ----------------------------------------------------------------- quota
    def _quota_for(self, provider: str) -> dict:
        today = _pacific_date()
        entry = self._quota.get(provider)
        if not isinstance(entry, dict) or entry.get("date") != today:
            entry = {"date": today, "requests": 0, "images": 0}
            self._quota[provider] = entry
        return entry

    def _save_quota(self) -> None:
        _atomic_write_json(self.quota_path, self._quota)

    def quota_snapshot(self, provider: str = "gemini") -> dict:
        entry = self._quota_for(provider)
        if provider == "gemini":
            limit = self.config.gemini.max_requests_per_day
        else:
            limit = 0
        return {
            "date": entry["date"],
            "requests": int(entry["requests"]),
            "images": int(entry["images"]),
            "limit": limit,
        }

    def _check_quota(self, provider: str) -> None:
        if provider != "gemini":
            return
        limit = self.config.gemini.max_requests_per_day
        entry = self._quota_for(provider)
        if limit > 0 and int(entry["requests"]) >= limit:
            raise QuotaExceeded(
                f"Đã dùng {entry['requests']}/{limit} request Gemini hôm nay."
            )

    def _consume(self, provider: str, images: int) -> None:
        entry = self._quota_for(provider)
        entry["requests"] = int(entry["requests"]) + 1
        entry["images"] = int(entry["images"]) + images
        self._save_quota()

    def _wait_for_rate_limit(self, provider: str) -> None:
        if provider != "gemini":
            return
        now = time.monotonic()
        times = [item for item in self._rate_times.get(provider, []) if now - item < 60]
        limit = max(1, self.config.gemini.max_requests_per_minute)
        if len(times) >= limit:
            sleep_for = 60 - (now - times[0]) + 0.05
            if sleep_for > 0:
                time.sleep(min(sleep_for, 60))
            now = time.monotonic()
            times = [item for item in times if now - item < 60]
        times.append(now)
        self._rate_times[provider] = times

    # ----------------------------------------------------------------- cache
    def _cache_key(
        self, image: bytes, provider: str, model: str, scope: str, prompt: str
    ) -> str:
        digest = hashlib.sha256(image).hexdigest()
        prompt_digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:12]
        return f"{digest}|{provider}|{model}|{scope}|{PROMPT_VERSION}|{prompt_digest}"

    def _cache_get(self, key: str) -> FormExtraction | None:
        raw = self._cache.get(key)
        if not isinstance(raw, dict):
            return None
        return _extraction_from_dict(raw)

    def _cache_put(self, key: str, result: FormExtraction) -> None:
        self._cache[key] = _extraction_to_dict(result)
        if len(self._cache) > 50000:
            for old_key in list(self._cache)[:10000]:
                self._cache.pop(old_key, None)

    def _save_cache(self) -> None:
        if self.config.cache_enabled:
            _atomic_write_json(self.cache_path, self._cache)

    # --------------------------------------------------------------- extract
    def extract(
        self,
        full_images: list[bytes | None],
        name_crops: list[bytes | None],
    ) -> list[FormExtraction]:
        if len(full_images) != len(name_crops):
            raise ValueError("full_images và name_crops phải cùng độ dài.")
        self._ensure_sidecar()
        results: list[FormExtraction | None] = [None] * len(full_images)
        threshold = self.config.min_confidence

        for provider_name in self.provider_order():
            provider = self.providers[provider_name]
            pending = [
                index
                for index, current in enumerate(results)
                if current is None
                or not current.has_name()
                or (
                    current.confidence < threshold
                    and current.provider not in _TRUSTED_NAME_PROVIDERS
                )
            ]
            if not pending:
                continue

            scope = getattr(provider, "image_scope", "name_crop")
            source = full_images if scope == "full_form" else name_crops
            pending = [index for index in pending if source[index]]
            if not pending:
                continue

            prompt = self._prompt_for(provider_name)
            batch_size = max(1, int(getattr(provider, "batch_size", 1)))

            # Serve cached entries first.
            uncached: list[int] = []
            for index in pending:
                image = source[index]
                assert image is not None
                key = self._cache_key(
                    image,
                    provider_name,
                    getattr(provider, "model", ""),
                    scope,
                    prompt,
                )
                cached = self._cache_get(key)
                if cached is not None:
                    results[index] = self._pick_better(
                        results[index], cached, provider_name
                    )
                else:
                    uncached.append(index)

            for start in range(0, len(uncached), batch_size):
                chunk = uncached[start : start + batch_size]
                if not chunk:
                    continue
                images = [source[index] for index in chunk if source[index]]
                if len(images) != len(chunk):
                    continue
                try:
                    self._check_quota(provider_name)
                    self._wait_for_rate_limit(provider_name)
                    self._consume(provider_name, len(chunk))
                    extracted = provider.extract(images, prompt)
                except QuotaExceeded as exc:
                    for index in chunk:
                        results[index] = self._pick_better(
                            results[index],
                            FormExtraction(
                                provider=provider_name,
                                model=getattr(provider, "model", ""),
                                error=str(exc),
                                notes=str(exc),
                            ),
                            provider_name,
                        )
                    self.errors.append(str(exc))
                    break
                except Exception as exc:  # noqa: BLE001 - one provider must not stop the job
                    self.errors.append(f"{provider_name}: {exc}")
                    for index in chunk:
                        results[index] = self._pick_better(
                            results[index],
                            FormExtraction(
                                provider=provider_name,
                                model=getattr(provider, "model", ""),
                                error=str(exc),
                                notes=str(exc),
                            ),
                            provider_name,
                        )
                    continue

                for index, extraction in zip(chunk, extracted):
                    results[index] = self._pick_better(
                        results[index], extraction, provider_name
                    )
                    image = source[index]
                    if image is not None and extraction.is_usable():
                        self._cache_put(
                            self._cache_key(
                                image,
                                provider_name,
                                getattr(provider, "model", ""),
                                scope,
                                prompt,
                            ),
                            extraction,
                        )

        self._save_cache()
        return [
            result
            or FormExtraction(
                provider="none",
                error="Không có provider handwriting nào trả kết quả.",
                notes="Không có provider handwriting nào trả kết quả.",
            )
            for result in results
        ]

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
        """Generic multi-key handwriting extraction.

        For each image index, returns ``{key_name: FormExtraction}`` for the
        keys requested in ``field_crops[index]`` (or all ``key_labels`` when a
        provider uses ``full_form``).
        """
        if len(full_images) != len(field_crops):
            raise ValueError("full_images và field_crops phải cùng độ dài.")
        if not field_crops:
            return []

        self._ensure_sidecar()
        threshold = self.config.min_confidence
        name_key_set = set(name_keys or set())
        results: list[dict[str, FormExtraction]] = [{} for _ in full_images]

        # Fast-path: if only a single name key is requested across the batch,
        # delegate to self.extract() so single-key behavior/caching is identical.
        requested_keys = {k for crops in field_crops for k in crops}
        if requested_keys and requested_keys <= name_key_set and len(requested_keys) == 1:
            only_key = next(iter(requested_keys))
            name_crops = [crops.get(only_key) for crops in field_crops]
            extracted = self.extract(full_images, name_crops)
            for idx, ext in enumerate(extracted):
                if only_key in field_crops[idx]:
                    results[idx][only_key] = ext
            return results

        for provider_name in self.provider_order():
            provider = self.providers[provider_name]
            scope = getattr(provider, "image_scope", "name_crop")
            batch_size = max(1, int(getattr(provider, "batch_size", 1)))

            if scope == "full_form":
                pending_indices = [
                    idx
                    for idx, crops in enumerate(field_crops)
                    if full_images[idx] is not None
                    and any(
                        self._needs_provider(results[idx].get(k), k, threshold)
                        for k in crops
                    )
                ]
                if not pending_indices:
                    continue
                prompt = build_multi_field_prompt(
                    [(k, key_labels.get(k, k)) for k in sorted(requested_keys)],
                    provider_name,
                    key_options=key_options,
                )
                self._run_key_batches(
                    provider_name=provider_name,
                    provider=provider,
                    scope=scope,
                    prompt=prompt,
                    items=[(idx, "__all__", full_images[idx]) for idx in pending_indices if full_images[idx]],
                    batch_size=batch_size,
                    on_result=lambda idx, _k, ext: self._store_multi_field(
                        results[idx], field_crops[idx], ext, provider_name
                    ),
                )
                continue

            # Crop mode (e.g. Gemini name_crop / field crops): group by key_name
            # so each key gets its tailored label prompt and batches up to batch_size.
            for key_name in sorted(requested_keys):
                if key_name in name_key_set:
                    prompt = self._prompt_for(provider_name)
                else:
                    prompt = build_field_prompt(
                        key_name,
                        key_labels.get(key_name, key_name),
                        provider_name,
                        value_type=(key_value_types or {}).get(key_name, ""),
                        options=(key_options or {}).get(key_name),
                    )
                pending_items: list[tuple[int, str, bytes]] = []
                for idx, crops in enumerate(field_crops):
                    crop = crops.get(key_name)
                    if not crop:
                        continue
                    if self._needs_provider(results[idx].get(key_name), key_name, threshold):
                        pending_items.append((idx, key_name, crop))
                if not pending_items:
                    continue
                self._run_key_batches(
                    provider_name=provider_name,
                    provider=provider,
                    scope=f"field_crop:{key_name}" if key_name not in name_key_set else scope,
                    prompt=prompt,
                    items=pending_items,
                    batch_size=batch_size,
                    on_result=lambda idx, k, ext: self._store_single_field(
                        results[idx], k, ext, provider_name
                    ),
                )

        self._save_cache()
        return results

    def _needs_provider(
        self, current: FormExtraction | None, key_name: str, threshold: float
    ) -> bool:
        if current is None:
            return True
        if not current.value_for(key_name) and not current.is_usable():
            return True
        return (
            current.confidence_for(key_name) < threshold
            and current.provider not in _TRUSTED_NAME_PROVIDERS
        )

    def _store_single_field(
        self,
        target: dict[str, FormExtraction],
        key_name: str,
        extraction: FormExtraction,
        provider_name: str,
    ) -> None:
        if key_name not in extraction.fields and extraction.name:
            extraction.fields[key_name] = extraction.name
        target[key_name] = self._pick_better(
            target.get(key_name), extraction, provider_name
        )

    def _store_multi_field(
        self,
        target: dict[str, FormExtraction],
        requested: dict[str, bytes],
        extraction: FormExtraction,
        provider_name: str,
    ) -> None:
        for key_name in requested:
            target[key_name] = self._pick_better(
                target.get(key_name), extraction, provider_name
            )

    def _run_key_batches(
        self,
        *,
        provider_name: str,
        provider,
        scope: str,
        prompt: str,
        items: list[tuple[int, str, bytes]],
        batch_size: int,
        on_result,
    ) -> None:
        model = getattr(provider, "model", "")
        uncached: list[tuple[int, str, bytes]] = []
        for idx, key_name, image in items:
            cache_k = self._cache_key(image, provider_name, model, scope, prompt)
            cached = self._cache_get(cache_k)
            if cached is not None:
                on_result(idx, key_name, cached)
            else:
                uncached.append((idx, key_name, image))

        for start in range(0, len(uncached), batch_size):
            chunk = uncached[start : start + batch_size]
            images = [item[2] for item in chunk]
            try:
                self._check_quota(provider_name)
                self._wait_for_rate_limit(provider_name)
                self._consume(provider_name, len(chunk))
                extracted = provider.extract(images, prompt)
            except QuotaExceeded as exc:
                for idx, key_name, _img in chunk:
                    on_result(
                        idx,
                        key_name,
                        FormExtraction(
                            provider=provider_name,
                            model=model,
                            error=str(exc),
                            notes=str(exc),
                        ),
                    )
                self.errors.append(str(exc))
                break
            except Exception as exc:  # noqa: BLE001
                self.errors.append(f"{provider_name}: {exc}")
                for idx, key_name, _img in chunk:
                    on_result(
                        idx,
                        key_name,
                        FormExtraction(
                            provider=provider_name,
                            model=model,
                            error=str(exc),
                            notes=str(exc),
                        ),
                    )
                continue

            for (idx, key_name, image), extraction in zip(chunk, extracted):
                on_result(idx, key_name, extraction)
                if extraction.is_usable():
                    self._cache_put(
                        self._cache_key(image, provider_name, model, scope, prompt),
                        extraction,
                    )

    def _pick_better(
        self,
        current: FormExtraction | None,
        candidate: FormExtraction,
        provider_name: str,
    ) -> FormExtraction:
        if current is None:
            return candidate
        current_trusted = (
            current.provider in _TRUSTED_NAME_PROVIDERS and current.has_name()
        )
        candidate_trusted = (
            candidate.provider in _TRUSTED_NAME_PROVIDERS and candidate.has_name()
        )
        # Never let the small local model replace a cloud reading merely because
        # it reports a (possibly copied) higher confidence.
        if candidate_trusted and not current_trusted:
            return candidate
        if current_trusted and not candidate_trusted:
            return current
        if candidate.has_name() and not current.has_name():
            return candidate
        if current.has_name() and not candidate.has_name():
            return current
        if candidate.has_name() and current.has_name():
            if candidate.confidence > current.confidence:
                return candidate
            return current
        # Neither has a name: keep the first provider's diagnosis unless the
        # candidate carries a phone number.
        if candidate.student_phone and not current.student_phone:
            return candidate
        return current

    # ------------------------------------------------------------------ misc
    def test_provider(self, provider_name: str) -> str:
        provider = self.providers.get(provider_name)
        if provider is None:
            raise HandwritingError(f"Provider '{provider_name}' chưa được bật/cấu hình.")
        return provider.test_connection()

    def release(self) -> None:
        for provider in self.providers.values():
            try:
                provider.release()
            except Exception:  # noqa: BLE001
                pass
        if self.sidecar is not None:
            try:
                self.sidecar.stop()
            except Exception:  # noqa: BLE001
                pass
            self.sidecar = None

    def close(self) -> None:
        self._save_cache()
        self._save_quota()
        self.release()


def quota_snapshot(
    output_dir: str | Path = "output", provider: str = "gemini"
) -> dict:
    """Read today's quota without constructing providers."""

    path = resolve_data_path(output_dir) / ".handwriting_quota.json"
    raw = _read_json(path)
    entry = raw.get(provider)
    today = _pacific_date()
    if not isinstance(entry, dict) or entry.get("date") != today:
        return {"date": today, "requests": 0, "images": 0, "limit": 0}
    return {
        "date": today,
        "requests": int(entry.get("requests") or 0),
        "images": int(entry.get("images") or 0),
        "limit": 0,
    }
