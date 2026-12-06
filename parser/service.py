"""Folder parsing service (local OCR + optional handwriting providers).

Local RapidOCR is responsible for the phone number and for producing the crops
that handwriting providers consume.  Handwriting extraction is provider
agnostic: it can run on a local Ollama model (full form) and fall back to Gemini
(name crop only).  No provider is required; without one the local result is
kept and the handwriting field is always flagged for review.
"""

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
from shared.models import (
    AppConfig,
    FieldMeta,
    ItemResult,
    KeyConfig,
    ParseResult,
    apply_value_aliases,
)
from shared.paths import resolve_data_path

_NAME_LABEL_PREFIX = re.compile(r"^\s*\d+\s*[.)\-:]*\s*")
_EXTERNAL_SOURCES = {"ollama", "gemini"}
# Only the cloud provider (which actually reads the crop and reports a real
# confidence) may auto-submit handwritten fields.  The small local model copies
# example values verbatim, so its handwriting outputs always need a human.
_AUTO_HANDWRITING_SOURCES = {"gemini"}
_AUTO_NAME_SOURCES = _AUTO_HANDWRITING_SOURCES


def collect_images(folder: str | Path, recursive: bool = False) -> list[Path]:
    root = Path(folder).expanduser()
    if not root.is_absolute() and not root.exists():
        root = resolve_data_path(folder)
    if not root.exists():
        raise FileNotFoundError(f"Không tìm thấy thư mục ảnh: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"Đường dẫn không phải thư mục: {root}")

    iterator = root.rglob("*") if recursive else root.glob("*")
    images = [
        path
        for path in iterator
        if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS
    ]
    return sorted(images, key=lambda path: path.name.lower())


def new_job_id(now: datetime | None = None) -> str:
    now = now or datetime.now()
    return f"job_{now.strftime('%Y%m%d_%H%M%S')}"


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


ProgressCallback = Callable[[int, int, Path, str], None]
ItemCallback = Callable[[ItemResult], None]
StartedCallback = Callable[[Path], None]


def _clean_model_name(value: str) -> str:
    text = (value or "").replace("\n", " ").strip().strip("\"'“”")
    text = _NAME_LABEL_PREFIX.sub("", text)
    text = re.sub(r"\s+", " ", text).strip(" .,:;-–—_")
    return text


def _looks_like_name(value: str) -> bool:
    if not value or len(value) > 80:
        return False
    lowered = value.lower()
    # Guard against a model echoing the prompt instead of the image text.
    if "trích xuất" in lowered or "json" in lowered or lowered.startswith("bạn là"):
        return False
    if len(value.split()) > 6:
        return False
    letters = sum(1 for char in value if char.isalpha())
    if letters < 2:
        return False
    if any(char.isdigit() for char in value):
        return False
    return True


def _name_similarity(left: str, right: str) -> float:
    if not left or not right:
        return 0.0
    return SequenceMatcher(None, normalize_match(left), normalize_match(right)).ratio()


# Words that appear around the name line on this form.  When the local OCR picks
# up a whole printed sentence instead of the handwritten name we must not treat
# it as a trustworthy cross-check for the provider result.
_FORM_WORDS = {
    "hoc",
    "sinh",
    "phu",
    "huynh",
    "thong",
    "tin",
    "bong",
    "nganh",
    "nghe",
    "truong",
    "cao",
    "dang",
    "tay",
    "lop",
    "khoa",
    "tuyen",
    "nhan",
    "ky",
    "cau",
    "hoi",
    "tap",
    "tai",
    "do",
    "va",
    "cua",
    "phieu",
    "hoctap",
    "hocbong",
}


def _local_name_is_plausible(value: str | None) -> bool:
    """Heuristic: is a local OCR value worth comparing against the provider?"""

    if not value:
        return False
    tokens = [token for token in re.split(r"[\s.,;:/\-–—_]+", value.strip()) if token]
    if not (2 <= len(tokens) <= 6):
        return False
    for token in tokens:
        normalized = normalize_match(token)
        if not normalized or not normalized.isalpha():
            return False
        # Vietnamese name syllables are short; long merged words are usually
        # form text ("nhatthong", "tinhocbong").
        if len(normalized) < 2 or len(normalized) > 8:
            return False
        if normalized in _FORM_WORDS:
            return False
    return True


class ParserService:
    def __init__(self, config: AppConfig, ocr: OcrEngine | None = None) -> None:
        self.config = config
        self.ocr = ocr or build_ocr_engine(config.runtime.ocr_engine)
        self.handwriting: HandwritingService | None = None
        self.handwriting_error: str | None = None
        try:
            service = HandwritingService(
                config.handwriting, output_dir=config.runtime.output_dir
            )
        except Exception as exc:  # noqa: BLE001 - provider errors must not stop local OCR
            self.handwriting_error = f"Handwriting provider lỗi: {exc}"
        else:
            if service.enabled():
                self.handwriting = service
                if service.errors:
                    self.handwriting_error = "; ".join(service.errors)
            else:
                self.handwriting_error = (
                    "Không có handwriting provider nào được bật; "
                    "họ tên sẽ cần duyệt tay."
                )

    @property
    def needs_full_image(self) -> bool:
        if self.handwriting is None:
            return False
        return any(
            getattr(provider, "image_scope", "") == "full_form"
            for provider in self.handwriting.providers.values()
        )

    @property
    def needs_name_crop(self) -> bool:
        if self.handwriting is None:
            return False
        return any(
            getattr(provider, "image_scope", "") == "name_crop"
            for provider in self.handwriting.providers.values()
        )

    def release(self) -> None:
        """Drop OCR and unload local models so Chromium can use the RAM."""

        self.release_ocr()
        if self.handwriting is not None:
            self.handwriting.release()

    def release_ocr(self) -> None:
        release = getattr(self.ocr, "release", None)
        if callable(release):
            release()

    # ------------------------------------------------------------- public API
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
        full_images: list[bytes | None] = []
        field_crops: list[dict[str, bytes]] = []
        enabled_keys = [key for key in self.config.keys if key.enabled]
        key_map = {key.key: key for key in enabled_keys}
        key_labels = {key.key: (key.image_label or key.label or key.key) for key in enabled_keys}
        name_keys = {key.key for key in enabled_keys if self._is_name_key(key)}

        want_full = self.needs_full_image
        want_crop = self.needs_name_crop or want_full

        for offset, path in enumerate(paths):
            image_path = Path(path)
            if on_started is not None:
                on_started(image_path)
            item, image, ocr_result = self._parse_local(
                image_path, item_id=f"img_{start_index + offset:04d}"
            )
            items.append(item)
            # Encode lazily: only providers that need an image should pay the
            # JPEG cost on a low-RAM machine.
            full_bytes = None
            if want_full and image is not None:
                full_bytes = encode_jpeg(image)
            crops_for_item: dict[str, bytes] = {}
            if self.handwriting is not None and want_crop and image is not None and ocr_result is not None:
                for key in enabled_keys:
                    local_val = item.fields.get(key.key) or ""
                    local_meta = item.field_meta.get(key.key)
                    if not self._should_use_handwriting(key, local_val, local_meta):
                        continue
                    cropped = self._field_crop(image, ocr_result, key)
                    if cropped is not None:
                        # Small line crops lose detail; enlarge them before the vision
                        # model sees the image (this noticeably helps handwriting).
                        crops_for_item[key.key] = encode_jpeg(
                            cropped, max_side=1600, upscale_below=900
                        )
            full_images.append(full_bytes)
            field_crops.append(crops_for_item)

        if (
            self.handwriting is not None
            and (any(full_images) or any(field_crops))
        ):
            try:
                per_image_extractions = self.handwriting.extract_fields_batch(
                    full_images,
                    field_crops,
                    key_labels,
                    name_keys=name_keys,
                    key_value_types={
                        k.key: (k.parse.value_type or "") for k in enabled_keys
                    },
                    key_options={
                        k.key: list(k.parse.options)
                        for k in enabled_keys
                        if k.parse.options
                    },
                )
            except Exception as exc:  # noqa: BLE001 - providers never stop the job
                traceback.print_exc()
                per_image_extractions = [
                    {
                        k: FormExtraction(
                            provider="handwriting", error=str(exc), notes=str(exc)
                        )
                        for k in crops
                    }
                    for crops in field_crops
                ]
            for item, key_extractions in zip(items, per_image_extractions):
                for key_name, extraction in key_extractions.items():
                    key = key_map.get(key_name)
                    if key is not None:
                        self._merge_key_extraction(item, key, extraction)

        for item in items:
            self._finalize_item(item)
            if on_item is not None:
                on_item(item)
        return items

    def parse_folder(
        self,
        folder: str | Path | None = None,
        on_item: ItemCallback | None = None,
        on_progress: ProgressCallback | None = None,
    ) -> ParseResult:
        source = Path(folder or self.config.source.image_folder)
        images = collect_images(source, self.config.source.recursive)

        result = ParseResult(
            job_id=new_job_id(),
            created_at=utc_timestamp(),
            source_dir=str(source),
            config_version=self.config.version,
        )

        total = len(images)
        batch_size = self._batch_size()
        index = 0
        for start in range(0, len(images), batch_size):
            chunk = images[start : start + batch_size]
            chunk_items = self.parse_batch(
                chunk, start_index=start + 1, on_item=on_item
            )
            for item in chunk_items:
                index += 1
                result.items.append(item)
                if on_progress is not None:
                    on_progress(index, total, Path(item.file_path), item.status)

        result.recompute_summary()
        return result

    # --------------------------------------------------------------- helpers
    def _batch_size(self) -> int:
        if self.handwriting is None:
            return 1
        sizes = [
            max(1, int(getattr(provider, "batch_size", 1)))
            for provider in self.handwriting.providers.values()
        ]
        return max(sizes) if sizes else 1

    def _is_name_key(self, key: KeyConfig) -> bool:
        if (key.parse.value_type or "").lower() == "name":
            return True
        if key.key.strip().lower() in {"ho_ten", "ho_va_ten", "name", "full_name"}:
            return True
        normalized = normalize_match(f"{key.image_label} {key.label}")
        return "ho" in normalized and "ten" in normalized

    def _is_phone_key(self, key: KeyConfig) -> bool:
        if (key.parse.value_type or "").lower() == "phone":
            return True
        if key.key.strip().lower() in {"so_dien_thoai", "sdt", "phone"}:
            return True
        normalized = normalize_match(f"{key.image_label} {key.label}")
        return "sdt" in normalized or "dienthoai" in normalized or "phone" in normalized

    def _is_multi_key(self, key: KeyConfig) -> bool:
        return (
            (key.parse.value_type or "").strip().lower() == "multi_choice"
            or (key.input.input_type or "").strip().lower() == "checkbox"
        )

    def _should_use_handwriting(
        self, key: KeyConfig, local_value: str, local_meta: FieldMeta | None
    ) -> bool:
        if (key.input.input_type or "").strip().lower() == "file":
            return False
        mode = (key.parse.handwriting_mode or "auto").strip().lower()
        if mode == "never":
            return False
        if mode == "always":
            return True
        vtype = (key.parse.value_type or "").strip().lower()
        if vtype == "phone" or self._is_phone_key(key):
            return not is_valid_phone(local_value)
        if vtype == "number":
            return not (
                local_value.isdigit()
                and local_meta is not None
                and local_meta.confidence >= self.config.runtime.confidence_threshold
            )
        if vtype in {"name", "choice", "multi_choice"} or self._is_name_key(key):
            return True
        return (
            not local_value.strip()
            or local_meta is None
            or local_meta.confidence < self.config.runtime.confidence_threshold
        )

    def _name_key(self):
        for key in self.config.keys:
            if key.enabled and self._is_name_key(key):
                return key
        return None

    def _phone_key(self):
        for key in self.config.keys:
            if key.enabled and self._is_phone_key(key):
                return key
        return None

    def _parse_local(
        self, image_path: Path, item_id: str
    ) -> tuple[ItemResult, np.ndarray | None, object | None]:
        item = ItemResult(
            id=item_id,
            file_name=image_path.name,
            file_path=str(image_path),
            status=ItemStatus.PARSING.value,
        )
        image: np.ndarray | None = None
        ocr_result = None
        try:
            image = load_image(image_path)
            image = resize_max_side(image, self.config.runtime.max_image_side_px)
            ocr_result = self.ocr.recognize(image)
            fields, meta, overall = extract_fields(
                image,
                ocr_result,
                self.ocr,
                [
                    key
                    for key in self.config.keys
                    if (key.input.input_type or "").strip().lower() != "file"
                ],
                self.config.runtime.confidence_threshold,
            )
            for key in self.config.keys:
                if not key.enabled:
                    continue
                if (key.input.input_type or "").strip().lower() == "file":
                    fields[key.key] = str(image_path)
                    meta[key.key] = FieldMeta(
                        confidence=1.0,
                        source_label=key.image_label or "file",
                        raw_text=str(image_path),
                        needs_review=False,
                        source="file",
                    )
                elif key.parse.value_aliases and fields.get(key.key):
                    fields[key.key] = apply_value_aliases(
                        fields[key.key],
                        key.parse.value_aliases,
                        multi=self._is_multi_key(key),
                    )
            item.fields = fields
            item.field_meta = meta
            item.confidence = overall
            item.status = ItemStatus.PARSED.value
        except Exception as exc:  # noqa: BLE001 - one bad image must not stop the job
            item.status = ItemStatus.ERROR.value
            item.error = f"{exc}"
            item.confidence = 0.0
            traceback.print_exc()
        return item, image, ocr_result

    def _right_bound_for_row(self, image: np.ndarray, ocr_result, label_block, key) -> float:
        """Extend right crop bound to capture trailing handwriting on the same row."""
        _x0, y0, x1, y1 = label_block.box
        img_width = float(image.shape[1])
        right_edge = img_width * 0.96
        y_mid = (y0 + y1) / 2.0
        for other_key in self.config.keys:
            if not other_key.enabled or other_key.key == key.key or not other_key.image_label:
                continue
            other_block = find_label_block(ocr_result.blocks, other_key.image_label)
            if other_block is None or other_block is label_block:
                continue
            ox0, oy0, _ox1, oy1 = other_block.box
            if ox0 > x1 and oy0 <= y_mid <= oy1:
                right_edge = min(right_edge, ox0 - 4.0)
        return max(x1 + max(1.0, x1 - label_block.box[0]) * 0.03, right_edge)

    def _neighbor_section_crop(self, image: np.ndarray, ocr_result, key) -> np.ndarray | None:
        """Estimate the field band from an adjacent numbered section when OCR drops the label."""
        numbered = re.match(r"^\s*(\d+)\s*[.)\-:]", key.image_label or "")
        if not numbered or ocr_result is None:
            return None
        sec_num = int(numbered.group(1))
        anchors = {}
        for other_key in self.config.keys:
            if not other_key.enabled or other_key.key == key.key or not other_key.image_label:
                continue
            m = re.match(r"^\s*(\d+)\s*[.)\-:]", other_key.image_label)
            if not m:
                continue
            block = find_label_block(ocr_result.blocks, other_key.image_label)
            if block is not None:
                anchors[int(m.group(1))] = block

        img_width = float(image.shape[1])
        if (sec_num + 1) in anchors:
            nxt = anchors[sec_num + 1]
            row_h = max(36.0, nxt.height)
            after_nxt = anchors.get(sec_num + 2)
            step = (
                max(row_h * 0.85, after_nxt.box[1] - nxt.box[1])
                if after_nxt is not None
                else row_h
            )
            box = (
                max(0.0, nxt.box[0] - 24.0),
                nxt.box[1] - step * 1.15,
                img_width * 0.96,
                nxt.box[1] + step * 0.35,
            )
            return crop(image, box)
        if (sec_num - 1) in anchors:
            prev = anchors[sec_num - 1]
            row_h = max(36.0, prev.height)
            box = (
                max(0.0, prev.box[0] - 24.0),
                prev.box[3] - row_h * 0.15,
                img_width * 0.96,
                prev.box[3] + row_h * 1.25,
            )
            return crop(image, box)
        return None

    def _field_crop(self, image: np.ndarray, ocr_result, key) -> np.ndarray | None:
        label = find_label_block(ocr_result.blocks, key.image_label)
        if label is not None:
            x0, y0, x1, y1 = label.box
            label_norm = normalize_match(label.text)
            expected_norm = normalize_match(key.image_label)
            exact = expected_norm in label_norm
            pos = (key.parse.value_position or "").lower()
            # OCR often merges the printed label and the handwritten value into
            # one box.  In that case the name starts right after the label, so
            # cropping only the right side would cut off its beginning; keep the
            # whole line instead.
            merged = exact and len(label_norm) > len(expected_norm) + 3
            if not exact or merged:
                # Fuzzy/merged label: the handwritten value is part of the same
                # block, so capture the whole line (plus a small margin).
                width = max(1.0, x1 - x0)
                height = max(1.0, y1 - y0)
                vertical = 0.4 if merged else 0.15
                right_edge = (
                    self._right_bound_for_row(image, ocr_result, label, key)
                    if pos in {"right", "right_or_below"}
                    else x1 + width * 0.03
                )
                box = (
                    x0 - width * 0.03,
                    y0 - height * vertical,
                    right_edge,
                    y1 + height * vertical,
                )
                return crop(image, box)

            if pos == "below":
                box = (
                    x0 - (x1 - x0) * 0.1,
                    y1,
                    min(float(image.shape[1]), x1 + (x1 - x0) * 1.6),
                    y1 + (y1 - y0) * 2.2,
                )
            else:
                # Start a bit before the middle to include the handwritten
                # value but still keep the printed label as context, with
                # generous vertical margin so tall handwriting isn't clipped.
                height = max(1.0, y1 - y0)
                box = (
                    x0 + (x1 - x0) * 0.45,
                    y0 - height * 0.45,
                    self._right_bound_for_row(image, ocr_result, label, key),
                    y1 + height * 0.45,
                )
            return crop(image, box)

        # Fallback for numbered keys (e.g. "1.Họ và tên") whose printed label
        # was completely mangled by local OCR: infer the row directly above or
        # below an adjacent numbered section on the form.
        neighbor_crop = self._neighbor_section_crop(image, ocr_result, key)
        if neighbor_crop is not None:
            return neighbor_crop

        roi = key.parse.roi
        if len(roi) == 4:
            height, width = image.shape[:2]
            box = (
                roi[0] * width,
                roi[1] * height,
                roi[2] * width,
                roi[3] * height,
            )
            return crop(image, box)
        return None

    def _name_crop(self, image: np.ndarray, ocr_result, key) -> np.ndarray | None:
        return self._field_crop(image, ocr_result, key)

    # ---------------------------------------------------------------- merge
    def _merge_key_extraction(
        self,
        item: ItemResult,
        key: KeyConfig,
        extraction: FormExtraction,
    ) -> None:
        if self._is_name_key(key):
            self._merge_name(item, key, extraction)
        elif self._is_phone_key(key):
            self._merge_phone(item, key, extraction)
        else:
            self._merge_generic_field(item, key, extraction)

    def _merge_generic_field(
        self, item: ItemResult, key: KeyConfig, extraction: FormExtraction
    ) -> None:
        current = item.field_meta.get(key.key)
        local_value = item.fields.get(key.key) or ""
        raw_val = extraction.value_for(key.key, key.parse.value_type)
        if not raw_val or extraction.error:
            if current is not None and extraction is not None and extraction.error:
                current.notes = f"{extraction.provider or 'handwriting'}: {extraction.error}"
                if not local_value:
                    current.needs_review = True
                item.field_meta[key.key] = current
            return

        cleaned = apply_postprocess(raw_val, key.parse.postprocess)
        if key.parse.value_aliases:
            cleaned = apply_value_aliases(
                cleaned,
                key.parse.value_aliases,
                multi=self._is_multi_key(key),
            )
        if not cleaned:
            return
        conf = extraction.confidence_for(key.key)
        if extraction.provider == "gemini":
            min_confidence = self.config.handwriting.gemini.min_confidence
        else:
            min_confidence = self.config.handwriting.min_confidence
        needs_review = (
            conf < min_confidence
            or extraction.provider not in _AUTO_HANDWRITING_SOURCES
        )
        item.fields[key.key] = cleaned
        item.field_meta[key.key] = FieldMeta(
            confidence=conf,
            source_label=key.image_label,
            raw_text=extraction.raw_text or raw_val,
            needs_review=needs_review,
            source=extraction.provider or "handwriting",
            provider=extraction.provider,
            notes=extraction.notes,
        )

    def _merge_extraction(
        self,
        item: ItemResult,
        name_key,
        phone_key,
        extraction: FormExtraction,
    ) -> None:
        if name_key is not None:
            self._merge_name(item, name_key, extraction)
        if phone_key is not None:
            self._merge_phone(item, phone_key, extraction)

    def _merge_name(self, item: ItemResult, key, extraction: FormExtraction) -> None:
        current = item.field_meta.get(key.key)
        local_value = item.fields.get(key.key)

        if extraction is None or not extraction.has_name():
            message = (
                extraction.error
                if extraction is not None and extraction.error
                else "Không có kết quả handwriting."
            )
            if current is not None:
                current.notes = f"{extraction.provider or 'handwriting'}: {message}"
                if not local_value:
                    current.needs_review = True
                item.field_meta[key.key] = current
            elif not local_value:
                item.field_meta[key.key] = FieldMeta(
                    source_label=key.image_label,
                    needs_review=True,
                    error="Không đọc được họ tên (local + handwriting).",
                )
            return

        provider_name = _clean_model_name(extraction.name)
        if not _looks_like_name(provider_name):
            if current is not None:
                current.notes = (
                    f"{extraction.provider}: tên không hợp lệ {extraction.name!r}"
                )
                current.needs_review = True
                item.field_meta[key.key] = current
            return

        similarity = _name_similarity(local_value or "", provider_name)
        local_plausible = _local_name_is_plausible(local_value)
        if extraction.provider == "gemini":
            min_confidence = self.config.handwriting.gemini.min_confidence
        else:
            min_confidence = self.config.handwriting.min_confidence
        min_similarity = self.config.handwriting.min_similarity

        # Provider confidence is the primary gate.  Similarity with the local
        # OCR is only a warning: local handwriting recognition is unreliable, so
        # a low score must not force a human review of an otherwise confident
        # provider result.  The local Ollama model is never trusted for
        # auto-submit because it can echo prompt examples as its "reading".
        needs_review = (
            extraction.confidence < min_confidence
            or extraction.provider not in _AUTO_NAME_SOURCES
        )
        notes = extraction.notes
        if local_plausible and similarity < min_similarity:
            notes = (
                (notes + " " if notes else "")
                + "Local và provider khác nhau; ưu tiên kết quả provider."
            )
        elif local_value and not local_plausible:
            notes = (
                (notes + " " if notes else "")
                + "Local OCR không đủ tin cậy để đối chiếu; dùng kết quả provider."
            )

        item.fields[key.key] = provider_name
        item.field_meta[key.key] = FieldMeta(
            confidence=extraction.confidence,
            source_label=key.image_label,
            raw_text=extraction.raw_text or provider_name,
            needs_review=needs_review,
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
            # Local OCR wins for the phone.  Only note a disagreement so the
            # audit log shows what the provider saw.
            if canonical_phone(local_value) != provider_phone and meta is not None:
                note = (
                    f"{extraction.provider} đọc SĐT {provider_phone}; "
                    "giữ kết quả local."
                )
                meta.notes = f"{meta.notes} {note}".strip()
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
            notes=(
                (extraction.notes + " " if extraction.notes else "")
                + "SĐT lấy từ handwriting provider vì local không đọc được."
            ).strip(),
        )

    def _finalize_item(self, item: ItemResult) -> None:
        if item.status == ItemStatus.ERROR.value:
            return
        item.status = ItemStatus.PARSED.value
        threshold = self.config.runtime.confidence_threshold
        handwriting_confidence = self.config.handwriting.min_confidence
        for key in self.config.keys:
            if not key.enabled:
                continue
            value = item.fields.get(key.key)
            meta = item.field_meta.get(key.key)
            if meta is None:
                continue
            if value and meta.confidence < threshold:
                value_type = (key.parse.value_type or "").lower()
                effective = threshold
                if value_type == "phone" and is_valid_phone(value):
                    effective = min(threshold, 0.60)
                if meta.confidence < effective:
                    meta.needs_review = True
            if key.required and not value:
                meta.needs_review = True
            if meta.source in _EXTERNAL_SOURCES and value:
                gate = (
                    self.config.handwriting.gemini.min_confidence
                    if meta.source == "gemini"
                    else handwriting_confidence
                )
                if meta.confidence < gate:
                    meta.needs_review = True
            value_type = (key.parse.value_type or "").lower()
            if (
                (value_type == "name" or meta.source in _EXTERNAL_SOURCES)
                and meta.source not in _AUTO_HANDWRITING_SOURCES
                and value
            ):
                # Handwritten outputs from local OCR/Ollama are unreliable:
                # always require a human unless a trusted cloud provider
                # passed its confidence gate.
                meta.needs_review = True
                meta.needs_review = True
        confidences = [
            meta.confidence
            for meta in item.field_meta.values()
            if meta.confidence > 0
        ]
        item.confidence = sum(confidences) / len(confidences) if confidences else 0.0
