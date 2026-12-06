"""Browser-side helpers: locators, filling, and form submission."""

from __future__ import annotations

import re
from typing import Any

from shared.models import InputTarget, SubmitTarget, apply_value_aliases, normalize_text

_TRANSIENT_DOM_ERRORS = ("not attached to the dom", "cannot find context", "execution context was destroyed", "frame was detached")


def resolve_group_locator(page, target: InputTarget | SubmitTarget):
    if selector := (target.selector or "").strip():
        return page.locator(selector)
    if xpath := (target.xpath or "").strip():
        return page.locator(f"xpath={xpath}")
    raise ValueError("Chưa cấu hình selector/xpath cho phần tử.")


def resolve_locator(page, target: InputTarget | SubmitTarget):
    return resolve_group_locator(page, target).first


def _split_multi_values(value: Any) -> list[str]:
    if isinstance(value, (list, tuple, set)):
        return [str(v).strip() for v in value if str(v).strip()]
    text = str(value or "").strip()
    return [p.strip() for p in re.split(r"[,;\n|]+", text) if p.strip()] if text else []


def _element_candidates(el) -> list[str]:
    try:
        raw = el.evaluate(
            "el => { const lbl = (el.id && document.querySelector('label[for=\"' + el.id + '\"]')) || el.closest('label'); return [el.value || '', lbl ? lbl.textContent : '']; }"
        )
        if isinstance(raw, list):
            return [str(x or "").strip() for x in raw if str(x or "").strip()]
    except Exception:  # noqa: BLE001
        pass
    try:
        val = el.get_attribute("value") or ""
        return [str(val).strip()] if str(val).strip() else []
    except Exception:  # noqa: BLE001
        return []


def _match_score(token: str, candidates: list[str]) -> int:
    token_norm = normalize_text(token)
    if not token_norm:
        return 0
    best = 0
    for cand in candidates:
        cand_norm = normalize_text(cand)
        if not cand_norm:
            continue
        if token_norm == cand_norm:
            return 2
        if len(token_norm) >= 2 and (token_norm in cand_norm or cand_norm in token_norm):
            best = 1
    return best


def _best_match(target: str, items: list[tuple[Any, list[str]]]) -> Any | None:
    best_key, best_score = None, 0
    for key, cands in items:
        score = _match_score(target, cands)
        if score > best_score:
            best_score, best_key = score, key
            if score == 2:
                break
    return best_key


def _detect_input_type(locator_first, configured_type: str) -> str:
    cfg = (configured_type or "auto").strip().lower()
    if cfg in {"text", "checkbox", "radio", "select", "file"}:
        return cfg
    try:
        info = locator_first.evaluate("el => ({tag: el.tagName.toLowerCase(), type: (el.getAttribute('type') || '').toLowerCase()})")
        if isinstance(info, dict):
            tag, el_type = str(info.get("tag") or "").lower(), str(info.get("type") or "").lower()
            if tag == "select":
                return "select"
            if tag == "input" and el_type in {"checkbox", "radio", "file"}:
                return el_type
    except Exception:  # noqa: BLE001
        pass
    return "text"


def _fill_checkbox_group(group_locator, value: Any, fill_empty: bool) -> None:
    tokens = _split_multi_values(value)
    count = group_locator.count()
    if count == 0:
        raise ValueError("không tìm thấy ô checkbox")
    if count == 1 and len(tokens) == 1:
        low = tokens[0].lower()
        if low in {"true", "1", "yes", "co", "có", "on", "checked"}:
            group_locator.nth(0).set_checked(True, timeout=5000)
            return
        if low in {"false", "0", "no", "khong", "không", "off", "unchecked"}:
            group_locator.nth(0).set_checked(False, timeout=5000)
            return
    for idx in range(count):
        item = group_locator.nth(idx)
        cands = _element_candidates(item)
        if any(_match_score(tok, cands) > 0 for tok in tokens):
            item.set_checked(True, timeout=5000)
        elif fill_empty or count > 1:
            item.set_checked(False, timeout=5000)


def _fill_radio_group(group_locator, value: Any) -> None:
    text, count = str(value or "").strip(), group_locator.count()
    if count == 0:
        raise ValueError("không tìm thấy nút radio")
    if not text:
        return
    best_idx = _best_match(text, [(i, _element_candidates(group_locator.nth(i))) for i in range(count)])
    if best_idx is None:
        raise ValueError(f"không khớp lựa chọn radio cho giá trị {text!r}")
    group_locator.nth(best_idx).check(timeout=5000)


