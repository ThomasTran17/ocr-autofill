"""Background job that parses images and fills the target web form."""

from __future__ import annotations

import gc
import json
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
from shared.paths import resolve_data_path


@dataclass
class ReviewDecision:
    approve: bool
    values: dict[str, str]


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


class JobRunner(QThread):
    """Runs parse -> fill -> submit/review sequentially, one image at a time."""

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

    # ------------------------------------------------------------------ API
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

    # -------------------------------------------------------------- thread
    def run(self) -> None:
        try:
            self._run()
        except Exception as exc:  # noqa: BLE001 - surface any fatal error to the GUI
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
        self.result = ParseResult(
            job_id=job_id,
            created_at=utc_timestamp(),
            source_dir=folder,
            config_version=self.config.version,
        )
        self.job_dir = resolve_data_path(self.config.runtime.output_dir) / job_id
        self.job_dir.mkdir(parents=True, exist_ok=True)

        total = len(images)
        self.status = JobStatus(
            job_id=job_id,
            state=JobState.RUNNING.value,
            total=total,
            processed=0,
            message="Bắt đầu xử lý",
            updated_at=utc_timestamp(),
        )
        self._write_outputs()
        self.progress.emit(0, total)
        self._emit_log(f"Bắt đầu job {job_id}: {total} ảnh từ {folder}")

        parser = ParserService(self.config)
        batch_size = parser._batch_size()
        handwriting = self.config.handwriting
        enabled = handwriting.enabled_providers()
        if enabled:
            details = []
            for name in enabled:
                provider = getattr(handwriting, name)
                details.append(f"{name}/{provider.model} ({provider.image_scope})")
            self._emit_log(
                "Handwriting: " + ", ".join(details) + f", batch {batch_size}."
            )
            if parser.handwriting_error:
                self._emit_log(f"Cảnh báo handwriting: {parser.handwriting_error}")
        else:
            self._emit_log(
                "Handwriting: không có provider nào bật; họ tên sẽ cần duyệt tay."
            )

        browser: BrowserSession | None = None
        autofill: AutofillService | None = None
        processed = 0
        stop_requested = False

        try:
            for start in range(0, total, batch_size):
                if self._stop.is_set():
                    stop_requested = True
                    break

                chunk = images[start : start + batch_size]
                index_by_path = {
                    str(path): start + offset + 1
                    for offset, path in enumerate(chunk)
                }

                def on_started(path: Path) -> None:
                    index = index_by_path.get(str(path), start + 1)
                    self.item_started.emit(str(path))
                    self._set_status(index, path, ItemStatus.PARSING.value, "Đang parse ảnh")
                    self._emit_log(f"[{index}/{total}] Parse {path.name}")

                parsed_items = parser.parse_batch(
                    chunk, start_index=start + 1, on_started=on_started
                )

                if self.config.target.url.strip():
                    # Free the ONNX OCR session before Chromium starts so the
                    # process stays under ~2 GB on a 3 GB machine.  The next
                    # chunk lazily reloads it.
                    parser.release()
                    gc.collect()

                for offset, item in enumerate(parsed_items):
                    index = start + offset + 1
                    image_path = chunk[offset]
                    self.result.items.append(item)
                    self.item_parsed.emit(item)
                    self.item_status_changed.emit(item.id, item.status, item.error or "")
                    self._set_status(index, image_path, item.status, "Đã parse xong")
                    self._write_outputs()
                    if item.status == ItemStatus.ERROR.value:
                        self._emit_log(f"Lỗi parse {image_path.name}: {item.error}")
                    else:
                        self._emit_log(
                            f"[{index}/{total}] Kết quả {image_path.name}: "
                            + self._describe_fields(item)
                        )

                for offset, (item, image_path) in enumerate(zip(parsed_items, chunk)):
                    index = start + offset + 1
                    if self._stop.is_set():
                        stop_requested = True
                        break

                    if item.status == ItemStatus.ERROR.value:
                        processed = index
                        self.progress.emit(processed, total)
                        continue

                    if not self.config.target.url.strip():
                        # Parse-only mode (no web target configured).
                        self._emit_log(
                            f"Parse xong {image_path.name} (chưa cấu hình trang đích)."
                        )
                        processed = index
                        self.progress.emit(processed, total)
                        continue

                    if browser is None:
                        browser = BrowserSession(
                            headless=self.config.runtime.headless,
                            profile_dir=self.config.runtime.browser_profile_dir,
                        )
                        browser.start()
                        autofill = AutofillService(browser)
                        autofill.open(self.config.target.url)
                        self._emit_log("Đã mở trang đích bằng Playwright.")

                    assert autofill is not None
                    item.status = ItemStatus.FILLING.value
                    self.item_started.emit(str(image_path))
                    self.item_parsed.emit(item)
                    self._set_status(index, image_path, item.status, "Đang điền form")
                    values = {key: (value or "") for key, value in item.fields.items()}
                    _filled, fill_errors = autofill.fill(values, self.config.keys)
                    if fill_errors:
                        item.status = ItemStatus.ERROR.value
                        item.error = "Lỗi điền form: " + "; ".join(fill_errors)
                        self._emit_log(f"Lỗi điền form {image_path.name}: {item.error}")
                        self.item_status_changed.emit(item.id, item.status, item.error)
                        self._set_status(index, image_path, item.status, item.error)
                        self._write_outputs()
                        processed = index
                        self.progress.emit(processed, total)
                        continue

                    required = self.config.required_keys()
                    required_ok = not autofill.missing_required(values, required)
                    confidence_ok = self._confidence_ok(item, required)
                    auto_ok = (
                        self.config.runtime.auto_submit and required_ok and confidence_ok
                    )

                    if auto_ok:
                        ok, message = autofill.submit(self.config.target.submit)
                        if ok:
                            item.status = ItemStatus.SUBMITTED.value
                            item.error = None
                            self._emit_log(f"Auto submit {image_path.name}: {message}")
                            self.item_status_changed.emit(item.id, item.status, message)
                            self._set_status(index, image_path, item.status, message)
                            processed = index
                            self.progress.emit(processed, total)
                            self._write_outputs()
                            continue
                        item.status = ItemStatus.FILLED_WAITING_REVIEW.value
                        item.error = message
                        self._emit_log(
                            f"Auto submit thất bại {image_path.name}: {message}. "
                            "Chuyển sang chờ duyệt để thử lại."
                        )
                        self.item_status_changed.emit(item.id, item.status, message)

                    # Manual review (or retry after a failed auto-submit). Keep the
                    # record open until the user approves a successful submit or
                    # rejects it, so a submit error never silently loses data.
                    final_status = self._review_until_decided(
                        item, autofill, values, index, image_path
                    )
                    if final_status is None:
                        item.status = ItemStatus.SKIPPED.value
                        item.error = item.error or "Đã dừng job khi chờ duyệt."
                        self.status.state = JobState.STOPPED.value
                        self._write_outputs()
                        stop_requested = True
                        break

                    processed = index
                    self.progress.emit(processed, total)
                    self._write_outputs()

                # Close Chromium between chunks: OCR is reloaded for the next
                # batch, so keeping both engines alive is what pushes a 3 GB
                # machine into swap.  The browser profile keeps the login.
                if browser is not None:
                    browser.close()
                    browser = None
                    autofill = None
                    gc.collect()

                if stop_requested:
                    break
        finally:
            if browser is not None:
                browser.close()
            # Always unload local models/OCR when the job ends, including
            # parse-only runs where Chromium never started.
            parser.release()

        if stop_requested and self.status.state == JobState.RUNNING.value:
            self.status.state = JobState.STOPPED.value

        self.result.recompute_summary()
        if self.status.state == JobState.RUNNING.value:
            self.status.state = JobState.DONE.value
            self.status.message = "Hoàn tất"
        elif self.status.state == JobState.STOPPED.value:
            self.status.message = "Đã dừng"
        self.status.processed = processed
        self.status.updated_at = utc_timestamp()
        self._write_outputs()

        assert self.job_dir is not None
        self._emit_log(
            f"Kết thúc job {self.result.job_id}: {self.result.summary}. "
            f"Kết quả: {self.job_dir / 'result.json'}"
        )
        self.job_done.emit(self.result, str(self.job_dir / "result.json"))

    # ------------------------------------------------------------- helpers
    def _review_until_decided(
        self,
        item: ItemResult,
        autofill: AutofillService,
        values: dict[str, str],
        index: int,
        image_path: Path,
    ) -> str | None:
        while True:
            if self._stop.is_set():
                return None

            # Clear the event *before* asking the GUI to review, otherwise a
            # very fast click could be discarded by the clear below.
            with self._decision_lock:
                self._decision = None
                self._pending_sync_values = None
            self._decision_event.clear()

            item.status = ItemStatus.FILLED_WAITING_REVIEW.value
            self._set_status(
                index,
                image_path,
                item.status,
                "Đang chờ Duyệt / Từ chối",
                state=JobState.WAITING_REVIEW.value,
            )
            self.waiting_review.emit(item)
            self.item_status_changed.emit(item.id, item.status, item.error or "")

            decision = self._wait_for_decision(autofill)
            if decision is None:
                return None

            if not decision.approve:
                empty_values = {key.key: "" for key in self.config.keys if key.enabled}
                autofill.fill(empty_values, self.config.keys, fill_empty=True)
                item.status = ItemStatus.SKIPPED.value
                item.error = "Người dùng từ chối bản ghi."
                self._emit_log(f"Từ chối {image_path.name}")
                self.item_status_changed.emit(item.id, item.status, item.error)
                self._set_status(index, image_path, item.status, "Đã từ chối")
                return item.status

            edited = dict(values)
            edited.update({key: value for key, value in decision.values.items() if key in values})
            # Keep the edited values even if submit fails, so the next review
            # round starts from what the user typed instead of the raw OCR.
            values.clear()
            values.update(edited)
            item.fields.update(edited)

            # Always refill before submitting: a failed submit may have reset
            # the form, and the user may have corrected values during review.
            _filled, fill_errors = autofill.fill(
                edited, self.config.keys, fill_empty=True
            )
            if fill_errors:
                item.error = "Lỗi điền form: " + "; ".join(fill_errors)
                self._emit_log(f"Lỗi điền form khi duyệt {image_path.name}: {item.error}")
                self.item_status_changed.emit(item.id, item.status, item.error)
                continue

            ok, message = autofill.submit(self.config.target.submit)
            if ok:
                item.status = ItemStatus.SUBMITTED.value
                item.error = None
                self._emit_log(f"Duyệt {image_path.name}: {message}")
                self.item_status_changed.emit(item.id, item.status, message)
                self._set_status(index, image_path, item.status, message)
                return item.status

            item.error = message
            self._emit_log(
                f"Submit thất bại khi duyệt {image_path.name}: {message}. "
                "Giữ bản ghi để thử lại."
            )
            self.item_status_changed.emit(item.id, item.status, message)
            self._set_status(
                index,
                image_path,
                item.status,
                f"Submit lỗi, thử lại: {message}",
                state=JobState.WAITING_REVIEW.value,
            )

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
        parts: list[str] = []
        for key, value in item.fields.items():
            meta = item.field_meta.get(key)
            if meta is None:
                parts.append(f"{key}={value!r}")
                continue
            flags = []
            if meta.source:
                flags.append(meta.source)
            if meta.provider:
                flags.append(meta.provider)
            flags.append(f"{meta.confidence:.2f}")
            if meta.needs_review:
                flags.append("review")
            parts.append(f"{key}={value!r} ({', '.join(flags)})")
        return "; ".join(parts) or "(không có trường)"

    def _confidence_ok(self, item: ItemResult, required) -> bool:
        threshold = self.config.runtime.confidence_threshold
        for key in required:
            meta = item.field_meta.get(key.key)
            if meta is None:
                return False
            if meta.needs_review or meta.confidence < threshold:
                return False
        return True

    def _set_status(
        self,
        index: int,
        image_path: Path,
        item_status: str,
        message: str,
        state: str = JobState.RUNNING.value,
    ) -> None:
        self.status.state = state
        self.status.current_index = index
        self.status.current_file = image_path.name
        self.status.current_image_path = str(image_path)
        self.status.current_item_status = item_status
        self.status.message = message
        self.status.updated_at = utc_timestamp()
        self._write_outputs()

    def _write_outputs(self) -> None:
        if self.job_dir is None:
            return
        self.result.recompute_summary()
        self.status.updated_at = utc_timestamp()
        _write_json(self.job_dir / "result.json", self.result.to_dict())
        _write_json(self.job_dir / "status.json", self.status.to_dict())

    def _emit_log(self, message: str) -> None:
        self.log.emit(message)
        if self.job_dir is not None:
            try:
                with (self.job_dir / "job.log").open("a", encoding="utf-8") as handle:
                    handle.write(f"{utc_timestamp()} {message}\n")
            except OSError:
                # Logging must never crash the job.
                pass
