"""Main PySide6 window for the OCR Autofill MVP."""

from __future__ import annotations

import copy
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QColor, QDesktopServices, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.services.config_store import ConfigStore, default_config
from app.services.environment_check import failed_checks
from app.services.job_runner import JobRunner
from app.services.login_runner import LoginRunner
from app.services.picker_runner import PickerRunner
from app.ui.environment_tab import EnvironmentTab
from app.ui.key_dialog import KeyDialog
from autofill.browser import resolve_url
from parser.handwriting.gemini import GeminiProvider
from parser.handwriting.ollama import OllamaProvider
from parser.handwriting.service import quota_snapshot
from parser.handwriting.sidecar import maybe_start_ollama
from shared.models import (
    AppConfig,
    ItemResult,
    KeyConfig,
    OllamaConfig,
    SubmitTarget,
    validate_config,
)


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("OCR Autofill — MVP")
        self.resize(1240, 860)

        self.store = ConfigStore()
        self.config = self.store.load()
        self.keys: list[KeyConfig] = copy.deepcopy(self.config.keys)
        self.runner: JobRunner | None = None
        self._picker: PickerRunner | None = None
        self._login_runner: LoginRunner | None = None
        self.pending_item: ItemResult | None = None
        self._populating_fields = False
        self._preview_pixmap: QPixmap | None = None

        self._build_ui()
        self._load_config_into_ui()
        self.statusBar().showMessage("Sẵn sàng")
        self._refresh_environment_on_startup()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_run_tab(), "Chạy")
        self.tabs.addTab(self._build_config_tab(), "Cấu hình")
        self.tabs.addTab(self._build_environment_tab(), "Môi trường")
        self.setCentralWidget(self.tabs)

    def _build_environment_tab(self) -> QWidget:
        self.environment_tab = EnvironmentTab(self._collect_config, self)
        return self.environment_tab

    def _refresh_environment_on_startup(self) -> None:
        results = self.environment_tab.refresh()
        failures = failed_checks(results)
        if failures:
            names = ", ".join(item.name for item in failures)
            self.statusBar().showMessage(f"Thiếu thành phần: {names}")
            self._append_log(f"Cảnh báo môi trường: {names}. Xem tab 'Môi trường'.")
        else:
            self.statusBar().showMessage("Môi trường sẵn sàng")
            self._append_log("Kiểm tra môi trường: sẵn sàng.")

    def _build_run_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        source_box = QGroupBox("1. Nguồn ảnh & điều khiển")
        source_layout = QVBoxLayout(source_box)
        folder_row = QHBoxLayout()
        self.folder_edit = QLineEdit()
        self.folder_edit.setPlaceholderText("Chọn thư mục chứa ảnh cần parse...")
        self.folder_edit.setReadOnly(True)
        self.browse_button = QPushButton("Chọn folder")
        self.browse_button.clicked.connect(self._browse_folder)
        self.start_button = QPushButton("Bắt đầu")
        self.start_button.clicked.connect(self._start_job)
        self.stop_button = QPushButton("Dừng")
        self.stop_button.setEnabled(False)
        self.stop_button.clicked.connect(self._stop_job)
        folder_row.addWidget(self.folder_edit, 1)
        folder_row.addWidget(self.browse_button)
        folder_row.addWidget(self.start_button)
        folder_row.addWidget(self.stop_button)
        source_layout.addLayout(folder_row)

        options_row = QHBoxLayout()
        self.auto_submit_check = QCheckBox("Auto Submit form UI")
        self.login_button = QPushButton("Đăng nhập (mở trình duyệt)")
        self.login_button.setToolTip(
            "Mở Chromium với profile mà autofill sẽ dùng. Đăng nhập rồi đóng cửa sổ "
            "để lưu phiên."
        )
        self.login_button.clicked.connect(self._open_login_browser)
        self.open_target_button = QPushButton("Mở trang đích (trình duyệt hệ thống)")
        self.open_target_button.clicked.connect(self._open_target)
        options_row.addWidget(self.auto_submit_check)
        options_row.addWidget(self.login_button)
        options_row.addWidget(self.open_target_button)
        options_row.addStretch(1)
        source_layout.addLayout(options_row)
        layout.addWidget(source_box)

        progress_row = QHBoxLayout()
        self.progress = QProgressBar()
        self.progress.setValue(0)
        self.progress.setFormat("%v / %m")
        self.status_label = QLabel("Chưa chạy")
        progress_row.addWidget(self.progress, 1)
        progress_row.addWidget(self.status_label)
        layout.addLayout(progress_row)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        self.preview_box = QGroupBox("2. Ảnh đang xử lý (đối soát)")
        preview_layout = QVBoxLayout(self.preview_box)
        self.preview = QLabel("Chưa có ảnh")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(380, 480)
        self.preview.setStyleSheet(
            "QLabel { border: 1px dashed #9aa0a6; background: #fafafa; color: #666; }"
        )
        preview_layout.addWidget(self.preview, 1)
        splitter.addWidget(self.preview_box)

        fields_box = QGroupBox("3. Dữ liệu parse (có thể sửa trước khi duyệt)")
        fields_layout = QVBoxLayout(fields_box)
        self.fields_table = QTableWidget(0, 4)
        self.fields_table.setHorizontalHeaderLabels(
            ["Key", "Giá trị", "Confidence", "Review"]
        )
        self.fields_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        self.fields_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.fields_table.cellChanged.connect(self._on_field_cell_changed)
        fields_layout.addWidget(self.fields_table)
        splitter.addWidget(fields_box)
        splitter.setSizes([440, 760])
        layout.addWidget(splitter, 1)

        action_row = QHBoxLayout()
        self.approve_button = QPushButton("Duyệt (submit)")
        self.approve_button.setEnabled(False)
        self.approve_button.clicked.connect(self._approve)
        self.reject_button = QPushButton("Từ chối (bỏ qua)")
        self.reject_button.setEnabled(False)
        self.reject_button.clicked.connect(self._reject)
        hint = QLabel("Duyệt/Từ chối chỉ bật khi có bản ghi đang chờ duyệt.")
        hint.setStyleSheet("color: #666;")
        action_row.addWidget(self.approve_button)
        action_row.addWidget(self.reject_button)
        action_row.addWidget(hint)
        action_row.addStretch(1)
        layout.addLayout(action_row)

        log_box = QGroupBox("Log")
        log_layout = QVBoxLayout(log_box)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(2000)
        log_layout.addWidget(self.log_view)
        layout.addWidget(log_box)

        return tab

    def _build_config_tab(self) -> QWidget:
        tab = QWidget()
        outer = QVBoxLayout(tab)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        layout = QVBoxLayout(content)
        scroll.setWidget(content)
        outer.addWidget(scroll)

        target_box = QGroupBox("Trang đích")
        target_form = QFormLayout(target_box)
        self.url_edit = QLineEdit()
        self.url_edit.setPlaceholderText(
            "https://... hoặc đường dẫn file HTML (vd: sandbox/resources/form.html)"
        )
        target_form.addRow("URL / file:", self.url_edit)
        layout.addWidget(target_box)

        runtime_box = QGroupBox("Runtime")
        runtime_form = QFormLayout(runtime_box)
        self.headless_check = QCheckBox("Chạy trình duyệt ẩn (headless)")
        self.threshold_spin = QDoubleSpinBox()
        self.threshold_spin.setRange(0.0, 1.0)
        self.threshold_spin.setSingleStep(0.05)
        self.threshold_spin.setDecimals(2)
        self.max_side_spin = QSpinBox()
        self.max_side_spin.setRange(600, 4000)
        self.max_side_spin.setSingleStep(100)
        self.profile_edit = QLineEdit()
        self.profile_edit.setPlaceholderText(".browser_profile")
        self.output_edit = QLineEdit()
        self.output_edit.setPlaceholderText("output")
        runtime_form.addRow("", self.headless_check)
        runtime_form.addRow("Ngưỡng confidence:", self.threshold_spin)
        runtime_form.addRow("Cạnh dài tối đa (px):", self.max_side_spin)
        runtime_form.addRow("Browser profile:", self.profile_edit)
        runtime_form.addRow("Thư mục output:", self.output_edit)
        layout.addWidget(runtime_box)

        handwriting_box = QGroupBox(
            "Handwriting OCR (Gemini crop-only cho họ tên → Ollama offline fallback)"
        )
        handwriting_layout = QVBoxLayout(handwriting_box)

        gates_form = QFormLayout()
        self.handwriting_min_conf_spin = QDoubleSpinBox()
        self.handwriting_min_conf_spin.setRange(0.0, 1.0)
        self.handwriting_min_conf_spin.setSingleStep(0.05)
        self.handwriting_min_conf_spin.setDecimals(2)
        self.handwriting_min_sim_spin = QDoubleSpinBox()
        self.handwriting_min_sim_spin.setRange(0.0, 1.0)
        self.handwriting_min_sim_spin.setSingleStep(0.05)
        self.handwriting_min_sim_spin.setDecimals(2)
        gates_form.addRow(
            "Ngưỡng confidence handwriting:", self.handwriting_min_conf_spin
        )
        gates_form.addRow(
            "Ngưỡng giống tên local/provider:", self.handwriting_min_sim_spin
        )
        handwriting_layout.addLayout(gates_form)

        ollama_box = QGroupBox(
            "Ollama local (offline fallback — tên luôn cần duyệt tay)"
        )
        ollama_form = QFormLayout(ollama_box)
        self.ollama_enabled_check = QCheckBox(
            "Bật Ollama local khi Gemini không dùng được"
        )
        self.ollama_url_edit = QLineEdit()
        self.ollama_url_edit.setPlaceholderText("http://127.0.0.1:11434")
        self.ollama_model_edit = QLineEdit()
        self.ollama_model_edit.setPlaceholderText("glm-ocr:q8_0")
        self.ollama_scope_combo = QComboBox()
        self.ollama_scope_combo.addItem("Cả phiếu (full_form)", "full_form")
        self.ollama_scope_combo.addItem("Chỉ crop họ tên (name_crop)", "name_crop")
        self.ollama_batch_spin = QSpinBox()
        self.ollama_batch_spin.setRange(1, 20)
        self.ollama_keepalive_edit = QLineEdit()
        self.ollama_keepalive_edit.setPlaceholderText("5m")
        self.ollama_timeout_spin = QSpinBox()
        self.ollama_timeout_spin.setRange(5, 600)
        self.ollama_timeout_spin.setSuffix(" giây")
        self.ollama_test_button = QPushButton("Kiểm tra Ollama")
        self.ollama_test_button.clicked.connect(self._test_ollama)
        ollama_form.addRow("", self.ollama_enabled_check)
        ollama_form.addRow("Base URL:", self.ollama_url_edit)
        ollama_form.addRow("Model:", self.ollama_model_edit)
        ollama_form.addRow("Phạm vi ảnh:", self.ollama_scope_combo)
        ollama_form.addRow("Số ảnh / request:", self.ollama_batch_spin)
        ollama_form.addRow("Keep alive:", self.ollama_keepalive_edit)
        ollama_form.addRow("Timeout:", self.ollama_timeout_spin)
        ollama_form.addRow("", self.ollama_test_button)
        ollama_hint = QLabel(
            "Model được unload (keep_alive=0) trước khi mở Chromium để giữ RAM "
            "dưới ngưỡng trên máy 3 GB."
        )
        ollama_hint.setWordWrap(True)
        ollama_hint.setStyleSheet("color: #666;")
        ollama_form.addRow("", ollama_hint)
        handwriting_layout.addWidget(ollama_box)

        gemini_box = QGroupBox(
            "Gemini cloud (chỉ gửi vùng crop họ tên — dùng để auto-submit)"
        )
        gemini_form = QFormLayout(gemini_box)
        self.gemini_enabled_check = QCheckBox(
            "Dùng Gemini cho họ tên (chỉ gửi vùng crop)"
        )
        self.gemini_key_edit = QLineEdit()
        self.gemini_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.gemini_key_edit.setPlaceholderText(
            "Dán API key Gemini (lưu cục bộ trong config)"
        )
        self.gemini_model_edit = QLineEdit()
        self.gemini_fallback_edit = QLineEdit()
        self.gemini_batch_spin = QSpinBox()
        self.gemini_batch_spin.setRange(1, 50)
        self.gemini_daily_spin = QSpinBox()
        self.gemini_daily_spin.setRange(0, 100000)
        self.gemini_daily_spin.setSpecialValueText("Không giới hạn")
        self.gemini_min_conf_spin = QDoubleSpinBox()
        self.gemini_min_conf_spin.setRange(0.0, 1.0)
        self.gemini_min_conf_spin.setSingleStep(0.05)
        self.gemini_min_conf_spin.setDecimals(2)

        gemini_key_row = QHBoxLayout()
        self.gemini_test_button = QPushButton("Kiểm tra key")
        self.gemini_test_button.clicked.connect(self._test_gemini_key)
        self.gemini_clear_button = QPushButton("Xóa key")
        self.gemini_clear_button.clicked.connect(self._clear_gemini_key)
        gemini_key_row.addWidget(self.gemini_key_edit, 1)
        gemini_key_row.addWidget(self.gemini_test_button)
        gemini_key_row.addWidget(self.gemini_clear_button)

        self.gemini_quota_label = QLabel("Quota: chưa có dữ liệu")
        self.gemini_quota_label.setStyleSheet("color: #666;")

        gemini_form.addRow("", self.gemini_enabled_check)
        gemini_form.addRow("API key:", gemini_key_row)
        gemini_form.addRow("Model chính:", self.gemini_model_edit)
        gemini_form.addRow("Model fallback:", self.gemini_fallback_edit)
        gemini_form.addRow("Số ảnh / request:", self.gemini_batch_spin)
        gemini_form.addRow("Giới hạn request/ngày:", self.gemini_daily_spin)
        gemini_form.addRow("Ngưỡng confidence Gemini:", self.gemini_min_conf_spin)
        gemini_form.addRow("", self.gemini_quota_label)
        gemini_hint = QLabel(
            "Chỉ crop quanh dòng họ tên được gửi lên cloud. Kết quả được cache "
            "theo hash ảnh; hết quota sẽ quay về Ollama/local."
        )
        gemini_hint.setWordWrap(True)
        gemini_hint.setStyleSheet("color: #666;")
        gemini_form.addRow("", gemini_hint)
        handwriting_layout.addWidget(gemini_box)
        layout.addWidget(handwriting_box)

        keys_box = QGroupBox("Key mapping")
        keys_layout = QVBoxLayout(keys_box)
        self.keys_table = QTableWidget(0, 5)
        self.keys_table.setHorizontalHeaderLabels(
            ["Key", "Tên hiển thị", "Nhãn trong ảnh", "Selector", "Bắt buộc"]
        )
        self.keys_table.horizontalHeader().setSectionResizeMode(
            3, QHeaderView.ResizeMode.Stretch
        )
        self.keys_table.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.keys_table.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        keys_layout.addWidget(self.keys_table)

        keys_buttons = QHBoxLayout()
        add_key_button = QPushButton("Thêm key")
        add_key_button.clicked.connect(self._add_key)
        edit_key_button = QPushButton("Sửa key")
        edit_key_button.clicked.connect(self._edit_key)
        delete_key_button = QPushButton("Xóa key")
        delete_key_button.clicked.connect(self._delete_key)
        pick_input_button = QPushButton("Chọn ô input trên UI")
        pick_input_button.clicked.connect(self._pick_input_for_key)
        keys_buttons.addWidget(add_key_button)
        keys_buttons.addWidget(edit_key_button)
        keys_buttons.addWidget(delete_key_button)
        keys_buttons.addWidget(pick_input_button)
        keys_buttons.addStretch(1)
        keys_layout.addLayout(keys_buttons)
        layout.addWidget(keys_box, 1)

        submit_box = QGroupBox("Nút submit")
        submit_form = QFormLayout(submit_box)
        self.submit_selector_edit = QLineEdit()
        self.submit_selector_edit.setPlaceholderText(
            "CSS selector, vd: #surveyForm button[type='submit']"
        )
        self.submit_xpath_edit = QLineEdit()
        self.submit_xpath_edit.setPlaceholderText("XPath (fallback)")
        pick_submit_button = QPushButton("Chọn nút Submit trên UI")
        pick_submit_button.clicked.connect(self._pick_submit)
        selector_row = QHBoxLayout()
        selector_row.addWidget(self.submit_selector_edit, 1)
        selector_row.addWidget(pick_submit_button)
        submit_form.addRow("Selector:", selector_row)
        submit_form.addRow("XPath:", self.submit_xpath_edit)
        layout.addWidget(submit_box)

        save_row = QHBoxLayout()
        save_button = QPushButton("Lưu cấu hình")
        save_button.clicked.connect(self._save_config_clicked)
        save_row.addStretch(1)
        save_row.addWidget(save_button)
        layout.addLayout(save_row)

        return tab

    # -------------------------------------------------------------- config
    def _load_config_into_ui(self) -> None:
        self.folder_edit.setText(self.config.source.image_folder)
        self.url_edit.setText(self.config.target.url)
        self.auto_submit_check.setChecked(self.config.runtime.auto_submit)
        self.headless_check.setChecked(self.config.runtime.headless)
        self.threshold_spin.setValue(self.config.runtime.confidence_threshold)
        self.max_side_spin.setValue(self.config.runtime.max_image_side_px)
        self.profile_edit.setText(self.config.runtime.browser_profile_dir)
        self.output_edit.setText(self.config.runtime.output_dir)
        handwriting = self.config.handwriting
        self.handwriting_min_conf_spin.setValue(handwriting.min_confidence)
        self.handwriting_min_sim_spin.setValue(handwriting.min_similarity)

        ollama = handwriting.ollama
        self.ollama_enabled_check.setChecked(ollama.enabled)
        self.ollama_url_edit.setText(ollama.base_url)
        self.ollama_model_edit.setText(ollama.model)
        scope_index = self.ollama_scope_combo.findData(
            ollama.image_scope or "name_crop"
        )
        self.ollama_scope_combo.setCurrentIndex(max(0, scope_index))
        self.ollama_batch_spin.setValue(ollama.batch_size)
        self.ollama_keepalive_edit.setText(ollama.keep_alive)
        self.ollama_timeout_spin.setValue(ollama.timeout_seconds)

        gemini = handwriting.gemini
        self.gemini_enabled_check.setChecked(gemini.enabled)
        self.gemini_key_edit.setText(gemini.api_key)
        self.gemini_model_edit.setText(gemini.model)
        self.gemini_fallback_edit.setText(gemini.fallback_model)
        self.gemini_batch_spin.setValue(gemini.batch_size)
        self.gemini_daily_spin.setValue(gemini.max_requests_per_day)
        self.gemini_min_conf_spin.setValue(gemini.min_confidence)
        self._refresh_quota_label()
        self.submit_selector_edit.setText(self.config.target.submit.selector)
        self.submit_xpath_edit.setText(self.config.target.submit.xpath)
        self._refresh_keys_table()

    def _collect_config(self) -> AppConfig:
        config = copy.deepcopy(self.config)
        config.source.image_folder = self.folder_edit.text().strip()
        config.target.url = self.url_edit.text().strip()
        config.target.submit = SubmitTarget(
            selector=self.submit_selector_edit.text().strip(),
            xpath=self.submit_xpath_edit.text().strip(),
        )
        config.runtime.auto_submit = self.auto_submit_check.isChecked()
        config.runtime.headless = self.headless_check.isChecked()
        config.runtime.confidence_threshold = float(self.threshold_spin.value())
        config.runtime.max_image_side_px = int(self.max_side_spin.value())
        config.runtime.browser_profile_dir = (
            self.profile_edit.text().strip() or ".browser_profile"
        )
        config.runtime.output_dir = self.output_edit.text().strip() or "output"
        handwriting = config.handwriting
        handwriting.min_confidence = float(self.handwriting_min_conf_spin.value())
        handwriting.min_similarity = float(self.handwriting_min_sim_spin.value())

        ollama = handwriting.ollama
        ollama.enabled = self.ollama_enabled_check.isChecked()
        ollama.base_url = (
            self.ollama_url_edit.text().strip() or ollama.base_url
        ).rstrip("/")
        ollama.model = self.ollama_model_edit.text().strip() or ollama.model
        ollama.image_scope = str(
            self.ollama_scope_combo.currentData() or "name_crop"
        )
        ollama.batch_size = int(self.ollama_batch_spin.value())
        ollama.keep_alive = self.ollama_keepalive_edit.text().strip() or "5m"
        ollama.timeout_seconds = int(self.ollama_timeout_spin.value())

        gemini = handwriting.gemini
        gemini.enabled = self.gemini_enabled_check.isChecked()
        gemini.api_key = self.gemini_key_edit.text().strip()
        gemini.model = self.gemini_model_edit.text().strip() or gemini.model
        gemini.fallback_model = self.gemini_fallback_edit.text().strip()
        gemini.image_scope = "name_crop"
        gemini.batch_size = int(self.gemini_batch_spin.value())
        gemini.max_requests_per_day = int(self.gemini_daily_spin.value())
        gemini.min_confidence = float(self.gemini_min_conf_spin.value())

        enabled_order = [
            name
            for name in ("gemini", "ollama")
            if getattr(handwriting, name).enabled
        ]
        if enabled_order:
            handwriting.provider_order = enabled_order
        config.keys = copy.deepcopy(self.keys)
        return config

    def _refresh_quota_label(self) -> None:
        snapshot = quota_snapshot(self.output_edit.text().strip() or "output")
        limit = int(self.gemini_daily_spin.value())
        limit_text = "không giới hạn" if limit <= 0 else str(limit)
        self.gemini_quota_label.setText(
            f"Quota {snapshot['date']}: {snapshot['requests']}/{limit_text} request, "
            f"{snapshot['images']} ảnh đã gửi."
        )

    def _test_ollama(self) -> None:
        base_url = self.ollama_url_edit.text().strip() or "http://127.0.0.1:11434"
        model = self.ollama_model_edit.text().strip()
        if not model:
            QMessageBox.warning(self, "Ollama", "Chưa nhập model.")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        sidecar = None
        try:
            # If the installer shipped Ollama, start it just for this test so the
            # button also works on a fresh offline machine.
            sidecar = maybe_start_ollama(
                OllamaConfig(
                    enabled=True,
                    base_url=base_url,
                    model=model,
                    image_scope=str(
                        self.ollama_scope_combo.currentData() or "name_crop"
                    ),
                    timeout_seconds=max(5, int(self.ollama_timeout_spin.value())),
                    keep_alive=self.ollama_keepalive_edit.text().strip() or "5m",
                )
            )
            provider = OllamaProvider(
                base_url=base_url,
                model=model,
                image_scope=str(
                    self.ollama_scope_combo.currentData() or "name_crop"
                ),
                timeout=max(5, int(self.ollama_timeout_spin.value())),
                keep_alive=self.ollama_keepalive_edit.text().strip() or "5m",
            )
            reply = provider.test_connection()
        except Exception as exc:  # noqa: BLE001 - shown to the user
            QMessageBox.warning(self, "Ollama", f"Không kết nối được:\n{exc}")
            self._append_log(f"Ollama test lỗi: {exc}")
            return
        finally:
            if sidecar is not None:
                sidecar.stop()
            QApplication.restoreOverrideCursor()
        self._append_log(f"Ollama test OK: {reply}")
        QMessageBox.information(self, "Ollama", reply)

    def _test_gemini_key(self) -> None:
        key = self.gemini_key_edit.text().strip()
        model = self.gemini_model_edit.text().strip()
        if not key:
            QMessageBox.warning(self, "Gemini", "Chưa nhập API key.")
            return
        if not model:
            QMessageBox.warning(self, "Gemini", "Chưa nhập model.")
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            reply = GeminiProvider(key, model, timeout=20).test_connection()
        except Exception as exc:  # noqa: BLE001 - shown to the user
            QMessageBox.warning(self, "Gemini", f"Không kết nối được:\n{exc}")
            self._append_log(f"Gemini test lỗi: {exc}")
            return
        finally:
            QApplication.restoreOverrideCursor()
        self._append_log(f"Gemini test OK ({model}): {reply!r}")
        self._refresh_quota_label()
        QMessageBox.information(
            self,
            "Gemini",
            f"Kết nối thành công. Gemini trả lời: {reply}",
        )

    def _clear_gemini_key(self) -> None:
        self.gemini_key_edit.clear()
        self._append_log("Đã xóa Gemini API key khỏi ô nhập (bấm Lưu cấu hình để ghi).")

    def _refresh_keys_table(self) -> None:
        self.keys_table.setRowCount(0)
        for key in self.keys:
            row = self.keys_table.rowCount()
            self.keys_table.insertRow(row)
            values = [
                key.key,
                key.label,
                key.image_label,
                key.input.selector or key.input.xpath,
                "Có" if key.required else "",
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.keys_table.setItem(row, column, item)
        self.keys_table.resizeColumnsToContents()
        self.keys_table.horizontalHeader().setSectionResizeMode(
            3, QHeaderView.ResizeMode.Stretch
        )

    def _selected_key_row(self) -> int:
        rows = self.keys_table.selectionModel().selectedRows()
        if not rows:
            return -1
        return rows[0].row()

    def _save_config_clicked(self) -> None:
        config = self._collect_config()
        errors = validate_config(config)
        if errors:
            QMessageBox.warning(self, "Cấu hình chưa hợp lệ", "\n".join(errors))
            return
        self.store.save(config)
        self.config = config
        self._refresh_quota_label()
        self.statusBar().showMessage("Đã lưu cấu hình", 3000)
        self._append_log(f"Đã lưu cấu hình: {self.store.path}")

    # ---------------------------------------------------------------- keys
    def _add_key(self) -> None:
        config = self._collect_config()
        dialog = KeyDialog(
            None,
            target_url=config.target.url,
            profile_dir=config.runtime.browser_profile_dir,
            picker_timeout=config.runtime.picker_timeout_seconds,
            parent=self,
        )
        if dialog.exec():
            assert dialog.result_key is not None
            if dialog.result_key.key in {key.key for key in self.keys}:
                QMessageBox.warning(self, "Trùng key", "Key đã tồn tại.")
                return
            self.keys.append(dialog.result_key)
            self._refresh_keys_table()

    def _edit_key(self) -> None:
        row = self._selected_key_row()
        if row < 0:
            QMessageBox.information(self, "Sửa key", "Chọn một key trước.")
            return
        config = self._collect_config()
        dialog = KeyDialog(
            self.keys[row],
            target_url=config.target.url,
            profile_dir=config.runtime.browser_profile_dir,
            picker_timeout=config.runtime.picker_timeout_seconds,
            parent=self,
        )
        if dialog.exec():
            assert dialog.result_key is not None
            self.keys[row] = dialog.result_key
            self._refresh_keys_table()

    def _delete_key(self) -> None:
        row = self._selected_key_row()
        if row < 0:
            QMessageBox.information(self, "Xóa key", "Chọn một key trước.")
            return
        key = self.keys[row]
        if (
            QMessageBox.question(
                self,
                "Xóa key",
                f"Xóa key '{key.key}'?",
            )
            == QMessageBox.StandardButton.Yes
        ):
            self.keys.pop(row)
            self._refresh_keys_table()

    def _pick_input_for_key(self) -> None:
        row = self._selected_key_row()
        if row < 0:
            QMessageBox.information(self, "Chọn ô input", "Chọn một key trước.")
            return

        def on_picked(data: dict) -> None:
            self.keys[row].input.selector = str(data.get("selector", ""))
            self.keys[row].input.xpath = str(data.get("xpath", ""))
            self._refresh_keys_table()
            self._append_log(
                f"Key '{self.keys[row].key}' -> {data.get('selector', '')}"
            )

        self._start_picker(on_picked)

    def _pick_submit(self) -> None:
        def on_picked(data: dict) -> None:
            self.submit_selector_edit.setText(str(data.get("selector", "")))
            self.submit_xpath_edit.setText(str(data.get("xpath", "")))
            self._append_log(f"Submit -> {data.get('selector', '')}")

        self._start_picker(on_picked)

    def _start_picker(self, on_picked) -> None:
        if self.runner is not None and self.runner.isRunning():
            QMessageBox.warning(
                self, "Đang chạy job", "Không thể chọn phần tử khi job đang chạy."
            )
            return
        if self._login_runner is not None and self._login_runner.isRunning():
            QMessageBox.warning(
                self,
                "Đang mở đăng nhập",
                "Hãy đóng cửa sổ đăng nhập trước khi chọn phần tử.",
            )
            return
        if self._picker is not None and self._picker.isRunning():
            QMessageBox.information(self, "Chọn phần tử", "Đang chờ bạn chọn phần tử.")
            return

        config = self._collect_config()
        if not config.target.url.strip():
            QMessageBox.warning(self, "Chọn phần tử", "Chưa cấu hình URL trang đích.")
            return

        self._picker = PickerRunner(
            url=config.target.url,
            headless=False,
            profile_dir=config.runtime.browser_profile_dir,
            timeout_seconds=config.runtime.picker_timeout_seconds,
            parent=self,
        )
        self._picker.log.connect(self._append_log)
        self._picker.picked.connect(on_picked)
        self._picker.failed.connect(self._on_picker_failed)
        self._append_log("Đã mở trình duyệt. Hãy click vào phần tử cần chọn.")
        self._picker.start()

    def _on_picker_failed(self, message: str) -> None:
        self._append_log(f"Lỗi chọn phần tử: {message}")
        QMessageBox.warning(self, "Chọn phần tử", message)

    # ----------------------------------------------------------------- job
    def _browse_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Chọn thư mục chứa ảnh")
        if folder:
            self.folder_edit.setText(folder)

    def _open_target(self) -> None:
        config = self._collect_config()
        if not config.target.url.strip():
            QMessageBox.warning(self, "Mở trang đích", "Chưa cấu hình URL trang đích.")
            return
        QDesktopServices.openUrl(QUrl(resolve_url(config.target.url)))

    def _open_login_browser(self) -> None:
        if self.runner is not None and self.runner.isRunning():
            QMessageBox.warning(
                self, "Đang chạy job", "Không thể mở đăng nhập khi job đang chạy."
            )
            return
        if self._login_runner is not None and self._login_runner.isRunning():
            QMessageBox.information(
                self,
                "Đăng nhập",
                "Trình duyệt đăng nhập đang mở. Hãy đăng nhập rồi đóng cửa sổ.",
            )
            return
        if self._picker is not None and self._picker.isRunning():
            QMessageBox.information(
                self, "Đang chọn phần tử", "Hãy hoàn tất chọn phần tử trước."
            )
            return

        config = self._collect_config()
        if not config.target.url.strip():
            QMessageBox.warning(
                self, "Đăng nhập", "Chưa cấu hình URL trang đích."
            )
            return

        self.login_button.setEnabled(False)
        self._login_runner = LoginRunner(
            url=config.target.url,
            profile_dir=config.runtime.browser_profile_dir,
            parent=self,
        )
        self._login_runner.log.connect(self._append_log)
        self._login_runner.succeeded.connect(self._on_login_succeeded)
        self._login_runner.failed.connect(self._on_login_failed)
        self._login_runner.finished.connect(self._on_login_finished)
        self._append_log("Đang mở trình duyệt đăng nhập...")
        self._login_runner.start()

    def _on_login_succeeded(self) -> None:
        self._append_log("Đã lưu phiên đăng nhập vào browser profile.")
        self.statusBar().showMessage("Đã lưu phiên đăng nhập", 5000)

    def _on_login_failed(self, message: str) -> None:
        self._append_log(f"Đăng nhập không hoàn tất: {message}")
        QMessageBox.warning(self, "Đăng nhập", message)

    def _on_login_finished(self) -> None:
        self.login_button.setEnabled(True)
        self._login_runner = None

    def _start_job(self) -> None:
        if self._login_runner is not None and self._login_runner.isRunning():
            QMessageBox.warning(
                self,
                "Đang mở đăng nhập",
                "Hãy đăng nhập và đóng cửa sổ trình duyệt trước khi chạy job.",
            )
            return
        if self.runner is not None and self.runner.isRunning():
            return
        config = self._collect_config()
        errors = validate_config(config)
        if errors:
            QMessageBox.warning(self, "Cấu hình chưa hợp lệ", "\n".join(errors))
            return
        if not Path(config.source.image_folder).is_dir():
            QMessageBox.warning(self, "Chưa chọn ảnh", "Vui lòng chọn thư mục ảnh hợp lệ.")
            return
        if not config.enabled_keys():
            QMessageBox.warning(self, "Thiếu key", "Cần ít nhất một key đang bật.")
            return
        if config.target.url.strip() and (
            config.runtime.auto_submit and not config.target.submit.is_configured()
        ):
            QMessageBox.warning(
                self,
                "Thiếu submit selector",
                "Auto Submit đang bật nhưng chưa cấu hình nút submit.",
            )
            return

        self.store.save(config)
        self.config = config
        self.pending_item = None
        self._preview_pixmap = None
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
        if self.runner is None:
            return
        self._append_log("Yêu cầu dừng job...")
        self.runner.request_stop()
        self.approve_button.setEnabled(False)
        self.reject_button.setEnabled(False)

    def _set_running(self, running: bool) -> None:
        self.start_button.setEnabled(not running)
        self.browse_button.setEnabled(not running)
        self.stop_button.setEnabled(running)
        if running:
            self.approve_button.setEnabled(False)
            self.reject_button.setEnabled(False)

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
        self.pending_item = item
        if item.file_path:
            self._show_preview(item.file_path)
        self._populate_fields(item)
        self.approve_button.setEnabled(True)
        self.reject_button.setEnabled(True)
        self.status_label.setText(f"Chờ duyệt: {item.file_name}")
        self._append_log(f"Chờ duyệt bản ghi: {item.file_name}")

    def _approve(self) -> None:
        if self.runner is None or self.pending_item is None:
            return
        values = self._collect_field_values()
        self.runner.resolve_decision(True, values)
        self.pending_item = None
        self.approve_button.setEnabled(False)
        self.reject_button.setEnabled(False)
        self._append_log("Đã duyệt, đang submit...")
        self.status_label.setText("Đã duyệt, đang submit...")

    def _reject(self) -> None:
        if self.runner is None or self.pending_item is None:
            return
        self.runner.resolve_decision(False)
        self.pending_item = None
        self.approve_button.setEnabled(False)
        self.reject_button.setEnabled(False)
        self._append_log("Đã từ chối bản ghi.")
        self.status_label.setText("Đã từ chối bản ghi.")

    def _on_job_done(self, result, result_path: str) -> None:
        self._set_running(False)
        self.pending_item = None
        summary = ", ".join(f"{key}={value}" for key, value in result.summary.items())
        self.status_label.setText("Hoàn tất")
        self.statusBar().showMessage("Job hoàn tất")
        self._append_log(f"Job xong. {summary}")
        self._append_log(f"Kết quả: {result_path}")
        self._refresh_quota_label()
        QMessageBox.information(
            self,
            "Hoàn tất",
            f"Đã xử lý xong.\n{summary}\n\nKết quả: {result_path}",
        )

    def _on_job_failed(self, message: str) -> None:
        self._set_running(False)
        self.pending_item = None
        self.status_label.setText("Lỗi")
        self._append_log(f"LỖI: {message}")
        QMessageBox.critical(self, "Lỗi job", message)

    # -------------------------------------------------------------- fields
    def _populate_fields(self, item: ItemResult) -> None:
        self._populating_fields = True
        try:
            self.fields_table.setRowCount(0)
            for key in self.keys:
                if not key.enabled:
                    continue
                row = self.fields_table.rowCount()
                self.fields_table.insertRow(row)
                value = item.fields.get(key.key) or ""
                meta = item.field_meta.get(key.key)

                key_item = QTableWidgetItem(key.key)
                value_item = QTableWidgetItem(str(value))
                confidence_item = QTableWidgetItem(
                    f"{meta.confidence:.2f}" if meta else ""
                )
                review_item = QTableWidgetItem(
                    "⚠" if meta is not None and meta.needs_review else ""
                )

                for table_item in (key_item, confidence_item, review_item):
                    table_item.setFlags(
                        table_item.flags() & ~Qt.ItemFlag.ItemIsEditable
                    )

                if meta is not None and meta.needs_review:
                    for table_item in (value_item, confidence_item, review_item):
                        table_item.setBackground(QColor("#fff3cd"))

                self.fields_table.setItem(row, 0, key_item)
                self.fields_table.setItem(row, 1, value_item)
                self.fields_table.setItem(row, 2, confidence_item)
                self.fields_table.setItem(row, 3, review_item)

            self.fields_table.resizeColumnsToContents()
            self.fields_table.horizontalHeader().setSectionResizeMode(
                1, QHeaderView.ResizeMode.Stretch
            )
        finally:
            self._populating_fields = False

    def _on_field_cell_changed(self, _row: int, column: int) -> None:
        if (
            self._populating_fields
            or column != 1
            or self.pending_item is None
            or self.runner is None
        ):
            return
        self.runner.request_form_sync(self._collect_field_values())

    def _collect_field_values(self) -> dict[str, str]:
        values: dict[str, str] = {}
        for row in range(self.fields_table.rowCount()):
            key_item = self.fields_table.item(row, 0)
            value_item = self.fields_table.item(row, 1)
            if key_item is None or value_item is None:
                continue
            values[key_item.text()] = value_item.text().strip()
        return values

    # -------------------------------------------------------------- preview
    def _show_preview(self, path: str) -> None:
        pixmap = QPixmap(path)
        self._preview_pixmap = pixmap if not pixmap.isNull() else None
        if self._preview_pixmap is not None and path:
            self.preview_box.setTitle(
                f"2. Ảnh đang xử lý (đối soát) — {Path(path).name}"
            )
        else:
            self.preview_box.setTitle("2. Ảnh đang xử lý (đối soát)")
        self._update_preview()

    def _update_preview(self) -> None:
        if self._preview_pixmap is None:
            self.preview.setText("Không hiển thị được ảnh")
            return
        target = self.preview.size()
        target.setWidth(max(1, target.width() - 12))
        target.setHeight(max(1, target.height() - 12))
        self.preview.setPixmap(
            self._preview_pixmap.scaled(
                target,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_preview()

    def _append_log(self, message: str) -> None:
        self.log_view.appendPlainText(message)
        scrollbar = self.log_view.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    def closeEvent(self, event) -> None:
        if self.runner is not None and self.runner.isRunning():
            answer = QMessageBox.question(
                self,
                "Thoát",
                "Job đang chạy. Dừng và thoát?",
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.runner.request_stop()
            self.runner.wait(15000)
        if self._picker is not None and self._picker.isRunning():
            self._picker.request_stop()
            self._picker.wait(3000)
        if self._login_runner is not None and self._login_runner.isRunning():
            self._login_runner.request_stop()
            self._login_runner.wait(3000)
        super().closeEvent(event)


def create_window() -> MainWindow:
    return MainWindow()


__all__ = ["MainWindow", "create_window", "default_config"]
