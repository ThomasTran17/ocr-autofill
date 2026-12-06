"""Browser-side helpers: locators, filling, submit and the element picker."""

from __future__ import annotations

import re
import time
import unicodedata
from typing import Any

from shared.models import InputTarget, SubmitTarget, apply_value_aliases


def resolve_group_locator(page, target: InputTarget | SubmitTarget):
    selector = (target.selector or "").strip()
    xpath = (target.xpath or "").strip()
    if selector:
        return page.locator(selector)
    if xpath:
        return page.locator(f"xpath={xpath}")
    raise ValueError("Chưa cấu hình selector/xpath cho phần tử.")


def resolve_locator(page, target: InputTarget | SubmitTarget):
    return resolve_group_locator(page, target).first


def _normalize_option(text: str) -> str:
    text = text.replace("đ", "d").replace("Đ", "D")
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_text = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9]+", " ", ascii_text.lower()).strip()


def _split_multi_values(value: Any) -> list[str]:
    if isinstance(value, (list, tuple, set)):
        return [str(v).strip() for v in value if str(v).strip()]
    text = str(value or "").strip()
    if not text:
        return []
    return [part.strip() for part in re.split(r"[,;\n|]+", text) if part.strip()]


def _element_candidates(el) -> list[str]:
    try:
        raw = el.evaluate(
            """el => {
                const lbl = (el.id && document.querySelector('label[for="' + el.id + '"]')) || el.closest('label');
                return [el.value || '', lbl ? lbl.textContent : ''];
            }"""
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
    """Return 2 for exact normalized match, 1 for contains match, 0 for no match."""
    token_norm = _normalize_option(token)
    if not token_norm:
        return 0
    best = 0
    for cand in candidates:
        cand_norm = _normalize_option(cand)
        if not cand_norm:
            continue
        if token_norm == cand_norm:
            return 2
        if len(token_norm) >= 2 and (token_norm in cand_norm or cand_norm in token_norm):
            best = max(best, 1)
    return best


def _detect_input_type(locator_first, configured_type: str) -> str:
    cfg = (configured_type or "auto").strip().lower()
    if cfg in {"text", "checkbox", "radio", "select", "file"}:
        return cfg
    try:
        info = locator_first.evaluate(
            "el => ({tag: el.tagName.toLowerCase(), type: (el.getAttribute('type') || '').toLowerCase()})"
        )
        if isinstance(info, dict):
            tag = str(info.get("tag") or "").lower()
            el_type = str(info.get("type") or "").lower()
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
    if count == 1 and tokens and len(tokens) == 1:
        low = tokens[0].lower()
        item = group_locator.nth(0)
        if low in {"true", "1", "yes", "co", "có", "on", "checked"}:
            item.set_checked(True, timeout=5000)
            return
        if low in {"false", "0", "no", "khong", "không", "off", "unchecked"}:
            item.set_checked(False, timeout=5000)
            return

    for idx in range(count):
        item = group_locator.nth(idx)
        cands = _element_candidates(item)
        matched = any(_match_score(tok, cands) > 0 for tok in tokens)
        if matched:
            item.set_checked(True, timeout=5000)
        elif fill_empty or count > 1:
            item.set_checked(False, timeout=5000)


def _fill_radio_group(group_locator, value: Any, fill_empty: bool) -> None:
    text = str(value or "").strip()
    count = group_locator.count()
    if count == 0:
        raise ValueError("không tìm thấy nút radio")
    if not text:
        if fill_empty:
            return
        return
    best_idx = -1
    best_score = 0
    for idx in range(count):
        item = group_locator.nth(idx)
        score = _match_score(text, _element_candidates(item))
        if score > best_score:
            best_score = score
            best_idx = idx
            if score == 2:
                break
    if best_idx < 0:
        raise ValueError(f"không khớp lựa chọn radio cho giá trị {text!r}")
    group_locator.nth(best_idx).check(timeout=5000)


def _fill_select(locator, value: Any, fill_empty: bool) -> None:
    text = str(value or "").strip()
    if not text:
        if fill_empty:
            locator.select_option(index=0, timeout=5000)
        return
    try:
        options = locator.evaluate(
            "el => Array.from(el.options || []).map(o => ({value: o.value || '', label: o.textContent || ''}))"
        )
    except Exception:  # noqa: BLE001
        options = None
    if isinstance(options, list) and options:
        best_val = None
        best_score = 0
        for opt in options:
            cands = [str(opt.get("value") or ""), str(opt.get("label") or "")]
            score = _match_score(text, cands)
            if score > best_score:
                best_score = score
                best_val = str(opt.get("value") or "")
                if score == 2:
                    break
        if best_val is not None:
            locator.select_option(value=best_val, timeout=5000)
            return
    locator.select_option(label=text, timeout=5000)


_TRANSIENT_DOM_ERRORS = (
    "not attached to the dom",
    "cannot find context",
    "execution context was destroyed",
    "frame was detached",
)


def _is_transient_dom_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return any(marker in text for marker in _TRANSIENT_DOM_ERRORS)


def _wait_page_ready(page, timeout_ms: int = 3000) -> None:
    try:
        page.wait_for_load_state("domcontentloaded", timeout=timeout_ms)
    except Exception:  # noqa: BLE001 - mock/closed pages may not support load state
        pass


def fill_fields(
    page,
    values: dict[str, Any],
    keys,
    *,
    fill_empty: bool = False,
) -> tuple[int, list[str]]:
    filled = 0
    errors: list[str] = []
    for key in keys:
        if not key.enabled:
            continue
        if key.key not in values:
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
                wait_state = "attached" if configured == "file" else "visible"
                locator.wait_for(state=wait_state, timeout=5000)
                kind = _detect_input_type(locator, configured)
                aliases = getattr(getattr(key, "parse", None), "value_aliases", None) or {}
                if kind == "file":
                    file_locator = locator
                    try:
                        resolved_id = locator.evaluate(
                            """el => {
                                if (el.tagName && el.tagName.toLowerCase() === 'input' && (el.type || '').toLowerCase() === 'file') return '';
                                const lbl = el.closest('label');
                                if (!lbl) return '';
                                const forId = lbl.getAttribute('for');
                                if (forId) return '#' + CSS.escape(forId);
                                const inner = lbl.querySelector('input[type="file"]');
                                if (inner && inner.id) return '#' + CSS.escape(inner.id);
                                return '';
                            }"""
                        )
                        if resolved_id:
                            file_locator = page.locator(resolved_id).first
                    except Exception:  # noqa: BLE001
                        pass
                    file_val = str(value or "").strip()
                    if file_val:
                        file_locator.set_input_files(file_val, timeout=5000)
                    elif fill_empty:
                        file_locator.set_input_files([], timeout=5000)
                elif kind == "checkbox":
                    mapped = apply_value_aliases(value, aliases, multi=True) if aliases else value
                    _fill_checkbox_group(group_locator, mapped, fill_empty)
                elif kind == "radio":
                    mapped = apply_value_aliases(value, aliases, multi=False) if aliases else value
                    _fill_radio_group(group_locator, mapped, fill_empty)
                elif kind == "select":
                    locator.scroll_into_view_if_needed(timeout=3000)
                    mapped = apply_value_aliases(value, aliases, multi=False) if aliases else value
                    _fill_select(locator, mapped, fill_empty)
                else:
                    locator.scroll_into_view_if_needed(timeout=3000)
                    locator.fill(str(value), timeout=5000)
                filled += 1
                last_exc = None
                break
            except Exception as exc:  # noqa: BLE001 - report per-field errors
                last_exc = exc
                if attempt < 2 and _is_transient_dom_error(exc):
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
    """Read the sandbox demo's submission counter when the page exposes it.

    ``studentsData`` is declared with ``const`` inside a classic script, so it
    lives in the global lexical scope rather than on ``window``. Referencing it
    directly by name works; ``window.studentsData`` does not.
    """

    try:
        value = page.evaluate(
            "() => (typeof studentsData !== 'undefined' ? studentsData.length : null)"
        )
    except Exception:  # noqa: BLE001 - generic pages do not expose this helper
        return None
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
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
        if after > before:
            return True, f"submit thành công (bản ghi {before} -> {after})"
        return False, f"không thấy bản ghi mới (vẫn là {after})"
    return True, "đã click submit (không xác minh được dữ liệu trang)"


PICKER_SCRIPT = r"""() => {
  if (window.__ocraPicker && window.__ocraPicker.cleanup) {
    try { window.__ocraPicker.cleanup(); } catch (e) {}
  }

  const cssEscape = (value) => {
    if (window.CSS && CSS.escape) return CSS.escape(value);
    return String(value).replace(/[^a-zA-Z0-9_-]/g, (ch) => '\\' + ch);
  };

  const getSelector = (el) => {
    if (!el || el.nodeType !== 1) return '';
    if (el.id) return '#' + cssEscape(el.id);
    const tag = el.tagName.toLowerCase();
    const name = el.getAttribute('name');
    const type = (el.getAttribute('type') || '').toLowerCase();
    if (name) {
      const same = document.querySelectorAll(tag + '[name="' + cssEscape(name) + '"]');
      if (same.length === 1 || (tag === 'input' && (type === 'checkbox' || type === 'radio'))) {
        return tag + '[name="' + cssEscape(name) + '"]';
      }
    }
    const path = [];
    let current = el;
    while (current && current.nodeType === 1 && current !== document.body) {
      let part = current.tagName.toLowerCase();
      if (current.id) {
        path.unshift('#' + cssEscape(current.id));
        break;
      }
      const parent = current.parentElement;
      if (parent) {
        const siblings = Array.from(parent.children).filter(
          (child) => child.tagName === current.tagName
        );
        if (siblings.length > 1) {
          part += ':nth-of-type(' + (siblings.indexOf(current) + 1) + ')';
        }
      }
      path.unshift(part);
      current = current.parentElement;
    }
    return path.join(' > ');
  };

  const getXPath = (el) => {
    if (!el || el.nodeType !== 1) return '';
    if (el.id) return '//*[@id="' + el.id + '"]';
    const path = [];
    let current = el;
    while (current && current.nodeType === 1) {
      let index = 1;
      let sibling = current.previousElementSibling;
      while (sibling) {
        if (sibling.tagName === current.tagName) index += 1;
        sibling = sibling.previousElementSibling;
      }
      path.unshift(current.tagName.toLowerCase() + '[' + index + ']');
      current = current.parentElement;
    }
    return '/' + path.join('/');
  };

  const state = { picked: null, cleanup: null, previous: null, previousOutline: '' };
  const highlight = (el) => {
    if (!el || el.nodeType !== 1) return;
    if (state.previous === el) return;
    if (state.previous) state.previous.style.outline = state.previousOutline;
    state.previous = el;
    state.previousOutline = el.style.outline || '';
    el.style.outline = '3px solid #ff3b30';
  };

  const resolvePickedElement = (rawTarget) => {
    const direct = rawTarget.closest('input, textarea, select, button, a');
    if (direct) return direct;
    const lbl = rawTarget.closest('label');
    if (lbl) {
      const forId = lbl.getAttribute('for');
      if (forId) {
        const target = document.getElementById(forId);
        if (target) return target;
      }
      const inner = lbl.querySelector('input, select, textarea');
      if (inner) return inner;
    }
    return rawTarget;
  };

  const extractOptions = (el) => {
    const tag = el.tagName.toLowerCase();
    const type = (el.getAttribute('type') || '').toLowerCase();
    const seen = new Set();
    const options = [];
    const addOpt = (raw) => {
      const text = String(raw || '').replace(/\s+/g, ' ').trim();
      if (text && !seen.has(text)) {
        seen.add(text);
        options.push(text);
      }
    };
    if (tag === 'select') {
      Array.from(el.options || []).forEach((o) => {
        if (o.value || !o.disabled) addOpt(o.textContent || o.value);
      });
      return options;
    }
    if (tag === 'input' && (type === 'checkbox' || type === 'radio')) {
      const name = el.getAttribute('name');
      const scope = el.form || document;
      const items = name
        ? scope.querySelectorAll('input[name="' + cssEscape(name) + '"]')
        : [el];
      items.forEach((item) => {
        const lbl =
          (item.id && document.querySelector('label[for="' + cssEscape(item.id) + '"]')) ||
          item.closest('label');
        addOpt((lbl ? lbl.textContent : '') || item.value);
      });
    }
    return options;
  };

  const onMouseOver = (event) => {
    const el = resolvePickedElement(event.target);
    highlight(el);
  };

  const onClick = (event) => {
    event.preventDefault();
    event.stopPropagation();
    const el = resolvePickedElement(event.target);
    const labelEl =
      (el.id && document.querySelector('label[for="' + el.id + '"]')) ||
      el.closest('label');
    state.picked = {
      selector: getSelector(el),
      xpath: getXPath(el),
      tag: el.tagName.toLowerCase(),
      type: el.getAttribute('type') || '',
      id: el.id || '',
      name: el.getAttribute('name') || '',
      placeholder: el.getAttribute('placeholder') || '',
      label_text: labelEl ? labelEl.textContent.trim() : '',
      options: extractOptions(el)
    };
    state.cleanup();
  };

  state.cleanup = () => {
    document.removeEventListener('click', onClick, true);
    document.removeEventListener('mouseover', onMouseOver, true);
    if (state.previous) state.previous.style.outline = state.previousOutline;
    state.previous = null;
    state.previousOutline = '';
  };

  document.addEventListener('click', onClick, true);
  document.addEventListener('mouseover', onMouseOver, true);
  window.__ocraPicker = state;
  return true;
}"""


def start_picker(page) -> None:
    page.evaluate(PICKER_SCRIPT)


def cancel_picker(page) -> None:
    try:
        page.evaluate(
            "() => { if (window.__ocraPicker && window.__ocraPicker.cleanup) "
            "window.__ocraPicker.cleanup(); }"
        )
    except Exception:  # noqa: BLE001 - page may already be closed
        pass


def wait_for_pick(
    page,
    timeout_seconds: int = 180,
    stop_event=None,
) -> dict[str, Any] | None:
    deadline = time.monotonic() + max(1, timeout_seconds)
    while time.monotonic() < deadline:
        if stop_event is not None and stop_event.is_set():
            return None
        try:
            picked = page.evaluate(
                "() => window.__ocraPicker ? window.__ocraPicker.picked : null"
            )
        except Exception:  # noqa: BLE001 - page may navigate/close
            return None
        if picked:
            return dict(picked)
        page.wait_for_timeout(200)
    return None
