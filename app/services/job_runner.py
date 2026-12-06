"""Background job that parses images and fills the target web form."""

from __future__ import annotations

import gc
import threading
import traceback
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from autofill.browser import BrowserSession
from autofill.service import AutofillService
from parser.service import ParserService, collect_images, new_job_id, utc_timestamp
from shared.constants import ItemStatus, JobState
from shared.models import AppConfig, ItemResult, JobStatus, ParseResult
from shared.paths import atomic_write_json, resolve_data_path


@dataclass
class ReviewDecision:
    approve: bool
    values: dict[str, str]


class JobRunner(QThread):
    """Runs parse -> fill -> submit/review sequentially."""

    progress = Signal(int, int)
    item_started = Signal(str)
    item_parsed = Signal(object)
    item_status_changed = Signal(str, str, str)
    waiting_review = Signal(object)
    log = Signal(str)
    job_done = Signal(object, str)
    job_failed = Signal(str)

    def __init__(self, config: AppConfig, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self._stop = threading.Event()
        self._decision_event = threading.Event()
        self._decision: ReviewDecision | None = None
        self._pending_sync_values: dict[str, str] | None = None
        self._decision_lock = threading.Lock()
        self.result = ParseResult()
        self.status = JobStatus()
        self.job_dir: Path | None = None

    def request_stop(self) -> None:
        self._stop.set()
        with self._decision_lock:
            self._decision = None
        self._decision_event.set()

    def resolve_decision(self, approve: bool, values: dict[str, str] | None = None) -> None:
        with self._decision_lock:
            self._decision = ReviewDecision(approve=approve, values=values or {})
            self._pending_sync_values = None
        self._decision_event.set()

    def request_form_sync(self, values: dict[str, str]) -> None:
        with self._decision_lock:
            self._pending_sync_values = dict(values)
        self._decision_event.set()

    def run(self) -> None:
        try:
            self._run()
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self._emit_log(f"LỖI: {exc}")
            self.job_failed.emit(str(exc))

    def _run(self) -> None:
        folder = self.config.source.image_folder.strip()
        if not folder:
            raise ValueError("Chưa chọn thư mục ảnh.")
        images = collect_images(folder, self.config.source.recursive)
        if not images:
            raise ValueError(f"Không tìm thấy ảnh nào trong: {folder}")

        job_id = new_job_id()
        self.result = ParseResult(job_id=job_id, created_at=utc_timestamp(), source_dir=folder, config_version=self.config.version)
        self.job_dir = resolve_data_path(self.config.runtime.output_dir) / job_id
        self.job_dir.mkdir(parents=True, exist_ok=True)

        total = len(images)
        self.status = JobStatus(job_id=job_id, state=JobState.RUNNING.value, total=total, message="Bắt đầu xử lý", updated_at=utc_timestamp())
        self._write_outputs()
        self.progress.emit(0, total)
        self._emit_log(f"Bắt đầu job {job_id}: {total} ảnh từ {folder}")

        parser = ParserService(self.config)
        batch_size = parser._batch_size()
        if self.config.handwriting.enabled_providers():
            g = self.config.handwriting.gemini
            self._emit_log(f"Handwriting: gemini/{g.model} ({g.image_scope}), batch {batch_size}.")
            if parser.handwriting_error:
                self._emit_log(f"Cảnh báo handwriting: {parser.handwriting_error}")
        else:
            self._emit_log("Handwriting: không bật Gemini; họ tên sẽ cần duyệt tay.")

        browser: BrowserSession | None = None
        autofill: AutofillService | None = None
        processed, stop_requested = 0, False
        has_target = bool(self.config.target.url.strip())

        try:
            for start in range(0, total, batch_size):
                if self._stop.is_set():
                    stop_requested = True
                    break
                chunk = images[start : start + batch_size]
                index_by_path = {str(p): start + i + 1 for i, p in enumerate(chunk)}

                def on_started(path: Path) -> None:
                    idx = index_by_path.get(str(path), start + 1)
                    self.item_started.emit(str(path))
                    self._set_status(idx, path, ItemStatus.PARSING.value, "Đang parse ảnh")
                    self._emit_log(f"[{idx}/{total}] Parse {path.name}")

                parsed_items = parser.parse_batch(chunk, start_index=start + 1, on_started=on_started)
                if has_target:
                    parser.release()
                    gc.collect()

                for offset, (item, image_path) in enumerate(zip(parsed_items, chunk)):
                    idx = start + offset + 1
                    self.result.items.append(item)
                    self.item_parsed.emit(item)
                    self._record_item(idx, image_path, item, "Đã parse xong", log_msg=(f"Lỗi parse {image_path.name}: {item.error}" if item.status == ItemStatus.ERROR.value else f"[{idx}/{total}] Kết quả {image_path.name}: {self._describe_fields(item)}"))

                for offset, (item, image_path) in enumerate(zip(parsed_items, chunk)):
                    idx = start + offset + 1
                    if self._stop.is_set():
                        stop_requested = True
                        break
                    if item.status == ItemStatus.ERROR.value or not has_target:
                        if item.status != ItemStatus.ERROR.value:
                            self._emit_log(f"Parse xong {image_path.name} (chưa cấu hình trang đích).")
                        processed = idx
                        self.progress.emit(processed, total)
                        continue

                    if browser is None:
                        browser = BrowserSession(headless=self.config.runtime.headless, profile_dir=self.config.runtime.browser_profile_dir)
                        browser.start()
                        autofill = AutofillService(browser)
                        autofill.open(self.config.target.url)
                        self._emit_log("Đã mở trang đích bằng Playwright.")

                    assert autofill is not None
                    item.status = ItemStatus.FILLING.value
                    self.item_started.emit(str(image_path))
                    self.item_parsed.emit(item)
                    self._set_status(idx, image_path, item.status, "Đang điền form")
                    values = {k: (v or "") for k, v in item.fields.items()}
                    _filled, fill_errors = autofill.fill(values, self.config.keys)
                    if fill_errors:
                        item.status, item.error = ItemStatus.ERROR.value, "Lỗi điền form: " + "; ".join(fill_errors)
                        self._record_item(idx, image_path, item, item.error, log_msg=f"Lỗi điền form {image_path.name}: {item.error}")
                        processed = idx
                        self.progress.emit(processed, total)
                        continue

                    required = self.config.required_keys()
                    if self.config.runtime.auto_submit and not autofill.missing_required(values, required) and self._confidence_ok(item, required):
                        ok, msg = autofill.submit(self.config.target.submit)
                        if ok:
                            item.status, item.error = ItemStatus.SUBMITTED.value, None
                            self._record_item(idx, image_path, item, msg, log_msg=f"Auto submit {image_path.name}: {msg}")
                            processed = idx
                            self.progress.emit(processed, total)
                            continue
                        item.status, item.error = ItemStatus.FILLED_WAITING_REVIEW.value, msg
                        self._emit_log(f"Auto submit thất bại {image_path.name}: {msg}. Chuyển sang chờ duyệt.")
                        self.item_status_changed.emit(item.id, item.status, msg)

                    if self._review_until_decided(item, autofill, values, idx, image_path) is None:
                        item.status = ItemStatus.SKIPPED.value
                        item.error = item.error or "Đã dừng job khi chờ duyệt."
                        self.status.state = JobState.STOPPED.value
                        self._write_outputs()
                        stop_requested = True
                        break
                    processed = idx
                    self.progress.emit(processed, total)
                    self._write_outputs()

                if browser is not None:
                    browser.close()
                    browser = autofill = None
                    gc.collect()
                if stop_requested:
                    break
        finally:
            if browser is not None:
                browser.close()
            parser.release()

        if stop_requested and self.status.state == JobState.RUNNING.value:
            self.status.state = JobState.STOPPED.value
        self.result.recompute_summary()
        if self.status.state == JobState.RUNNING.value:
            self.status.state, self.status.message = JobState.DONE.value, "Hoàn tất"
        elif self.status.state == JobState.STOPPED.value:
            self.status.message = "Đã dừng"
        self.status.processed, self.status.updated_at = processed, utc_timestamp()
        self._write_outputs()

        assert self.job_dir is not None
        self._emit_log(f"Kết thúc job {self.result.job_id}: {self.result.summary}. Kết quả: {self.job_dir / 'result.json'}")
        self.job_done.emit(self.result, str(self.job_dir / "result.json"))

    def _review_until_decided(
        self, item: ItemResult, autofill: AutofillService, values: dict[str, str], index: int, image_path: Path
    ) -> str | None:
        while not self._stop.is_set():
            with self._decision_lock:
                self._decision = self._pending_sync_values = None
            self._decision_event.clear()

            item.status = ItemStatus.FILLED_WAITING_REVIEW.value
            self._set_status(index, image_path, item.status, "Đang chờ Duyệt / Từ chối", state=JobState.WAITING_REVIEW.value)
            self.waiting_review.emit(item)
            self.item_status_changed.emit(item.id, item.status, item.error or "")

            decision = self._wait_for_decision(autofill)
            if decision is None:
                return None
            if not decision.approve:
                autofill.fill({k.key: "" for k in self.config.keys if k.enabled}, self.config.keys, fill_empty=True)
                item.status, item.error = ItemStatus.SKIPPED.value, "Người dùng từ chối bản ghi."
                self._record_item(index, image_path, item, "Đã từ chối", log_msg=f"Từ chối {image_path.name}")
                return item.status

            edited = {**values, **{k: v for k, v in decision.values.items() if k in values}}
            values.clear()
            values.update(edited)
            item.fields.update(edited)
            _filled, fill_errors = autofill.fill(edited, self.config.keys, fill_empty=True)
            if fill_errors:
                item.error = "Lỗi điền form: " + "; ".join(fill_errors)
                self._emit_log(f"Lỗi điền form khi duyệt {image_path.name}: {item.error}")
                self.item_status_changed.emit(item.id, item.status, item.error)
                continue

            ok, msg = autofill.submit(self.config.target.submit)
            if ok:
                item.status, item.error = ItemStatus.SUBMITTED.value, None
                self._record_item(index, image_path, item, msg, log_msg=f"Duyệt {image_path.name}: {msg}")
                return item.status
            item.error = msg
            self._emit_log(f"Submit thất bại khi duyệt {image_path.name}: {msg}. Giữ bản ghi để thử lại.")
            self.item_status_changed.emit(item.id, item.status, msg)
            self._set_status(index, image_path, item.status, f"Submit lỗi, thử lại: {msg}", state=JobState.WAITING_REVIEW.value)
        return None

    def _wait_for_decision(self, autofill: AutofillService | None = None) -> ReviewDecision | None:
        while True:
            while not self._decision_event.wait(timeout=0.2):
                if self._stop.is_set():
                    return None
            if self._stop.is_set():
                return None
            with self._decision_lock:
                if self._decision is not None:
                    return self._decision
                sync_values = self._pending_sync_values
                self._pending_sync_values = None
                self._decision_event.clear()
            if sync_values is not None and autofill is not None:
                autofill.fill(sync_values, self.config.keys, fill_empty=True)

    def _describe_fields(self, item: ItemResult) -> str:
        parts = []
        for k, v in item.fields.items():
            m = item.field_meta.get(k)
            if m is None:
                parts.append(f"{k}={v!r}")
                continue
            flags = [x for x in (m.source, m.provider, f"{m.confidence:.2f}", "review" if m.needs_review else "") if x]
            parts.append(f"{k}={v!r} ({', '.join(flags)})")
        return "; ".join(parts) or "(không có trường)"

    def _confidence_ok(self, item: ItemResult, required) -> bool:
        threshold = self.config.runtime.confidence_threshold
        return all((m := item.field_meta.get(k.key)) is not None and not m.needs_review and m.confidence >= threshold for k in required)

    def _record_item(self, index: int, image_path: Path, item: ItemResult, status_msg: str, *, log_msg: str) -> None:
        self.item_status_changed.emit(item.id, item.status, item.error or status_msg)
        self._set_status(index, image_path, item.status, status_msg)
        self._emit_log(log_msg)

    def _set_status(self, index: int, image_path: Path, item_status: str, message: str, state: str = JobState.RUNNING.value) -> None:
        self.status.state, self.status.current_index = state, index
        self.status.current_file, self.status.current_image_path = image_path.name, str(image_path)
        self.status.current_item_status, self.status.message = item_status, message
        self.status.updated_at = utc_timestamp()
        self._write_outputs()

    def _write_outputs(self) -> None:
        if self.job_dir is None:
            return
        self.result.recompute_summary()
        self.status.updated_at = utc_timestamp()
        atomic_write_json(self.job_dir / "result.json", self.result.to_dict())
        atomic_write_json(self.job_dir / "status.json", self.status.to_dict())

    def _emit_log(self, message: str) -> None:
        self.log.emit(message)
        if self.job_dir is not None:
            try:
                with (self.job_dir / "job.log").open("a", encoding="utf-8") as handle:
                    handle.write(f"{utc_timestamp()} {message}\n")
            except OSError:
                pass
