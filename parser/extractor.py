"""Turn OCR blocks into structured field values."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher

import numpy as np

from parser.ocr_engine import OcrBlock, OcrEngine, OcrResult
from parser.postprocess import apply_postprocess, canonical_phone, is_valid_phone
from parser.preprocess import prepare_region_variants
from shared.models import FieldMeta, KeyConfig, normalize_text

_SOURCE_PRIORITY = {"merged": 4, "roi": 3, "global_below": 2, "global_right": 1, "global": 1}
_DIGIT_CONFUSIONS = {"0": {"0", "o"}, "1": {"1", "l", "i", "|", "!"}, "2": {"2", "z"}, "5": {"5", "s"}, "6": {"6", "g"}, "8": {"8", "b"}}
_NAME_STOPWORDS = ("thongtin", "hocbong", "hoctap", "caodang", "taydo", "dangky", "nhucau", "nguyenvong", "truong", "nganhhoc", "tuyensinh", "phuhuynh")


def strip_diacritics(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn").replace("đ", "d").replace("Đ", "D")


def normalize_match(text: str) -> str:
    return normalize_text(text, keep_spaces=False)


def _normalize_with_indices(text: str) -> tuple[str, list[int]]:
    chars, indices = [], []
    for index, char in enumerate(text):
        for cand in strip_diacritics(char).lower():
            if cand.isalnum():
                chars.append(cand)
                indices.append(index)
    return "".join(chars), indices


def _fuzzy_label_position(text: str, image_label: str) -> tuple[float, int]:
    target, (normalized, _) = normalize_match(image_label), _normalize_with_indices(text)
    if not target or not normalized:
        return 0.0, -1
    best_score, best_end = 0.0, -1
    for length in range(len(target), min(len(normalized), len(target) + 4) + 1):
        for start in range(0, len(normalized) - length + 1):
            score = SequenceMatcher(None, target, normalized[start : start + length]).ratio()
            if score > best_score:
                best_score, best_end = score, start + length
    return best_score, best_end


def label_remainder(text: str, image_label: str) -> str:
    """Return the text that follows the label inside a merged OCR block."""
    if not (target := normalize_match(image_label)):
        return ""
    normalized, indices = _normalize_with_indices(text)
    pos = normalized.find(target)
    end = pos + len(target)
    return "" if (pos < 0 or end >= len(indices)) else text[indices[end - 1] + 1 :].strip(" .,:;-–—_")


@dataclass
class FieldCandidate:
    text: str
    confidence: float
    source: str = "global"


def _section_y_bounds(blocks: list[OcrBlock], section_num: str | None) -> tuple[float | None, float | None]:
    if not section_num or not section_num.isdigit():
        return None, None
    sec_int, min_y, max_y = int(section_num), None, None
    for block in blocks:
        m = re.match(r"^\s*(\d+)\s*[.)\-:]\s*(.+)$", block.text or "")
        if not m or (other_int := int(m.group(1))) == sec_int or other_int > 20:
            continue
        mid_y, pad = (block.box[1] + block.box[3]) / 2.0, max(45.0, block.height * 0.8)
        if other_int < sec_int:
            min_y = (mid_y - pad) if min_y is None else max(min_y, mid_y - pad)
        else:
            max_y = (mid_y + pad) if max_y is None else min(max_y, mid_y + pad)
    return min_y, max_y


def find_label_block(blocks: list[OcrBlock], image_label: str) -> OcrBlock | None:
    if not (target := normalize_match(image_label)):
        return None
    numbered = re.match(r"^\s*(\d+)\s*[.)\-:]\s*(.+)$", image_label or "")
    section_num = numbered.group(1) if numbered else None
    label_raw = numbered.group(2) if numbered else image_label
    allowed_prefixes = _DIGIT_CONFUSIONS.get(section_num or "", {section_num or ""})
    min_y, max_y = _section_y_bounds(blocks, section_num)

    best, best_score = None, float("-inf")
    for block in blocks:
        norm = normalize_match(block.text)
        if target not in norm:
            continue
        pos = norm.find(target)
        score = len(target) / max(1, len(norm)) + min(block.confidence, 1.0) * 0.2
        if pos <= 2:
            score += 0.15
        if re.match(r"^\s*\d+\s*[.)\-:]", block.text or "") and pos <= 4:
            score += 0.35
        if score > best_score:
            best_score, best = score, block
    if best is not None:
        return best

    for block in blocks:
        mid_y = (block.box[1] + block.box[3]) / 2.0
        if (min_y is not None and mid_y < min_y) or (max_y is not None and mid_y > max_y):
            continue
        if section_num and (nm := re.match(r"^\s*([0-9a-zA-Z|!])\s*[.)\-:]\s*(.*)$", block.text or "")):
            prefix = nm.group(1)
            if prefix.isdigit() and prefix != section_num:
                continue
            if prefix.lower() in allowed_prefixes:
                score, _ = _fuzzy_label_position(nm.group(2)[: max(len(label_raw) * 2 + 4, 12)], label_raw)
                if prefix == section_num or score >= 0.50:
                    total = score + (0.75 if prefix == section_num else 0.35) + min(block.confidence, 1.0) * 0.2
                    if total > best_score:
                        best_score, best = total, block
                continue
        text_for_fuzzy = (block.text or "")[: max(len(label_raw) * 2 + 6, 18)] if section_num else block.text
        score, _ = _fuzzy_label_position(text_for_fuzzy, label_raw)
        if score >= 0.65 and (total := score + min(block.confidence, 1.0) * 0.2) > best_score:
            best_score, best = total, block
    return best


def _is_label_like(text: str, labels: list[str]) -> bool:
    norm = normalize_match(text)
    return len(norm) < 2 or any((ln := normalize_match(lbl)) and (norm == ln or (len(norm) <= 6 and norm in ln)) for lbl in labels)


def _looks_like_name(value: str) -> bool:
    if not value or len(value) > 80 or sum(c.isalpha() for c in value) < 4 or any(c.isdigit() for c in value):
        return False
    norm = normalize_match(value)
    if any(w in norm for w in _NAME_STOPWORDS):
        return False
    return sum(1 for t in re.split(r"[\s.,;:/\-–—_]+", value) if t and any(c.isalpha() for c in t)) >= 2


def _roi_box(label: OcrBlock, image_shape: tuple[int, ...], pos: str, image_label: str, merged: bool | None) -> tuple[float, float, float, float]:
    _h, width = image_shape[:2]
    x0, y0, x1, y1 = label.box
    if pos == "below":
        return (x0 - label.width * 0.1, y1 + label.height * 0.05, min(float(width), x1 + label.width * 1.2), y1 + label.height * 3.0)
    if merged is None:
        merged = len(normalize_match(label.text)) - len(normalize_match(image_label)) >= 3
    return (x0 + (x1 - x0) * 0.55 if merged else x1, y0 - label.height * 0.25, float(width), y1 + label.height * 0.25)


def _collect_candidates(image: np.ndarray, ocr: OcrEngine, box: tuple[float, float, float, float], labels: list[str], source: str, variants: int = 2, join_all: bool = False) -> list[FieldCandidate]:
    candidates: list[FieldCandidate] = []
    for region in prepare_region_variants(image, box, variants=variants):
        if region.size == 0:
            continue
        blocks = sorted((b for b in ocr.recognize(region, text_score=0.15).blocks if not _is_label_like(b.text, labels)), key=lambda b: (b.box[0], b.box[1]))
        if not blocks:
            continue
        for b in blocks:
            if text := b.text.strip(" .,:;-–—_"):
                candidates.append(FieldCandidate(text=text, confidence=b.confidence, source=source))
        best_conf = max(b.confidence for b in blocks)
        kept = blocks if join_all else [b for b in blocks if b.confidence >= best_conf - 0.35]
        if joined := " ".join(b.text for b in kept).strip(" .,:;-–—_"):
            candidates.append(FieldCandidate(text=joined, confidence=best_conf, source=source))
    return candidates


def _global_candidates(label: OcrBlock, blocks: list[OcrBlock], labels: list[str], pos: str) -> list[FieldCandidate]:
    x0, y0, x1, y1 = label.box
    if pos == "right":
        tol = label.height * 0.4
        matched = sorted((b for b in blocks if b is not label and b.box[0] >= x1 and b.box[3] >= y0 - tol and b.box[1] <= y1 + tol and not _is_label_like(b.text, labels)), key=lambda b: b.box[0])
        return [FieldCandidate(" ".join(b.text for b in matched).strip(), max(b.confidence for b in matched), "global_right")] if matched else []
    max_x, min_y, max_y = x1 + label.width * 1.2, y1 - label.height * 0.05, y1 + label.height * 3.0
    return [
        FieldCandidate(b.text, b.confidence, "global_below")
        for b in blocks
        if b is not label and not _is_label_like(b.text, labels)
        and x0 - label.width * 0.2 <= (b.box[0] + b.box[2]) / 2 <= max_x and min_y <= (b.box[1] + b.box[3]) / 2 <= max_y
    ]


def _score_candidate(candidate: FieldCandidate, value: str, key: KeyConfig) -> tuple[int, int, float]:
    prio = _SOURCE_PRIORITY.get(candidate.source, 0)
    vtype = (key.parse.value_type or "").strip().lower()
    rank = (2 if is_valid_phone(value) else 0) if vtype == "phone" else ((1 if _looks_like_name(value) else 0) if vtype == "name" else 0)
    return (rank, prio, candidate.confidence)


def extract_field(image: np.ndarray, ocr_result: OcrResult, ocr: OcrEngine, key: KeyConfig, all_labels: list[str]) -> tuple[str | None, FieldMeta]:
    label_block = find_label_block(ocr_result.blocks, key.image_label)
    if label_block is None:
        return None, FieldMeta(source_label=key.image_label, error=f"Không tìm thấy nhãn '{key.image_label}' trong ảnh.", needs_review=True)

    candidates: list[FieldCandidate] = []
    remainder = label_remainder(label_block.text, key.image_label)
    if len(normalize_match(remainder)) >= 2 and not _is_label_like(remainder, all_labels):
        candidates.append(FieldCandidate(text=remainder, confidence=label_block.confidence, source="merged"))

    positions = ["right", "below"] if key.parse.value_position == "right_or_below" else [key.parse.value_position]
    exact_label = normalize_match(key.image_label) in normalize_match(label_block.text)
    vtype = (key.parse.value_type or "").lower()
    variants = 2 if vtype in {"phone", "name"} else 1

    if vtype == "name" and len(key.parse.roi) == 4:
        h, w = image.shape[:2]
        r = key.parse.roi
        candidates.extend(_collect_candidates(image, ocr, (r[0] * w, r[1] * h, r[2] * w, r[3] * h), all_labels, "roi", variants=variants))

    for pos in positions:
        if pos in {"right", "below"}:
            box = _roi_box(label_block, image.shape, pos, key.image_label, None if exact_label else True)
            candidates.extend(_collect_candidates(image, ocr, box, all_labels, "roi", variants=variants, join_all=(vtype == "phone")))
            candidates.extend(_global_candidates(label_block, ocr_result.blocks, all_labels, pos))

    if not candidates:
        candidates = _global_candidates(label_block, ocr_result.blocks, all_labels, "right")

    seen: dict[str, tuple[tuple[int, int, float], str, FieldCandidate]] = {}
    for cand in candidates:
        if not (value := apply_postprocess(cand.text, key.parse.postprocess)):
            continue
        if vtype == "phone":
            value = canonical_phone(value) or value
        score, norm = _score_candidate(cand, value, key), normalize_match(value)
        if norm not in seen or score > seen[norm][0]:
            seen[norm] = (score, value, cand)

    if not seen:
        return None, FieldMeta(source_label=key.image_label, confidence=label_block.confidence, needs_review=True, error="Không đọc được giá trị của trường.")
    _best_score, value, best = max(seen.values(), key=lambda item: item[0])
    if vtype == "phone" and not is_valid_phone(value):
        return None, FieldMeta(source_label=key.image_label, confidence=best.confidence, raw_text=best.text, needs_review=True, error="Không đọc được số điện thoại hợp lệ (cần 9–11 chữ số).")
    return value, FieldMeta(confidence=best.confidence, source_label=key.image_label, raw_text=best.text, needs_review=False)


def extract_fields(image: np.ndarray, ocr_result: OcrResult, ocr: OcrEngine, keys: list[KeyConfig], confidence_threshold: float) -> tuple[dict[str, str | None], dict[str, FieldMeta], float]:
    enabled = [k for k in keys if k.enabled]
    labels = [k.image_label for k in enabled if k.image_label]
    fields, meta = {}, {}
    for key in enabled:
        value, fm = extract_field(image, ocr_result, ocr, key, labels)
        threshold = min(confidence_threshold, 0.60) if ((key.parse.value_type or "").lower() == "phone" and is_valid_phone(value)) else confidence_threshold
        if (value and fm.confidence < threshold) or (key.required and not value):
            fm.needs_review = True
        fields[key.key], meta[key.key] = value, fm
    confs = [m.confidence for m in meta.values() if m.confidence > 0]
    return fields, meta, (sum(confs) / len(confs) if confs else 0.0)
