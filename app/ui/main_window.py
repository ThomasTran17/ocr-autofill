"""Main PySide6 window for the OCR Autofill MVP."""

from __future__ import annotations

import copy
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QScrollArea, QSpinBox, QSplitter,
    QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from app.services.config_store import ConfigStore, default_config
from app.services.environment_check import failed_checks
from app.services.job_runner import JobRunner
from app.ui.environment_tab import EnvironmentTab
from app.ui.key_dialog import KeyDialog
from autofill.browser import resolve_url
from parser.handwriting.gemini import GeminiProvider
from parser.handwriting.service import quota_snapshot
from shared.models import AppConfig, ItemResult, KeyConfig, SubmitTarget, validate_config


def _button(text: str, slot, *, enabled: bool = True) -> QPushButton:
    btn = QPushButton(text)
    btn.setEnabled(enabled)
    btn.clicked.connect(slot)
    return btn


def _line(placeholder: str = "", *, readonly: bool = False, password: bool = False) -> QLineEdit:
    edit = QLineEdit()
    edit.setPlaceholderText(placeholder)
    edit.setReadOnly(readonly)
    if password:
        edit.setEchoMode(QLineEdit.EchoMode.Password)
    return edit


def _hbox(*items) -> QHBoxLayout:
    layout = QHBoxLayout()
    for item in items:
        if item is None:
            layout.addStretch(1)
        elif isinstance(item, tuple):
            layout.addWidget(item[0], item[1])
        else:
            layout.addWidget(item)
    return layout


def _dspin(step: float = 0.05) -> QDoubleSpinBox:
    box = QDoubleSpinBox()
    box.setRange(0.0, 1.0)
    box.setSingleStep(step)
    box.setDecimals(2)
    return box


