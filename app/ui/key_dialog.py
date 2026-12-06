"""Dialog for adding or editing a key mapping."""

from __future__ import annotations

import re

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLineEdit,
    QMessageBox,
    QVBoxLayout,
)

from shared.constants import VALUE_POSITIONS
from shared.models import InputTarget, KeyConfig, ParseRule

_KEY_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _combo(items: list[str], current: str) -> QComboBox:
    box = QComboBox()
    box.addItems(items)
    if current in items:
        box.setCurrentText(current)
    return box


class KeyDialog(QDialog):
    def __init__(self, key_config: KeyConfig | None = None, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Cấu hình key")
        self.setMinimumWidth(520)
        self.result_key: KeyConfig | None = None

        src = key_config or KeyConfig()
        self._source_parse = src.parse

        self.key_edit = QLineEdit(src.key)
        self.key_edit.setPlaceholderText("vd: ho_ten")
        self.label_edit = QLineEdit(src.label)
        self.label_edit.setPlaceholderText("Tên hiển thị, vd: Họ tên")
        self.image_label_edit = QLineEdit(src.image_label)
        self.image_label_edit.setPlaceholderText("Nhãn trên ảnh, vd: Họ và tên")
        self.required_check = QCheckBox("Bắt buộc")
        self.required_check.setChecked(src.required)

        self.position_combo = _combo(list(VALUE_POSITIONS), src.parse.value_position)
        self.value_type_combo = _combo(["", "name", "phone", "number", "choice", "multi_choice"], src.parse.value_type)
        self.input_type_combo = _combo(["auto", "text", "checkbox", "radio", "select", "file"], src.input.input_type)
        self.handwriting_mode_combo = _combo(["auto", "always", "never"], src.parse.handwriting_mode)

        self.postprocess_edit = QLineEdit(", ".join(src.parse.postprocess))
        self.postprocess_edit.setPlaceholderText("vd: trim, normalize_spaces, normalize_phone")
        self.options_edit = QLineEdit(", ".join(src.parse.options))
        self.options_edit.setPlaceholderText("vd: Công nghệ ô tô, Tiếng Anh, ...")
        self.aliases_edit = QLineEdit(", ".join(f"{k}={v}" for k, v in src.parse.value_aliases.items()))
        self.aliases_edit.setPlaceholderText("vd: Ngôn ngữ Anh=Tiếng Anh, CNTT=Công Nghệ Thông Tin")
        self.selector_edit = QLineEdit(src.input.selector)
        self.selector_edit.setPlaceholderText("CSS selector, vd: #fullNameInput")
        self.xpath_edit = QLineEdit(src.input.xpath)
        self.xpath_edit.setPlaceholderText("XPath (fallback), vd: //*[@id='fullNameInput']")

        form = QFormLayout()
        for title, widget in (
            ("Key:", self.key_edit),
            ("Tên hiển thị:", self.label_edit),
            ("Nhãn trong ảnh:", self.image_label_edit),
            ("", self.required_check),
            ("Vị trí giá trị:", self.position_combo),
            ("Kiểu dữ liệu:", self.value_type_combo),
            ("AI chữ viết tay:", self.handwriting_mode_combo),
            ("Hậu xử lý:", self.postprocess_edit),
            ("Danh sách lựa chọn:", self.options_edit),
            ("Ánh xạ giá trị:", self.aliases_edit),
            ("Selector:", self.selector_edit),
            ("XPath:", self.xpath_edit),
            ("Loại control web:", self.input_type_combo),
        ):
            form.addRow(title, widget)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

    def accept(self) -> None:  # noqa: D401
        key = self.key_edit.text().strip()
        image_label = self.image_label_edit.text().strip()
        if not _KEY_PATTERN.match(key):
            QMessageBox.warning(self, "Key không hợp lệ", "Key chỉ gồm chữ, số và '_', bắt đầu bằng chữ hoặc '_'.")
            return
        if not image_label:
            QMessageBox.warning(self, "Thiếu nhãn ảnh", "Vui lòng nhập nhãn trường trong ảnh.")
            return

        postprocess = [p.strip() for p in self.postprocess_edit.text().split(",") if p.strip()]
        options = [p.strip() for p in self.options_edit.text().split(",") if p.strip()]
        value_aliases: dict[str, str] = {}
        for part in re.split(r"[,;\n]+", self.aliases_edit.text()):
            if "=" in part:
                k, v = (x.strip() for x in part.split("=", 1))
                if k and v:
                    value_aliases[k] = v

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
