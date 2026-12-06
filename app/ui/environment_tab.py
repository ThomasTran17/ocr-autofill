"""Environment-check screen widget."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.services.environment_check import (
    CheckResult,
    failed_checks,
    run_environment_checks,
)
from shared.models import AppConfig


class EnvironmentTab(QWidget):
    def __init__(self, config_provider, parent=None) -> None:
        super().__init__(parent)
        self._config_provider = config_provider

        layout = QVBoxLayout(self)
        intro = QLabel(
            "Kiểm tra nhanh các thành phần cần thiết trước khi chạy job. "
            "Playwright Chromium là bắt buộc cho module autofill."
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)

        self.summary = QLabel("Chưa kiểm tra")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)

        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Trạng thái", "Thành phần", "Chi tiết", "Gợi ý"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        self.refresh_button = QPushButton("Kiểm tra lại")
        self.refresh_button.clicked.connect(self.refresh)
        buttons.addWidget(self.refresh_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

    def refresh(self) -> list[CheckResult]:
        config = self._config_provider()
        if not isinstance(config, AppConfig):
            config = None
        results = run_environment_checks(config)
        self._populate(results)
        return results

    def _populate(self, results: list[CheckResult]) -> None:
        self.table.setRowCount(0)
        for result in results:
            row = self.table.rowCount()
            self.table.insertRow(row)
            status = "OK" if result.ok else "LỖI"
            values = [status, result.name, result.detail, result.hint]
            for column, value in enumerate(values):
                item = QTableWidgetItem(value)
                if column == 0:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    item.setForeground(QColor("#137333" if result.ok else "#c5221f"))
                self.table.setItem(row, column, item)
        self.table.resizeColumnsToContents()
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)

        failures = failed_checks(results)
        if failures:
            names = ", ".join(item.name for item in failures)
            self.summary.setText(f"⚠ {len(failures)} mục cần xử lý: {names}")
            self.summary.setStyleSheet("color: #c5221f; font-weight: 600;")
        else:
            self.summary.setText("✓ Môi trường sẵn sàng.")
            self.summary.setStyleSheet("color: #137333; font-weight: 600;")
