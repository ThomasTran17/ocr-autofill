"""Turn OCR blocks into structured field values.

Strategy:
1. Locate the block that contains the configured ``image_label`` (exact match
   first, then a fuzzy fallback for handwritten labels).
2. Collect candidates from the merged label+value block, the field ROI and the
   already-recognised global blocks.
3. Re-OCR a small region with a couple of enhancement variants.
4. Pick the best *valid* candidate (phone validation / name plausibility), then
   apply the configured post-processing.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher

import numpy as np

from parser.ocr_engine import OcrBlock, OcrEngine, OcrResult
from parser.postprocess import (
    apply_postprocess,
    canonical_phone,
    is_valid_phone,
)
from parser.preprocess import prepare_region_variants
from shared.models import FieldMeta, KeyConfig

_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_FUZZY_LABEL_THRESHOLD = 0.65

_SOURCE_PRIORITY = {
    "merged": 4,
    "roi": 3,
    "global_below": 2,
    "global_right": 1,
    "global": 1,
}


def strip_diacritics(text: str) -> str:
    decomposed = unicodedata.normalize("NFD", text)
    without_marks = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return without_marks.replace("đ", "d").replace("Đ", "D")


def normalize_match(text: str) -> str:
    return _NON_ALNUM.sub("", strip_diacritics(text).lower())


def _normalize_with_indices(text: str) -> tuple[str, list[int]]:
    """Normalize for matching while keeping a map back to raw char indices."""

    chars: list[str] = []
    indices: list[int] = []
    for index, char in enumerate(text):
        simplified = strip_diacritics(char).lower()
        for candidate in simplified:
            if candidate.isalnum():
                chars.append(candidate)
                indices.append(index)
    return "".join(chars), indices


def _fuzzy_label_position(text: str, image_label: str) -> tuple[float, int]:
    """Return (similarity, end index in normalized text) for the best window."""

    target = normalize_match(image_label)
    normalized, _indices = _normalize_with_indices(text)
    if not target or not normalized:
        return 0.0, -1

    best_score = 0.0
    best_end = -1
    max_length = min(len(normalized), len(target) + 4)
    for length in range(len(target), max_length + 1):
        for start in range(0, len(normalized) - length + 1):
            score = SequenceMatcher(
                None, target, normalized[start : start + length]
            ).ratio()
            if score > best_score:
                best_score = score
                best_end = start + length
    return best_score, best_end


def label_remainder(text: str, image_label: str) -> str:
    """Return the text that follows the label inside a merged OCR block."""

    target = normalize_match(image_label)
    if not target:
        return ""
    normalized, indices = _normalize_with_indices(text)
    position = normalized.find(target)
    if position < 0:
        return ""
    end = position + len(target)
    if end >= len(indices):
        return ""
    raw_start = indices[end - 1] + 1
    return text[raw_start:].strip(" .,:;-–—_")


_DIGIT_CONFUSIONS: dict[str, set[str]] = {
    "0": {"0", "o"},
    "1": {"1", "l", "i", "|", "!"},
    "2": {"2", "z"},
    "3": {"3"},
    "4": {"4"},
    "5": {"5", "s"},
    "6": {"6", "g"},
    "7": {"7"},
    "8": {"8", "b"},
    "9": {"9"},
}


@dataclass
class FieldCandidate:
    text: str
    confidence: float
    source: str = "global"


def _section_y_bounds(
    blocks: list[OcrBlock], section_num: str | None
) -> tuple[float | None, float | None]:
    """Return conservative (min_y, max_y) bounds inferred from neighboring sections."""
    if not section_num or not section_num.isdigit():
        return None, None
    sec_int = int(section_num)
    min_y: float | None = None
    max_y: float | None = None
    for block in blocks:
        m = re.match(r"^\s*(\d+)\s*[.)\-:]\s*(.+)$", block.text or "")
        if not m:
            continue
        other_int = int(m.group(1))
        if other_int == sec_int or other_int > 20:
            continue
        mid_y = (block.box[1] + block.box[3]) / 2.0
        pad = max(45.0, block.height * 0.8)
        if other_int < sec_int:
            bound = mid_y - pad
            min_y = bound if min_y is None else max(min_y, bound)
        elif other_int > sec_int:
            bound = mid_y + pad
            max_y = bound if max_y is None else min(max_y, bound)
    return min_y, max_y


def find_label_block(blocks: list[OcrBlock], image_label: str) -> OcrBlock | None:
    target = normalize_match(image_label)
    if not target:
        return None

    numbered_match = re.match(r"^\s*(\d+)\s*[.)\-:]\s*(.+)$", image_label or "")
    section_num = numbered_match.group(1) if numbered_match else None
    label_raw = numbered_match.group(2) if numbered_match else image_label
    allowed_prefixes = _DIGIT_CONFUSIONS.get(section_num or "", {section_num or ""})
    min_y, max_y = _section_y_bounds(blocks, section_num)

    best: OcrBlock | None = None
    best_score = float("-inf")
    for block in blocks:
        normalized = normalize_match(block.text)
        if target not in normalized:
            continue
        position = normalized.find(target)
        coverage = len(target) / max(1, len(normalized))
        score = coverage + min(block.confidence, 1.0) * 0.2
        if position <= 2:
            score += 0.15
        if re.match(r"^\s*\d+\s*[.)\-:]", block.text or "") and position <= 4:
            score += 0.35
        if score > best_score:
            best_score = score
            best = block
    if best is not None:
        return best

    # Handwritten/numbered labels are often recognised as a garbled version of
    # the printed text ("Ho a e", "2.rRuoNe", "3.Io").  When image_label
    # specifies a section number (e.g. "1.Họ và tên", "2.TRƯỜNG"), reject
    # blocks starting with a different section digit ("7.") or outside
    # neighboring section y-bounds, and allow a missing/confused prefix on row 1.
    for block in blocks:
        mid_y = (block.box[1] + block.box[3]) / 2.0
        if min_y is not None and mid_y < min_y:
            continue
        if max_y is not None and mid_y > max_y:
            continue
        block_num_match = re.match(
            r"^\s*([0-9a-zA-Z|!])\s*[.)\-:]\s*(.*)$", block.text or ""
        )
        if section_num and block_num_match:
            prefix_char = block_num_match.group(1)
            prefix_low = prefix_char.lower()
            if prefix_char.isdigit() and prefix_char != section_num:
                continue
            if prefix_low in allowed_prefixes:
                after_num = block_num_match.group(2)
                label_window = after_num[: max(len(label_raw) * 2 + 4, 12)]
                score, _end = _fuzzy_label_position(label_window, label_raw)
                if prefix_char == section_num or score >= 0.50:
                    bonus = 0.75 if prefix_char == section_num else 0.35
                    total = score + bonus + min(block.confidence, 1.0) * 0.2
                    if total > best_score:
                        best_score = total
                        best = block
                continue
        text_for_fuzzy = (
            (block.text or "")[: max(len(label_raw) * 2 + 6, 18)]
            if section_num
            else block.text
        )
        score, _end = _fuzzy_label_position(text_for_fuzzy, label_raw)
        if score < _FUZZY_LABEL_THRESHOLD:
            continue
        score += min(block.confidence, 1.0) * 0.2
        if score > best_score:
            best_score = score
            best = block
    return best


def _is_label_like(text: str, labels: list[str]) -> bool:
    normalized = normalize_match(text)
    if len(normalized) < 2:
        return True
    for label in labels:
        label_norm = normalize_match(label)
        if not label_norm:
            continue
        if normalized == label_norm:
            return True
        # A short fragment of the label ("TEN", "SDT") should not be a value.
        if len(normalized) <= 6 and normalized in label_norm:
            return True
    return False


_NAME_STOPWORDS = (
    "thongtin",
    "hocbong",
    "hoctap",
    "caodang",
    "taydo",
    "dangky",
    "nhucau",
    "nguyenvong",
    "truong",
    "nganhhoc",
    "tuyensinh",
    "phuhuynh",
)


def _looks_like_name(value: str) -> bool:
    if not value or len(value) > 80:
        return False
    letters = sum(1 for char in value if char.isalpha())
    if letters < 4:
        return False
    if any(char.isdigit() for char in value):
        return False
    normalized = normalize_match(value)
    if any(word in normalized for word in _NAME_STOPWORDS):
        return False
    tokens = [token for token in re.split(r"[\s.,;:/\-–—_]+", value) if token]
    alpha_tokens = [token for token in tokens if any(char.isalpha() for char in token)]
    return len(alpha_tokens) >= 2


def _right_roi(
    label: OcrBlock,
    image_shape: tuple[int, ...],
    image_label: str,
    merged: bool | None = None,
) -> tuple[float, float, float, float]:
    height, width = image_shape[:2]
    x0, y0, x1, y1 = label.box
    if merged is None:
        block_norm = normalize_match(label.text)
        label_norm = normalize_match(image_label)
        # The OCR engine often merges the printed label and the handwritten
        # value into one block; in that case the value starts inside the block.
        merged = len(block_norm) - len(label_norm) >= 3
    start_x = x0 + (x1 - x0) * 0.55 if merged else x1
    return (
        start_x,
        y0 - label.height * 0.25,
        float(width),
        y1 + label.height * 0.25,
    )


def _below_roi(label: OcrBlock, image_shape: tuple[int, ...]) -> tuple[float, float, float, float]:
    height, width = image_shape[:2]
    x0, y0, x1, y1 = label.box
    return (
        x0 - label.width * 0.1,
        y1 + label.height * 0.05,
        # Keep the region narrow enough to avoid the neighbouring field on the
        # same line (the sample form has "SĐT phụ huynh" right next to it).
        min(float(width), x1 + label.width * 1.2),
        y1 + label.height * 3.0,
    )


def _collect_candidates(
    image: np.ndarray,
    ocr: OcrEngine,
    box: tuple[float, float, float, float],
    labels: list[str],
    source: str,
    variants: int = 2,
    join_all: bool = False,
) -> list[FieldCandidate]:
    candidates: list[FieldCandidate] = []
    for region in prepare_region_variants(image, box, variants=variants):
        if region.size == 0:
            continue

        result = ocr.recognize(region, text_score=0.15)
        blocks = [
            block
            for block in result.blocks
            if not _is_label_like(block.text, labels)
        ]
        if not blocks:
            continue

        blocks.sort(key=lambda block: (block.box[0], block.box[1]))
        # Keep each block separately: for a phone number one of them is usually
        # a valid number while a merged line contains the label as well.
        # NOTE: do not strip a leading "number" here.  A phone ROI often splits
        # "0912345678" into "09", "12", "345678"; stripping the first item as an
        # ordinal would corrupt the number.
        for block in blocks:
            text = block.text.strip(" .,:;-–—_")
            if text:
                candidates.append(
                    FieldCandidate(text=text, confidence=block.confidence, source=source)
                )

        best_confidence = max(block.confidence for block in blocks)
        if join_all:
            # Phone ROI: keep every fragment.  OCR often gives the leading "09"
            # a much lower score than the rest of the number, and dropping it
            # turns a valid 10-digit number into an invalid 8-digit one.
            kept = blocks
        else:
            kept = [
                block
                for block in blocks
                if block.confidence >= best_confidence - 0.35
            ]
        text = " ".join(block.text for block in kept).strip(" .,:;-–—_")
        if text:
            candidates.append(
                FieldCandidate(text=text, confidence=best_confidence, source=source)
            )
    return candidates


def _global_right_candidates(
    label: OcrBlock,
    blocks: list[OcrBlock],
    labels: list[str],
) -> list[FieldCandidate]:
    x0, y0, x1, y1 = label.box
    tolerance = label.height * 0.4
    candidates: list[OcrBlock] = []
    for block in blocks:
        if block is label:
            continue
        if block.box[0] < x1:
            continue
        if block.box[3] < y0 - tolerance or block.box[1] > y1 + tolerance:
            continue
        if _is_label_like(block.text, labels):
            continue
        candidates.append(block)
    if not candidates:
        return []
    candidates.sort(key=lambda block: block.box[0])
    text = " ".join(block.text for block in candidates).strip()
    confidence = max(block.confidence for block in candidates)
    return [FieldCandidate(text=text, confidence=confidence, source="global_right")]


def _global_below_candidates(
    label: OcrBlock,
    blocks: list[OcrBlock],
    labels: list[str],
) -> list[FieldCandidate]:
    x0, y0, x1, y1 = label.box
    max_x = x1 + label.width * 1.2
    min_y = y1 - label.height * 0.05
    max_y = y1 + label.height * 3.0
    candidates: list[FieldCandidate] = []
    for block in blocks:
        if block is label:
            continue
        center_x = (block.box[0] + block.box[2]) / 2
        center_y = (block.box[1] + block.box[3]) / 2
        if center_x < x0 - label.width * 0.2 or center_x > max_x:
            continue
        if center_y < min_y or center_y > max_y:
            continue
        if _is_label_like(block.text, labels):
            continue
        candidates.append(
            FieldCandidate(text=block.text, confidence=block.confidence, source="global_below")
        )
    return candidates


def _score_candidate(
    candidate: FieldCandidate, value: str, key: KeyConfig
) -> tuple[int, int, float]:
    """Rank candidates by validity first, then by where they came from."""

    priority = _SOURCE_PRIORITY.get(candidate.source, 0)
    value_type = (key.parse.value_type or "").strip().lower()
    if value_type == "phone":
        valid = 1 if is_valid_phone(value) else 0
        # Invalid candidates must never outrank a valid number, regardless of
        # their OCR confidence (e.g. "6.NHU CAU HOC TAP" has 0.85).
        return (valid * 2, priority, candidate.confidence)
    if value_type == "name":
        return (1 if _looks_like_name(value) else 0, priority, candidate.confidence)
    return (0, priority, candidate.confidence)


def extract_field(
    image: np.ndarray,
    ocr_result: OcrResult,
    ocr: OcrEngine,
    key: KeyConfig,
    all_labels: list[str],
) -> tuple[str | None, FieldMeta]:
    label_block = find_label_block(ocr_result.blocks, key.image_label)
    if label_block is None:
        return None, FieldMeta(
            source_label=key.image_label,
            error=f"Không tìm thấy nhãn '{key.image_label}' trong ảnh.",
            needs_review=True,
        )

    candidates: list[FieldCandidate] = []

    # Fast path: the OCR engine merged the printed label and the value into one
    # block. The remainder after the label is the most reliable value source.
    remainder = label_remainder(label_block.text, key.image_label)
    if len(normalize_match(remainder)) >= 2 and not _is_label_like(remainder, all_labels):
        candidates.append(
            FieldCandidate(text=remainder, confidence=label_block.confidence, source="merged")
        )

    positions = [key.parse.value_position]
    if key.parse.value_position == "right_or_below":
        positions = ["right", "below"]

    exact_label = normalize_match(key.image_label) in normalize_match(label_block.text)
    value_type = (key.parse.value_type or "").lower()
    variants = 2 if value_type in {"phone", "name"} else 1

    # Optional explicit ROI (relative 0..1).  For handwritten names the printed
    # label is often unreadable, so a configured band is more reliable than
    # anchoring on the label block.
    if value_type == "name" and len(key.parse.roi) == 4:
        height, width = image.shape[:2]
        roi_box = (
            key.parse.roi[0] * width,
            key.parse.roi[1] * height,
            key.parse.roi[2] * width,
            key.parse.roi[3] * height,
        )
        candidates.extend(
            _collect_candidates(
                image, ocr, roi_box, all_labels, source="roi", variants=variants
            )
        )

    for position in positions:
        if position == "right":
            box = _right_roi(label_block, image.shape, key.image_label, merged=None if exact_label else True)
            candidates.extend(
                _collect_candidates(
                    image,
                    ocr,
                    box,
                    all_labels,
                    source="roi",
                    variants=variants,
                    join_all=value_type == "phone",
                )
            )
            candidates.extend(
                _global_right_candidates(label_block, ocr_result.blocks, all_labels)
            )
        elif position == "below":
            box = _below_roi(label_block, image.shape)
            candidates.extend(
                _collect_candidates(
                    image,
                    ocr,
                    box,
                    all_labels,
                    source="roi",
                    variants=variants,
                    join_all=value_type == "phone",
                )
            )
            candidates.extend(
                _global_below_candidates(label_block, ocr_result.blocks, all_labels)
            )

    if not candidates:
        candidates = _global_right_candidates(label_block, ocr_result.blocks, all_labels)

    scored: list[tuple[tuple[int, int, float], str, FieldCandidate]] = []
    seen: dict[str, tuple[tuple[int, int, float], str, FieldCandidate]] = {}
    for candidate in candidates:
        value = apply_postprocess(candidate.text, key.parse.postprocess)
        if not value:
            continue
        if (key.parse.value_type or "").lower() == "phone":
            canonical = canonical_phone(value)
            if canonical is not None:
                value = canonical
        score = _score_candidate(candidate, value, key)
        normalized = normalize_match(value)
        previous = seen.get(normalized)
        if previous is None or score > previous[0]:
            entry = (score, value, candidate)
            seen[normalized] = entry
            scored.append(entry)

    if not scored:
        return None, FieldMeta(
            source_label=key.image_label,
            confidence=label_block.confidence,
            needs_review=True,
            error="Không đọc được giá trị của trường.",
        )

    best_score, value, best = max(scored, key=lambda item: item[0])
    valid = not (
        (key.parse.value_type or "").lower() == "phone"
        and not is_valid_phone(value)
    )

    if not valid:
        return None, FieldMeta(
            source_label=key.image_label,
            confidence=best.confidence,
            raw_text=best.text,
            needs_review=True,
            error="Không đọc được số điện thoại hợp lệ (cần 9–11 chữ số).",
        )

    return value, FieldMeta(
        confidence=best.confidence,
        source_label=key.image_label,
        raw_text=best.text,
        needs_review=False,
    )


def extract_fields(
    image: np.ndarray,
    ocr_result: OcrResult,
    ocr: OcrEngine,
    keys: list[KeyConfig],
    confidence_threshold: float,
) -> tuple[dict[str, str | None], dict[str, FieldMeta], float]:
    enabled = [key for key in keys if key.enabled]
    labels = [key.image_label for key in enabled if key.image_label]

    fields: dict[str, str | None] = {}
    meta: dict[str, FieldMeta] = {}

    for key in enabled:
        value, field_meta = extract_field(image, ocr_result, ocr, key, labels)
        value_type = (key.parse.value_type or "").lower()
        # A phone that passes the checksum/length rules is much stronger
        # evidence than raw OCR confidence, so do not force review only because
        # the character score is slightly under the generic threshold.
        threshold = confidence_threshold
        if value_type == "phone" and is_valid_phone(value):
            threshold = min(threshold, 0.60)
        if value and field_meta.confidence < threshold:
            field_meta.needs_review = True
        if key.required and not value:
            field_meta.needs_review = True
        fields[key.key] = value
        meta[key.key] = field_meta

    confidences = [item.confidence for item in meta.values() if item.confidence > 0]
    overall = sum(confidences) / len(confidences) if confidences else 0.0
    return fields, meta, overall