def _spin(lo: int, hi: int, step: int = 1) -> QSpinBox:
    box = QSpinBox()
    box.setRange(lo, hi)
    box.setSingleStep(step)
    return box


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("OCR Autofill — MVP")
        self.resize(1240, 860)
        self.store = ConfigStore()
        self.config = self.store.load()
        self.keys: list[KeyConfig] = copy.deepcopy(self.config.keys)
        self.runner: JobRunner | None = None
        self.pending_item: ItemResult | None = None
        self._populating_fields = False
        self._preview_pixmap: QPixmap | None = None

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_run_tab(), "Chạy")
        self.tabs.addTab(self._build_config_tab(), "Cấu hình")
        self.environment_tab = EnvironmentTab(self._collect_config, self)
        self.tabs.addTab(self.environment_tab, "Môi trường")
        self.setCentralWidget(self.tabs)

        self._load_config_into_ui()
        failures = failed_checks(self.environment_tab.refresh())
        msg = f"Thiếu thành phần: {', '.join(i.name for i in failures)}" if failures else "Môi trường sẵn sàng"
        self.statusBar().showMessage(msg)
        self._append_log(f"Cảnh báo môi trường: {msg}" if failures else "Kiểm tra môi trường: sẵn sàng.")

    def _build_run_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        source_box = QGroupBox("1. Nguồn ảnh & điều khiển")
        source_layout = QVBoxLayout(source_box)
        self.folder_edit = _line("Chọn thư mục chứa ảnh cần parse...", readonly=True)
        self.browse_button = _button("Chọn folder", self._browse_folder)
        self.start_button = _button("Bắt đầu", self._start_job)
        self.stop_button = _button("Dừng", self._stop_job, enabled=False)
        source_layout.addLayout(_hbox((self.folder_edit, 1), self.browse_button, self.start_button, self.stop_button))
        self.auto_submit_check = QCheckBox("Auto Submit form UI")
        source_layout.addLayout(_hbox(self.auto_submit_check, _button("Mở trang đích (trình duyệt hệ thống)", self._open_target), None))
        layout.addWidget(source_box)

        self.progress = QProgressBar()
        self.progress.setFormat("%v / %m")
        self.status_label = QLabel("Chưa chạy")
        layout.addLayout(_hbox((self.progress, 1), self.status_label))

        splitter = QSplitter(Qt.Orientation.Horizontal)
        self.preview_box = QGroupBox("2. Ảnh đang xử lý (đối soát)")
        self.preview = QLabel("Chưa có ảnh")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(380, 480)
        self.preview.setStyleSheet("QLabel { border: 1px dashed #9aa0a6; background: #fafafa; color: #666; }")
        QVBoxLayout(self.preview_box).addWidget(self.preview, 1)
        splitter.addWidget(self.preview_box)

        fields_box = QGroupBox("3. Dữ liệu parse (có thể sửa trước khi duyệt)")
        self.fields_table = QTableWidget(0, 4)
        self.fields_table.setHorizontalHeaderLabels(["Key", "Giá trị", "Confidence", "Review"])
        self.fields_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.fields_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.fields_table.cellChanged.connect(self._on_field_cell_changed)
        QVBoxLayout(fields_box).addWidget(self.fields_table)
        splitter.addWidget(fields_box)
        splitter.setSizes([440, 760])
        layout.addWidget(splitter, 1)

        self.approve_button = _button("Duyệt (submit)", self._approve, enabled=False)
        self.reject_button = _button("Từ chối (bỏ qua)", self._reject, enabled=False)
        hint = QLabel("Duyệt/Từ chối chỉ bật khi có bản ghi đang chờ duyệt.")
        hint.setStyleSheet("color: #666;")
        layout.addLayout(_hbox(self.approve_button, self.reject_button, hint, None))

        log_box = QGroupBox("Log")
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(2000)
        QVBoxLayout(log_box).addWidget(self.log_view)
        layout.addWidget(log_box)
        return tab

    def _build_config_tab(self) -> QWidget:
        tab = QWidget()
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)
        scroll.setWidget(content)
        QVBoxLayout(tab).addWidget(scroll)

        def add_form(title: str, rows: list[tuple[str, object]]) -> None:
            box = QGroupBox(title)
            form = QFormLayout(box)
            for lbl, w in rows:
                form.addRow(lbl, w)
            layout.addWidget(box)

        self.url_edit = _line("https://... hoặc đường dẫn file HTML")
        add_form("Trang đích", [("URL / file:", self.url_edit)])

        self.headless_check = QCheckBox("Chạy trình duyệt ẩn (headless)")
        self.threshold_spin = _dspin()
        self.max_side_spin = _spin(600, 4000, 100)
        self.profile_edit = _line(".browser_profile")
        self.output_edit = _line("output")
        add_form("Runtime", [("", self.headless_check), ("Ngưỡng confidence:", self.threshold_spin), ("Cạnh dài tối đa (px):", self.max_side_spin), ("Browser profile:", self.profile_edit), ("Thư mục output:", self.output_edit)])

        self.handwriting_min_conf_spin = _dspin()
        self.handwriting_min_sim_spin = _dspin()
        self.gemini_enabled_check = QCheckBox("Dùng Gemini cho chữ viết tay (chỉ gửi vùng crop)")
        self.gemini_key_edit = _line("Dán API key Gemini (lưu cục bộ trong config)", password=True)
        self.gemini_model_edit = _line()
        self.gemini_batch_spin = _spin(1, 50)
        self.gemini_daily_spin = _spin(0, 100000)
        self.gemini_daily_spin.setSpecialValueText("Không giới hạn")
        self.gemini_min_conf_spin = _dspin()
        self.gemini_quota_label = QLabel("Quota: chưa có dữ liệu")
        self.gemini_quota_label.setStyleSheet("color: #666;")
        key_row = _hbox((self.gemini_key_edit, 1), _button("Kiểm tra key", self._test_gemini_key), _button("Xóa key", self._clear_gemini_key))
        add_form("Handwriting OCR (Gemini crop-only)", [("Ngưỡng confidence handwriting:", self.handwriting_min_conf_spin), ("Ngưỡng giống tên local/provider:", self.handwriting_min_sim_spin), ("", self.gemini_enabled_check), ("API key:", key_row), ("Model:", self.gemini_model_edit), ("Số ảnh / request:", self.gemini_batch_spin), ("Giới hạn request/ngày:", self.gemini_daily_spin), ("Ngưỡng confidence Gemini:", self.gemini_min_conf_spin), ("", self.gemini_quota_label)])

        keys_box = QGroupBox("Key mapping")
        keys_layout = QVBoxLayout(keys_box)
        self.keys_table = QTableWidget(0, 5)
        self.keys_table.setHorizontalHeaderLabels(["Key", "Tên hiển thị", "Nhãn trong ảnh", "Selector", "Bắt buộc"])
        self.keys_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.keys_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.keys_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        keys_layout.addWidget(self.keys_table)
        keys_layout.addLayout(_hbox(_button("Thêm key", self._add_key), _button("Sửa key", self._edit_key), _button("Xóa key", self._delete_key), None))
        layout.addWidget(keys_box, 1)

        self.submit_selector_edit = _line("CSS selector, vd: #surveyForm button[type='submit']")
        self.submit_xpath_edit = _line("XPath (fallback)")
        add_form("Nút submit", [("Selector:", self.submit_selector_edit), ("XPath:", self.submit_xpath_edit)])
        layout.addLayout(_hbox(None, _button("Lưu cấu hình", self._save_config_clicked)))
        return tab

    def _load_config_into_ui(self) -> None:
        c, hw, g = self.config, self.config.handwriting, self.config.handwriting.gemini
        self.folder_edit.setText(c.source.image_folder)
        self.url_edit.setText(c.target.url)
        self.auto_submit_check.setChecked(c.runtime.auto_submit)
        self.headless_check.setChecked(c.runtime.headless)
        self.threshold_spin.setValue(c.runtime.confidence_threshold)
        self.max_side_spin.setValue(c.runtime.max_image_side_px)
        self.profile_edit.setText(c.runtime.browser_profile_dir)
        self.output_edit.setText(c.runtime.output_dir)
        self.handwriting_min_conf_spin.setValue(hw.min_confidence)
        self.handwriting_min_sim_spin.setValue(hw.min_similarity)
        self.gemini_enabled_check.setChecked(g.enabled)
        self.gemini_key_edit.setText(g.api_key)
        self.gemini_model_edit.setText(g.model)
        self.gemini_batch_spin.setValue(g.batch_size)
        self.gemini_daily_spin.setValue(g.max_requests_per_day)
        self.gemini_min_conf_spin.setValue(g.min_confidence)
        self.submit_selector_edit.setText(c.target.submit.selector)
        self.submit_xpath_edit.setText(c.target.submit.xpath)
        self._refresh_quota_label()
        self._refresh_keys_table()

    def _collect_config(self) -> AppConfig:
        config = copy.deepcopy(self.config)
        config.source.image_folder = self.folder_edit.text().strip()
        config.target.url = self.url_edit.text().strip()
        config.target.submit = SubmitTarget(self.submit_selector_edit.text().strip(), self.submit_xpath_edit.text().strip())
        config.runtime.auto_submit = self.auto_submit_check.isChecked()
        config.runtime.headless = self.headless_check.isChecked()
        config.runtime.confidence_threshold = float(self.threshold_spin.value())
        config.runtime.max_image_side_px = int(self.max_side_spin.value())
        config.runtime.browser_profile_dir = self.profile_edit.text().strip() or ".browser_profile"
        config.runtime.output_dir = self.output_edit.text().strip() or "output"
        hw, g = config.handwriting, config.handwriting.gemini
        hw.min_confidence, hw.min_similarity = float(self.handwriting_min_conf_spin.value()), float(self.handwriting_min_sim_spin.value())
        hw.provider_order = ["gemini"]
        g.enabled, g.api_key = self.gemini_enabled_check.isChecked(), self.gemini_key_edit.text().strip()
        g.model, g.image_scope = self.gemini_model_edit.text().strip() or g.model, "name_crop"
        g.batch_size, g.max_requests_per_day = int(self.gemini_batch_spin.value()), int(self.gemini_daily_spin.value())
        g.min_confidence = float(self.gemini_min_conf_spin.value())
        config.keys = copy.deepcopy(self.keys)
        return config

    def _refresh_quota_label(self) -> None:
        snap = quota_snapshot(self.output_edit.text().strip() or "output")
        limit = int(self.gemini_daily_spin.value())
        self.gemini_quota_label.setText(f"Quota {snap['date']}: {snap['requests']}/{'không giới hạn' if limit <= 0 else limit} request, {snap['images']} ảnh đã gửi.")

    def _test_gemini_key(self) -> None:
        key, model = self.gemini_key_edit.text().strip(), self.gemini_model_edit.text().strip()
        if not key or not model:
            QMessageBox.warning(self, "Gemini", "Chưa nhập API key hoặc model.")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            reply = GeminiProvider(key, model, timeout=20).test_connection()
        except Exception as exc:  # noqa: BLE001
            QMessageBox.warning(self, "Gemini", f"Không kết nối được:\n{exc}")
            self._append_log(f"Gemini test lỗi: {exc}")
            return
        finally:
            QApplication.restoreOverrideCursor()
        self._append_log(f"Gemini test OK ({model}): {reply!r}")
        self._refresh_quota_label()
        QMessageBox.information(self, "Gemini", f"Kết nối thành công. Gemini trả lời: {reply}")

    def _clear_gemini_key(self) -> None:
        self.gemini_key_edit.clear()
        self._append_log("Đã xóa Gemini API key khỏi ô nhập (bấm Lưu cấu hình để ghi).")

    def _refresh_keys_table(self) -> None:
        self.keys_table.setRowCount(0)
        for key in self.keys:
            row = self.keys_table.rowCount()
            self.keys_table.insertRow(row)
            for col, val in enumerate((key.key, key.label, key.image_label, key.input.selector or key.input.xpath, "Có" if key.required else "")):
                item = QTableWidgetItem(val)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.keys_table.setItem(row, col, item)
        self.keys_table.resizeColumnsToContents()
        self.keys_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)

    def _selected_key_row(self) -> int:
        rows = self.keys_table.selectionModel().selectedRows()
        return rows[0].row() if rows else -1

    def _save_config_clicked(self) -> None:
        config = self._collect_config()
        if errors := validate_config(config):
            QMessageBox.warning(self, "Cấu hình chưa hợp lệ", "\n".join(errors))
            return
        self.store.save(config)
        self.config = config
        self._refresh_quota_label()
        self.statusBar().showMessage("Đã lưu cấu hình", 3000)
        self._append_log(f"Đã lưu cấu hình: {self.store.path}")

    def _add_key(self) -> None:
        dialog = KeyDialog(None, parent=self)
        if dialog.exec() and dialog.result_key is not None:
            if dialog.result_key.key in {k.key for k in self.keys}:
                QMessageBox.warning(self, "Trùng key", "Key đã tồn tại.")
                return
            self.keys.append(dialog.result_key)
            self._refresh_keys_table()

    def _edit_key(self) -> None:
        if (row := self._selected_key_row()) < 0:
            QMessageBox.information(self, "Sửa key", "Chọn một key trước.")
            return
        dialog = KeyDialog(self.keys[row], parent=self)
        if dialog.exec() and dialog.result_key is not None:
            self.keys[row] = dialog.result_key
            self._refresh_keys_table()

    def _delete_key(self) -> None:
        if (row := self._selected_key_row()) < 0:
            QMessageBox.information(self, "Xóa key", "Chọn một key trước.")
            return
        if QMessageBox.question(self, "Xóa key", f"Xóa key '{self.keys[row].key}'?") == QMessageBox.StandardButton.Yes:
            self.keys.pop(row)
            self._refresh_keys_table()

    def _browse_folder(self) -> None:
        if folder := QFileDialog.getExistingDirectory(self, "Chọn thư mục chứa ảnh"):
            self.folder_edit.setText(folder)

    def _open_target(self) -> None:
        if url := self._collect_config().target.url.strip():
            QDesktopServices.openUrl(QUrl(resolve_url(url)))
        else:
            QMessageBox.warning(self, "Mở trang đích", "Chưa cấu hình URL trang đích.")

    def _start_job(self) -> None:
        if self.runner is not None and self.runner.isRunning():
            return
        config = self._collect_config()
        if errors := validate_config(config):
            QMessageBox.warning(self, "Cấu hình chưa hợp lệ", "\n".join(errors))
            return
        if not Path(config.source.image_folder).is_dir():
            QMessageBox.warning(self, "Chưa chọn ảnh", "Vui lòng chọn thư mục ảnh hợp lệ.")
            return

        self.store.save(config)
        self.config, self.pending_item, self._preview_pixmap = config, None, None
        self.preview_box.setTitle("2. Ảnh đang xử lý (đối soát)")
        self.preview.setText("Chưa có ảnh")
        self.fields_table.setRowCount(0)
        self.progress.setValue(0)
        self._append_log(f"--- Bắt đầu job: {config.source.image_folder} ---")

        self.runner = JobRunner(config, self)
        self.runner.progress.connect(self._on_progress)
        self.runner.item_started.connect(self._on_item_started)
        self.runner.item_parsed.connect(self._on_item_parsed)
        self.runner.item_status_changed.connect(self._on_item_status)
        self.runner.waiting_review.connect(self._on_waiting_review)
        self.runner.log.connect(self._append_log)
        self.runner.job_done.connect(self._on_job_done)
        self.runner.job_failed.connect(self._on_job_failed)
        self.runner.start()
        self._set_running(True)

    def _stop_job(self) -> None:
        if self.runner is not None:
            self._append_log("Yêu cầu dừng job...")
            self.runner.request_stop()
            self._set_review_state(None)

    def _set_running(self, running: bool) -> None:
        self.start_button.setEnabled(not running)
        self.browse_button.setEnabled(not running)
        self.stop_button.setEnabled(running)
        if running:
            self._set_review_state(None)

    def _set_review_state(self, item: ItemResult | None) -> None:
        self.pending_item = item
        self.approve_button.setEnabled(item is not None)
        self.reject_button.setEnabled(item is not None)

    def _on_progress(self, processed: int, total: int) -> None:
        self.progress.setMaximum(max(1, total))
        self.progress.setValue(processed)
        self.statusBar().showMessage(f"Tiến trình: {processed}/{total}")

    def _on_item_started(self, path: str) -> None:
        self._show_preview(path)
        self.status_label.setText(f"Đang xử lý: {Path(path).name}")

    def _on_item_parsed(self, item: ItemResult) -> None:
        if item.file_path:
            self._show_preview(item.file_path)
        self._populate_fields(item)

    def _on_item_status(self, _item_id: str, status: str, message: str) -> None:
        text = status if not message else f"{status}: {message}"
        self.status_label.setText(text)
        self._append_log(text)

    def _on_waiting_review(self, item: ItemResult) -> None:
        self._set_review_state(item)
        self._on_item_parsed(item)
        self.status_label.setText(f"Chờ duyệt: {item.file_name}")
        self._append_log(f"Chờ duyệt bản ghi: {item.file_name}")

    def _approve(self) -> None:
        if self.runner is not None and self.pending_item is not None:
            self.runner.resolve_decision(True, self._collect_field_values())
            self._set_review_state(None)
            self._append_log("Đã duyệt, đang submit...")
            self.status_label.setText("Đã duyệt, đang submit...")

    def _reject(self) -> None:
        if self.runner is not None and self.pending_item is not None:
            self.runner.resolve_decision(False)
            self._set_review_state(None)
            self._append_log("Đã từ chối bản ghi.")
            self.status_label.setText("Đã từ chối bản ghi.")

    def _on_job_done(self, result, result_path: str) -> None:
        self._set_running(False)
        summary = ", ".join(f"{k}={v}" for k, v in result.summary.items())
        self.status_label.setText("Hoàn tất")
        self.statusBar().showMessage("Job hoàn tất")
        self._append_log(f"Job xong. {summary}\nKết quả: {result_path}")
        self._refresh_quota_label()
        QMessageBox.information(self, "Hoàn tất", f"Đã xử lý xong.\n{summary}\n\nKết quả: {result_path}")

    def _on_job_failed(self, message: str) -> None:
        self._set_running(False)
        self.status_label.setText("Lỗi")
        self._append_log(f"LỖI: {message}")
        QMessageBox.critical(self, "Lỗi job", message)

    def _populate_fields(self, item: ItemResult) -> None:
        self._populating_fields = True
        try:
            self.fields_table.setRowCount(0)
            for key in self.keys:
                if not key.enabled:
                    continue
                row = self.fields_table.rowCount()
                self.fields_table.insertRow(row)
                value, meta = item.fields.get(key.key) or "", item.field_meta.get(key.key)
                cells = [
                    QTableWidgetItem(key.key),
                    QTableWidgetItem(str(value)),
                    QTableWidgetItem(f"{meta.confidence:.2f}" if meta else ""),
                    QTableWidgetItem("⚠" if meta is not None and meta.needs_review else ""),
                ]
                for col in (0, 2, 3):
                    cells[col].setFlags(cells[col].flags() & ~Qt.ItemFlag.ItemIsEditable)
                if meta is not None and meta.needs_review:
                    for c in cells[1:]:
                        c.setBackground(QColor("#fff3cd"))
                for col, cell in enumerate(cells):
                    self.fields_table.setItem(row, col, cell)
            self.fields_table.resizeColumnsToContents()
            self.fields_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        finally:
            self._populating_fields = False

    def _on_field_cell_changed(self, _row: int, column: int) -> None:
        if not (self._populating_fields or column != 1 or self.pending_item is None or self.runner is None):
            self.runner.request_form_sync(self._collect_field_values())

    def _collect_field_values(self) -> dict[str, str]:
        return {
            k.text(): v.text().strip()
            for r in range(self.fields_table.rowCount())
            if (k := self.fields_table.item(r, 0)) is not None and (v := self.fields_table.item(r, 1)) is not None
        }

    def _show_preview(self, path: str) -> None:
        pixmap = QPixmap(path)
        self._preview_pixmap = pixmap if not pixmap.isNull() else None
        self.preview_box.setTitle(f"2. Ảnh đang xử lý (đối soát) — {Path(path).name}" if (self._preview_pixmap and path) else "2. Ảnh đang xử lý (đối soát)")
        self._update_preview()

    def _update_preview(self) -> None:
        if self._preview_pixmap is None:
            self.preview.setText("Không hiển thị được ảnh")
            return
        target = self.preview.size()
        target.setWidth(max(1, target.width() - 12))
        target.setHeight(max(1, target.height() - 12))
        self.preview.setPixmap(self._preview_pixmap.scaled(target, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_preview()

    def _append_log(self, message: str) -> None:
        self.log_view.appendPlainText(message)
        sb = self.log_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def closeEvent(self, event) -> None:
        if self.runner is not None and self.runner.isRunning():
            if QMessageBox.question(self, "Thoát", "Job đang chạy. Dừng và thoát?") != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.runner.request_stop()
            self.runner.wait(15000)
        super().closeEvent(event)


def create_window() -> MainWindow:
    return MainWindow()


__all__ = ["MainWindow", "create_window", "default_config"]
