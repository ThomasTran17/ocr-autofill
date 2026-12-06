"""Dialog for adding/editing a key mapping."""

from __future__ import annotations

import re

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from app.services.picker_runner import PickerRunner
from shared.constants import VALUE_POSITIONS
from shared.models import InputTarget, KeyConfig, ParseRule


_KEY_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class KeyDialog(QDialog):
    def __init__(
        self,
        key_config: KeyConfig | None = None,
        target_url: str = "",
        profile_dir: str = ".browser_profile",
        picker_timeout: int = 180,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Cấu hình key")
        self.setMinimumWidth(560)

        self.target_url = target_url
        self.profile_dir = profile_dir
        self.picker_timeout = picker_timeout
        self.result_key: KeyConfig | None = None
        self._picker: PickerRunner | None = None

        source = key_config or KeyConfig()

        self._source_parse = source.parse
        self.key_edit = QLineEdit(source.key)
        self.key_edit.setPlaceholderText("vd: ho_ten")
        self.label_edit = QLineEdit(source.label)
        self.label_edit.setPlaceholderText("Tên hiển thị, vd: Họ tên")
        self.image_label_edit = QLineEdit(source.image_label)
        self.image_label_edit.setPlaceholderText("Nhãn trên ảnh, vd: Họ và tên")
        self.required_check = QCheckBox("Bắt buộc")
        self.required_check.setChecked(source.required)

        self.position_combo = QComboBox()
        self.position_combo.addItems(list(VALUE_POSITIONS))
        if source.parse.value_position in VALUE_POSITIONS:
            self.position_combo.setCurrentText(source.parse.value_position)

        self.value_type_combo = QComboBox()
        self.value_type_combo.addItems(["", "name", "phone", "number", "choice", "multi_choice"])
        if source.parse.value_type in {"", "name", "phone", "number", "choice", "multi_choice"}:
            self.value_type_combo.setCurrentText(source.parse.value_type)

        self.input_type_combo = QComboBox()
        self.input_type_combo.addItems(["auto", "text", "checkbox", "radio", "select", "file"])
        if source.input.input_type in {"auto", "text", "checkbox", "radio", "select", "file"}:
            self.input_type_combo.setCurrentText(source.input.input_type)

        self.handwriting_mode_combo = QComboBox()
        self.handwriting_mode_combo.addItems(["auto", "always", "never"])
        if source.parse.handwriting_mode in {"auto", "always", "never"}:
            self.handwriting_mode_combo.setCurrentText(source.parse.handwriting_mode)

        self.postprocess_edit = QLineEdit(", ".join(source.parse.postprocess))
        self.postprocess_edit.setPlaceholderText("vd: trim, normalize_spaces, digits_only")

        self.options_edit = QLineEdit(", ".join(source.parse.options))
        self.options_edit.setPlaceholderText("vd: Công nghệ ô tô, Tiếng Anh, ... (tự điền khi Pick)")
        aliases_text = ", ".join(f"{k}={v}" for k, v in source.parse.value_aliases.items())
        self.aliases_edit = QLineEdit(aliases_text)
        self.aliases_edit.setPlaceholderText("vd: Ngôn ngữ Anh=Tiếng Anh, CNTT=Công Nghệ Thông Tin")

        self.selector_edit = QLineEdit(source.input.selector)
        self.selector_edit.setPlaceholderText("CSS selector, vd: #fullNameInput")
        self.xpath_edit = QLineEdit(source.input.xpath)
        self.xpath_edit.setPlaceholderText("XPath (fallback), vd: //*[@id='fullNameInput']")

        self.pick_button = QPushButton("Chọn ô input trên UI")
        self.pick_button.clicked.connect(self._start_picker)
        self.pick_status = QLabel("")
        self.pick_status.setWordWrap(True)

        selector_row = QHBoxLayout()
        selector_row.addWidget(self.selector_edit, 1)
        selector_row.addWidget(self.pick_button)

        form = QFormLayout()
        form.addRow("Key:", self.key_edit)
        form.addRow("Tên hiển thị:", self.label_edit)
        form.addRow("Nhãn trong ảnh:", self.image_label_edit)
        form.addRow("", self.required_check)
        form.addRow("Vị trí giá trị:", self.position_combo)
        form.addRow("Kiểu dữ liệu:", self.value_type_combo)
        form.addRow("AI chữ viết tay:", self.handwriting_mode_combo)
        form.addRow("Hậu xử lý:", self.postprocess_edit)
        form.addRow("Danh sách lựa chọn:", self.options_edit)
        form.addRow("Ánh xạ giá trị:", self.aliases_edit)
        form.addRow("Selector:", selector_row)
        form.addRow("XPath:", self.xpath_edit)
        form.addRow("Loại control web:", self.input_type_combo)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        hint = QLabel(
            "Bấm 'Chọn ô input trên UI' để mở trình duyệt và click trực tiếp vào ô input "
            "trên trang đích. Selector sẽ được lưu tự động."
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addLayout(form)
        layout.addWidget(self.pick_status)
        layout.addWidget(buttons)

    def _start_picker(self) -> None:
        if not self.target_url.strip():
            QMessageBox.warning(self, "Chọn ô input", "Chưa cấu hình URL trang đích.")
            return
        if self._picker is not None and self._picker.isRunning():
            return

        self.pick_button.setEnabled(False)
        self.pick_status.setText("Đang mở trình duyệt...")
        self._picker = PickerRunner(
            url=self.target_url,
            headless=False,
            profile_dir=self.profile_dir,
            timeout_seconds=self.picker_timeout,
            parent=self,
        )
        self._picker.log.connect(self.pick_status.setText)
        self._picker.picked.connect(self._on_picked)
        self._picker.failed.connect(self._on_pick_failed)
        self._picker.start()

    def _on_picked(self, data: dict) -> None:
        self.selector_edit.setText(str(data.get("selector", "")))
        self.xpath_edit.setText(str(data.get("xpath", "")))
        tag = str(data.get("tag") or "").lower()
        picked_type = str(data.get("type") or "").lower()
        if tag == "select":
            self.input_type_combo.setCurrentText("select")
            if not self.value_type_combo.currentText():
                self.value_type_combo.setCurrentText("choice")
        elif picked_type in {"checkbox", "radio", "file"}:
            self.input_type_combo.setCurrentText(picked_type)
            if not self.value_type_combo.currentText():
                if picked_type == "checkbox":
                    self.value_type_combo.setCurrentText("multi_choice")
                elif picked_type == "radio":
                    self.value_type_combo.setCurrentText("choice")
        elif tag in {"input", "textarea"}:
            self.input_type_combo.setCurrentText("auto")
        picked_options = data.get("options") or []
        if isinstance(picked_options, list) and picked_options:
            cleaned_opts = [str(opt).strip() for opt in picked_options if str(opt).strip()]
            if cleaned_opts:
                self.options_edit.setText(", ".join(cleaned_opts))
        label = data.get("label_text") or data.get("placeholder") or data.get("tag", "")
        self.pick_status.setText(f"Đã chọn: {label} ({data.get('selector', '')})")
        self.pick_button.setEnabled(True)

    def _on_pick_failed(self, message: str) -> None:
        self.pick_status.setText(f"Lỗi: {message}")
        self.pick_button.setEnabled(True)
        QMessageBox.warning(self, "Chọn ô input", message)

    def _stop_picker(self) -> None:
        if self._picker is not None and self._picker.isRunning():
            self._picker.request_stop()
            self._picker.wait(3000)

    def reject(self) -> None:  # noqa: D401 - Qt API name
        self._stop_picker()
        super().reject()

    def accept(self) -> None:  # noqa: D401 - Qt API name
        if self._picker is not None and self._picker.isRunning():
            QMessageBox.information(
                self,
                "Đang chọn phần tử",
                "Hãy hoàn tất chọn phần tử (hoặc đóng cửa sổ trình duyệt) trước khi lưu.",
            )
            return

        key = self.key_edit.text().strip()
        image_label = self.image_label_edit.text().strip()
        if not _KEY_PATTERN.match(key):
            QMessageBox.warning(
                self,
                "Key không hợp lệ",
                "Key chỉ gồm chữ, số và dấu gạch dưới, bắt đầu bằng chữ hoặc '_'.",
            )
            return
        if not image_label:
            QMessageBox.warning(self, "Thiếu nhãn ảnh", "Vui lòng nhập nhãn trường trong ảnh.")
            return

        postprocess = [
            part.strip()
            for part in self.postprocess_edit.text().split(",")
            if part.strip()
        ]
        options = [
            part.strip()
            for part in self.options_edit.text().split(",")
            if part.strip()
        ]
        value_aliases: dict[str, str] = {}
        for part in re.split(r"[,;\n]+", self.aliases_edit.text()):
            if "=" not in part:
                continue
            raw_k, raw_v = part.split("=", 1)
            raw_k, raw_v = raw_k.strip(), raw_v.strip()
            if raw_k and raw_v:
                value_aliases[raw_k] = raw_v
        self.result_key = KeyConfig(
            key=key,
            label=self.label_edit.text().strip() or key,
            image_label=image_label,
            enabled=True,
            required=self.required_check.isChecked(),
            input=InputTarget(
                selector=self.selector_edit.text().strip(),
                xpath=self.xpath_edit.text().strip(),
                input_type=self.input_type_combo.currentText(),
            ),
            parse=ParseRule(
                match_strategy=self._source_parse.match_strategy,
                value_position=self.position_combo.currentText(),
                postprocess=postprocess or ["trim", "normalize_spaces"],
                value_type=self.value_type_combo.currentText(),
                handwriting_mode=self.handwriting_mode_combo.currentText(),
                roi=list(self._source_parse.roi),
                options=options,
                value_aliases=value_aliases,
            ),
        )
        super().accept()

    def closeEvent(self, event) -> None:
        self._stop_picker()
        super().closeEvent(event)
