"""Folder parsing service (local RapidOCR + optional Gemini crop handwriting)."""

from __future__ import annotations

import re
import traceback
from datetime import datetime, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Callable

import numpy as np

from parser.extractor import extract_fields, find_label_block, normalize_match
from parser.handwriting import FormExtraction, HandwritingService, encode_jpeg
from parser.ocr_engine import OcrEngine, build_ocr_engine
from parser.postprocess import apply_postprocess, canonical_phone, is_valid_phone
from parser.preprocess import crop, load_image, resize_max_side
from shared.constants import IMAGE_EXTENSIONS, ItemStatus
from shared.models import AppConfig, FieldMeta, ItemResult, KeyConfig, ParseResult, apply_value_aliases
from shared.paths import resolve_data_path

_NAME_LABEL_PREFIX = re.compile(r"^\s*\d+\s*[.)\-:]*\s*")
_AUTO_SOURCES = {"gemini"}
_FORM_WORDS = {
    "hoc", "sinh", "phu", "huynh", "thong", "tin", "bong", "nganh", "nghe",
    "truong", "cao", "dang", "tay", "lop", "khoa", "tuyen", "nhan", "ky",
    "cau", "hoi", "tap", "tai", "do", "va", "cua", "phieu", "hoctap", "hocbong",
}

ProgressCallback = Callable[[int, int, Path, str], None]
ItemCallback = Callable[[ItemResult], None]
StartedCallback = Callable[[Path], None]