def _fill_select(locator, value: Any, fill_empty: bool) -> None:
    text = str(value or "").strip()
    if not text:
        if fill_empty:
            locator.select_option(index=0, timeout=5000)
        return
    try:
        options = locator.evaluate("el => Array.from(el.options || []).map(o => ({value: o.value || '', label: o.textContent || ''}))")
    except Exception:  # noqa: BLE001
        options = None
    if isinstance(options, list) and options:
        best_val = _best_match(text, [(str(o.get("value") or ""), [str(o.get("value") or ""), str(o.get("label") or "")]) for o in options])
        if best_val is not None:
            locator.select_option(value=best_val, timeout=5000)
            return
    locator.select_option(label=text, timeout=5000)


def _fill_file(page, locator, value: Any, fill_empty: bool) -> None:
    file_locator = locator
    try:
        resolved_id = locator.evaluate(
            "el => { if (el.tagName && el.tagName.toLowerCase() === 'input' && (el.type || '').toLowerCase() === 'file') return ''; const lbl = el.closest('label'); if (!lbl) return ''; const f = lbl.getAttribute('for'); if (f) return '#' + CSS.escape(f); const i = lbl.querySelector('input[type=\"file\"]'); return (i && i.id) ? '#' + CSS.escape(i.id) : ''; }"
        )
        if resolved_id:
            file_locator = page.locator(resolved_id).first
    except Exception:  # noqa: BLE001
        pass
    if file_val := str(value or "").strip():
        file_locator.set_input_files(file_val, timeout=5000)
    elif fill_empty:
        file_locator.set_input_files([], timeout=5000)


def _wait_page_ready(page, timeout_ms: int = 3000) -> None:
    try:
        page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
    except Exception:  # noqa: BLE001
        pass


def fill_fields(page, values: dict[str, Any], keys, *, fill_empty: bool = False) -> tuple[int, list[str]]:
    filled, errors = 0, []
    for key in keys:
        if not key.enabled or key.key not in values:
            continue
        value = values.get(key.key)
        if not fill_empty and (value is None or str(value).strip() == ""):
            continue
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                group_locator = resolve_group_locator(page, key.input)
                locator = group_locator.first
                configured = (getattr(key.input, "input_type", "auto") or "auto").strip().lower()
                locator.wait_for(state="attached" if configured == "file" else "visible", timeout=5000)
                kind = _detect_input_type(locator, configured)
                aliases = getattr(getattr(key, "parse", None), "value_aliases", None) or {}
                mapped = apply_value_aliases(value, aliases, multi=(kind == "checkbox")) if aliases and kind in {"checkbox", "radio", "select"} else value
                if kind == "file":
                    _fill_file(page, locator, value, fill_empty)
                elif kind == "checkbox":
                    _fill_checkbox_group(group_locator, mapped, fill_empty)
                elif kind == "radio":
                    _fill_radio_group(group_locator, mapped)
                elif kind == "select":
                    locator.scroll_into_view_if_needed(timeout=3000)
                    _fill_select(locator, mapped, fill_empty)
                else:
                    locator.scroll_into_view_if_needed(timeout=3000)
                    locator.fill(str(value), timeout=5000)
                filled, last_exc = filled + 1, None
                break
            except Exception as exc:  # noqa: BLE001
                last_exc = exc
                if attempt < 2 and any(m in str(exc).lower() for m in _TRANSIENT_DOM_ERRORS):
                    _wait_page_ready(page, timeout_ms=2000)
                    try:
                        page.wait_for_timeout(150)
                    except Exception:  # noqa: BLE001
                        pass
                    continue
                break
        if last_exc is not None:
            errors.append(f"{key.key}: {last_exc}")
    return filled, errors


def _sandbox_record_count(page) -> int | None:
    try:
        value = page.evaluate("() => (typeof studentsData !== 'undefined' ? studentsData.length : null)")
        return None if value is None else int(value)
    except Exception:  # noqa: BLE001
        return None


def submit_form(page, target: SubmitTarget, wait_ms: int = 600) -> tuple[bool, str]:
    locator = resolve_locator(page, target)
    try:
        locator.wait_for(state="visible", timeout=5000)
    except Exception:  # noqa: BLE001
        return False, "không tìm thấy nút submit"
    before = _sandbox_record_count(page)
    try:
        locator.scroll_into_view_if_needed(timeout=3000)
        locator.click(timeout=5000)
    except Exception as exc:  # noqa: BLE001
        return False, f"click submit thất bại: {exc}"
    _wait_page_ready(page, timeout_ms=2000)
    page.wait_for_timeout(wait_ms)
    after = _sandbox_record_count(page)
    if before is not None and after is not None:
        return (True, f"submit thành công (bản ghi {before} -> {after})") if after > before else (False, f"không thấy bản ghi mới (vẫn là {after})")
    return True, "đã click submit (không xác minh được dữ liệu trang)"