def collect_images(folder: str | Path, recursive: bool = False) -> list[Path]:
    root = Path(folder).expanduser()
    if not root.is_absolute() and not root.exists():
        root = resolve_data_path(folder)
    if not root.exists():
        raise FileNotFoundError(f"Không tìm thấy thư mục ảnh: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"Đường dẫn không phải thư mục: {root}")
    it = root.rglob("*") if recursive else root.glob("*")
    return sorted((p for p in it if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS), key=lambda p: p.name.lower())


def new_job_id(now: datetime | None = None) -> str:
    return f"job_{(now or datetime.now()).strftime('%Y%m%d_%H%M%S')}"


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _clean_model_name(value: str) -> str:
    text = _NAME_LABEL_PREFIX.sub("", (value or "").replace("\n", " ").strip().strip("\"'“”"))
    return re.sub(r"\s+", " ", text).strip(" .,:;-–—_")


def _looks_like_name(value: str) -> bool:
    if not value or len(value) > 80 or len(value.split()) > 6:
        return False
    lowered = value.lower()
    if "trích xuất" in lowered or "json" in lowered or lowered.startswith("bạn là"):
        return False
    return sum(1 for c in value if c.isalpha()) >= 2 and not any(c.isdigit() for c in value)


def _name_similarity(left: str, right: str) -> float:
    return SequenceMatcher(None, normalize_match(left), normalize_match(right)).ratio() if (left and right) else 0.0


def _local_name_is_plausible(value: str | None) -> bool:
    if not value:
        return False
    tokens = [t for t in re.split(r"[\s.,;:/\-–—_]+", value.strip()) if t]
    if not (2 <= len(tokens) <= 6):
        return False
    return all((norm := normalize_match(t)) and norm.isalpha() and 2 <= len(norm) <= 8 and norm not in _FORM_WORDS for t in tokens)


class ParserService:
    def __init__(self, config: AppConfig, ocr: OcrEngine | None = None) -> None:
        self.config = config
        self.ocr = ocr or build_ocr_engine(config.runtime.ocr_engine)
        self.handwriting: HandwritingService | None = None
        self.handwriting_error: str | None = None
        try:
            service = HandwritingService(config.handwriting, output_dir=config.runtime.output_dir)
        except Exception as exc:  # noqa: BLE001
            self.handwriting_error = f"Handwriting provider lỗi: {exc}"
        else:
            if service.enabled():
                self.handwriting = service
                if service.errors:
                    self.handwriting_error = "; ".join(service.errors)
            else:
                self.handwriting_error = "Không có handwriting provider nào được bật; họ tên sẽ cần duyệt tay."

    @property
    def needs_name_crop(self) -> bool:
        return self.handwriting is not None and self.handwriting.enabled()

    def release(self) -> None:
        self.release_ocr()
        if self.handwriting is not None:
            self.handwriting.release()

    def release_ocr(self) -> None:
        release = getattr(self.ocr, "release", None)
        if callable(release):
            release()

    def parse_image(self, path: str | Path, item_id: str = "") -> ItemResult:
        item = self.parse_batch([Path(path)], start_index=1)[0]
        if item_id:
            item.id = item_id
        return item

    def parse_batch(
        self,
        paths: list[str | Path],
        start_index: int = 1,
        on_item: ItemCallback | None = None,
        on_started: StartedCallback | None = None,
    ) -> list[ItemResult]:
        items: list[ItemResult] = []
        field_crops: list[dict[str, bytes]] = []
        enabled_keys = [k for k in self.config.keys if k.enabled]
        key_map = {k.key: k for k in enabled_keys}
        want_crop = self.needs_name_crop

        for offset, path in enumerate(paths):
            image_path = Path(path)
            if on_started is not None:
                on_started(image_path)
            item, image, ocr_result = self._parse_local(image_path, item_id=f"img_{start_index + offset:04d}")
            items.append(item)
            crops_for_item: dict[str, bytes] = {}
            if want_crop and image is not None and ocr_result is not None:
                for key in enabled_keys:
                    if self._should_use_handwriting(key, item.fields.get(key.key) or "", item.field_meta.get(key.key)):
                        cropped = self._field_crop(image, ocr_result, key)
                        if cropped is not None:
                            crops_for_item[key.key] = encode_jpeg(cropped, max_side=1600, upscale_below=900)
            field_crops.append(crops_for_item)

        if self.handwriting is not None and any(field_crops):
            try:
                per_image = self.handwriting.extract_fields_batch(
                    [None] * len(paths),
                    field_crops,
                    {k.key: (k.image_label or k.label or k.key) for k in enabled_keys},
                    name_keys={k.key for k in enabled_keys if self._is_name_key(k)},
                    key_value_types={k.key: (k.parse.value_type or "") for k in enabled_keys},
                    key_options={k.key: list(k.parse.options) for k in enabled_keys if k.parse.options},
                )
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                per_image = [{k: FormExtraction(provider="handwriting", error=str(exc), notes=str(exc)) for k in crops} for crops in field_crops]
            for item, extractions in zip(items, per_image):
                for key_name, ext in extractions.items():
                    if key_name in key_map:
                        self._merge_key_extraction(item, key_map[key_name], ext)

        for item in items:
            self._finalize_item(item)
            if on_item is not None:
                on_item(item)
        return items

    def parse_folder(self, folder: str | Path | None = None, on_item: ItemCallback | None = None, on_progress: ProgressCallback | None = None) -> ParseResult:
        source = Path(folder or self.config.source.image_folder)
        images = collect_images(source, self.config.source.recursive)
        result = ParseResult(job_id=new_job_id(), created_at=utc_timestamp(), source_dir=str(source), config_version=self.config.version)
        total, batch_size, index = len(images), self._batch_size(), 0
        for start in range(0, total, batch_size):
            for item in self.parse_batch(images[start : start + batch_size], start_index=start + 1, on_item=on_item):
                index += 1
                result.items.append(item)
                if on_progress is not None:
                    on_progress(index, total, Path(item.file_path), item.status)
        result.recompute_summary()
        return result

    def _batch_size(self) -> int:
        if self.handwriting is None or not self.handwriting.providers:
            return 1
        return max(max(1, int(getattr(p, "batch_size", 1))) for p in self.handwriting.providers.values())

    def _is_name_key(self, key: KeyConfig) -> bool:
        if (key.parse.value_type or "").lower() == "name" or key.key.strip().lower() in {"ho_ten", "ho_va_ten", "name", "full_name"}:
            return True
        norm = normalize_match(f"{key.image_label} {key.label}")
        return "ho" in norm and "ten" in norm

    def _is_phone_key(self, key: KeyConfig) -> bool:
        if (key.parse.value_type or "").lower() == "phone" or key.key.strip().lower() in {"so_dien_thoai", "sdt", "phone"}:
            return True
        norm = normalize_match(f"{key.image_label} {key.label}")
        return "sdt" in norm or "dienthoai" in norm or "phone" in norm

    def _is_multi_key(self, key: KeyConfig) -> bool:
        return (key.parse.value_type or "").strip().lower() == "multi_choice" or (key.input.input_type or "").strip().lower() == "checkbox"

    def _should_use_handwriting(self, key: KeyConfig, local_value: str, local_meta: FieldMeta | None) -> bool:
        if (key.input.input_type or "").strip().lower() == "file":
            return False
        mode = (key.parse.handwriting_mode or "auto").strip().lower()
        if mode in {"always", "never"}:
            return mode == "always"
        vtype = (key.parse.value_type or "").strip().lower()
        if vtype == "phone" or self._is_phone_key(key):
            return not is_valid_phone(local_value)
        if vtype == "number":
            return not (local_value.isdigit() and local_meta is not None and local_meta.confidence >= self.config.runtime.confidence_threshold)
        if vtype in {"name", "choice", "multi_choice"} or self._is_name_key(key):
            return True
        return not local_value.strip() or local_meta is None or local_meta.confidence < self.config.runtime.confidence_threshold

    def _name_key(self):
        return next((k for k in self.config.keys if k.enabled and self._is_name_key(k)), None)

    def _phone_key(self):
        return next((k for k in self.config.keys if k.enabled and self._is_phone_key(k)), None)

    def _parse_local(self, image_path: Path, item_id: str) -> tuple[ItemResult, np.ndarray | None, object | None]:
        item = ItemResult(id=item_id, file_name=image_path.name, file_path=str(image_path), status=ItemStatus.PARSING.value)
        image, ocr_result = None, None
        try:
            image = resize_max_side(load_image(image_path), self.config.runtime.max_image_side_px)
            ocr_result = self.ocr.recognize(image)
            non_file = [k for k in self.config.keys if (k.input.input_type or "").strip().lower() != "file"]
            fields, meta, overall = extract_fields(image, ocr_result, self.ocr, non_file, self.config.runtime.confidence_threshold)
            for key in self.config.keys:
                if not key.enabled:
                    continue
                if (key.input.input_type or "").strip().lower() == "file":
                    fields[key.key] = str(image_path)
                    meta[key.key] = FieldMeta(confidence=1.0, source_label=key.image_label or "file", raw_text=str(image_path), source="file")
                elif key.parse.value_aliases and fields.get(key.key):
                    fields[key.key] = apply_value_aliases(fields[key.key], key.parse.value_aliases, multi=self._is_multi_key(key))
            item.fields, item.field_meta, item.confidence, item.status = fields, meta, overall, ItemStatus.PARSED.value
        except Exception as exc:  # noqa: BLE001
            item.status, item.error, item.confidence = ItemStatus.ERROR.value, f"{exc}", 0.0
            traceback.print_exc()
        return item, image, ocr_result

    def _right_bound_for_row(self, image: np.ndarray, ocr_result, label_block, key) -> float:
        _x0, y0, x1, y1 = label_block.box
        right_edge, y_mid = float(image.shape[1]) * 0.96, (y0 + y1) / 2.0
        for other in self.config.keys:
            if other.enabled and other.key != key.key and other.image_label:
                ob = find_label_block(ocr_result.blocks, other.image_label)
                if ob is not None and ob is not label_block and ob.box[0] > x1 and ob.box[1] <= y_mid <= ob.box[3]:
                    right_edge = min(right_edge, ob.box[0] - 4.0)
        return max(x1 + max(1.0, x1 - label_block.box[0]) * 0.03, right_edge)

    def _neighbor_section_crop(self, image: np.ndarray, ocr_result, key) -> np.ndarray | None:
        numbered = re.match(r"^\s*(\d+)\s*[.)\-:]", key.image_label or "")
        if not numbered or ocr_result is None:
            return None
        sec_num, anchors = int(numbered.group(1)), {}
        for other in self.config.keys:
            if other.enabled and other.key != key.key and other.image_label:
                m = re.match(r"^\s*(\d+)\s*[.)\-:]", other.image_label)
                if m and (blk := find_label_block(ocr_result.blocks, other.image_label)) is not None:
                    anchors[int(m.group(1))] = blk
        img_w = float(image.shape[1])
        if (sec_num + 1) in anchors:
            nxt = anchors[sec_num + 1]
            row_h, after = max(36.0, nxt.height), anchors.get(sec_num + 2)
            step = max(row_h * 0.85, after.box[1] - nxt.box[1]) if after is not None else row_h
            return crop(image, (max(0.0, nxt.box[0] - 24.0), nxt.box[1] - step * 1.15, img_w * 0.96, nxt.box[1] + step * 0.35))
        if (sec_num - 1) in anchors:
            prev = anchors[sec_num - 1]
            row_h = max(36.0, prev.height)
            return crop(image, (max(0.0, prev.box[0] - 24.0), prev.box[3] - row_h * 0.15, img_w * 0.96, prev.box[3] + row_h * 1.25))
        return None

    def _field_crop(self, image: np.ndarray, ocr_result, key) -> np.ndarray | None:
        label = find_label_block(ocr_result.blocks, key.image_label)
        if label is not None:
            x0, y0, x1, y1 = label.box
            ln, en = normalize_match(label.text), normalize_match(key.image_label)
            exact, pos = en in ln, (key.parse.value_position or "").lower()
            merged = exact and len(ln) > len(en) + 3
            if not exact or merged:
                w, h, vert = max(1.0, x1 - x0), max(1.0, y1 - y0), (0.4 if merged else 0.15)
                right = self._right_bound_for_row(image, ocr_result, label, key) if pos in {"right", "right_or_below"} else x1 + w * 0.03
                return crop(image, (x0 - w * 0.03, y0 - h * vert, right, y1 + h * vert))
            if pos == "below":
                return crop(image, (x0 - (x1 - x0) * 0.1, y1, min(float(image.shape[1]), x1 + (x1 - x0) * 1.6), y1 + (y1 - y0) * 2.2))
            h = max(1.0, y1 - y0)
            return crop(image, (x0 + (x1 - x0) * 0.45, y0 - h * 0.45, self._right_bound_for_row(image, ocr_result, label, key), y1 + h * 0.45))
        if (neighbor := self._neighbor_section_crop(image, ocr_result, key)) is not None:
            return neighbor
        if len(key.parse.roi) == 4:
            h, w = image.shape[:2]
            r = key.parse.roi
            return crop(image, (r[0] * w, r[1] * h, r[2] * w, r[3] * h))
        return None

    def _gate_confidence(self, provider: str) -> float:
        return self.config.handwriting.gemini.min_confidence if provider == "gemini" else self.config.handwriting.min_confidence

    def _note_failure(self, item: ItemResult, key: KeyConfig, note: str, *, force_review: bool = False) -> None:
        current = item.field_meta.get(key.key)
        if current is not None:
            current.notes = note
            if force_review or not item.fields.get(key.key):
                current.needs_review = True
            item.field_meta[key.key] = current
        elif not item.fields.get(key.key):
            item.field_meta[key.key] = FieldMeta(source_label=key.image_label, needs_review=True, error=note)

    def _merge_key_extraction(self, item: ItemResult, key: KeyConfig, extraction: FormExtraction) -> None:
        if self._is_name_key(key):
            self._merge_name(item, key, extraction)
        elif self._is_phone_key(key):
            self._merge_phone(item, key, extraction)
        else:
            self._merge_generic_field(item, key, extraction)

    def _merge_generic_field(self, item: ItemResult, key: KeyConfig, extraction: FormExtraction) -> None:
        raw_val = extraction.value_for(key.key, key.parse.value_type)
        if not raw_val or extraction.error:
            if extraction.error:
                self._note_failure(item, key, f"{extraction.provider or 'handwriting'}: {extraction.error}")
            return
        cleaned = apply_postprocess(raw_val, key.parse.postprocess)
        if key.parse.value_aliases:
            cleaned = apply_value_aliases(cleaned, key.parse.value_aliases, multi=self._is_multi_key(key))
        if not cleaned:
            return
        conf = extraction.confidence_for(key.key)
        item.fields[key.key] = cleaned
        item.field_meta[key.key] = FieldMeta(
            confidence=conf,
            source_label=key.image_label,
            raw_text=extraction.raw_text or raw_val,
            needs_review=conf < self._gate_confidence(extraction.provider) or extraction.provider not in _AUTO_SOURCES,
            source=extraction.provider or "handwriting",
            provider=extraction.provider,
            notes=extraction.notes,
        )

    def _merge_name(self, item: ItemResult, key, extraction: FormExtraction) -> None:
        if extraction is None or not extraction.has_name():
            msg = extraction.error if (extraction is not None and extraction.error) else "Không có kết quả handwriting."
            self._note_failure(item, key, f"{getattr(extraction, 'provider', '') or 'handwriting'}: {msg}")
            return
        provider_name = _clean_model_name(extraction.name)
        if not _looks_like_name(provider_name):
            self._note_failure(item, key, f"{extraction.provider}: tên không hợp lệ {extraction.name!r}", force_review=True)
            return
        local_value = item.fields.get(key.key)
        similarity = _name_similarity(local_value or "", provider_name)
        local_plausible = _local_name_is_plausible(local_value)
        notes = extraction.notes
        if local_plausible and similarity < self.config.handwriting.min_similarity:
            notes = f"{notes} Local và provider khác nhau; ưu tiên kết quả provider.".strip()
        elif local_value and not local_plausible:
            notes = f"{notes} Local OCR không đủ tin cậy để đối chiếu; dùng kết quả provider.".strip()
        item.fields[key.key] = provider_name
        item.field_meta[key.key] = FieldMeta(
            confidence=extraction.confidence,
            source_label=key.image_label,
            raw_text=extraction.raw_text or provider_name,
            needs_review=extraction.confidence < self._gate_confidence(extraction.provider) or extraction.provider not in _AUTO_SOURCES,
            source=extraction.provider or "handwriting",
            provider=extraction.provider,
            similarity=similarity,
            notes=notes,
        )

    def _merge_phone(self, item: ItemResult, key, extraction: FormExtraction) -> None:
        local_value = item.fields.get(key.key) or ""
        provider_phone = canonical_phone(extraction.student_phone)
        meta = item.field_meta.get(key.key)
        if not provider_phone:
            return
        if is_valid_phone(local_value):
            if canonical_phone(local_value) != provider_phone and meta is not None:
                meta.notes = f"{meta.notes} {extraction.provider} đọc SĐT {provider_phone}; giữ kết quả local.".strip()
                item.field_meta[key.key] = meta
            return
        item.fields[key.key] = provider_phone
        item.field_meta[key.key] = FieldMeta(
            confidence=extraction.confidence,
            source_label=key.image_label,
            raw_text=extraction.student_phone,
            needs_review=extraction.confidence < self.config.handwriting.min_confidence,
            source=extraction.provider or "handwriting",
            provider=extraction.provider,
            notes=f"{extraction.notes} SĐT lấy từ handwriting provider vì local không đọc được.".strip(),
        )

    def _finalize_item(self, item: ItemResult) -> None:
        if item.status == ItemStatus.ERROR.value:
            return
        item.status = ItemStatus.PARSED.value
        threshold = self.config.runtime.confidence_threshold
        for key in self.config.keys:
            if not key.enabled:
                continue
            value, meta = item.fields.get(key.key), item.field_meta.get(key.key)
            if meta is None:
                continue
            vtype = (key.parse.value_type or "").lower()
            effective = min(threshold, 0.60) if (vtype == "phone" and is_valid_phone(value)) else threshold
            if (value and meta.confidence < effective) or (key.required and not value):
                meta.needs_review = True
            if meta.source in {"gemini", "ollama"} and value and meta.confidence < self._gate_confidence(meta.source):
                meta.needs_review = True
            if (vtype == "name" or meta.source in {"gemini", "ollama"}) and meta.source not in _AUTO_SOURCES and value:
                meta.needs_review = True
        confs = [m.confidence for m in item.field_meta.values() if m.confidence > 0]
        item.confidence = sum(confs) / len(confs) if confs else 0.0
