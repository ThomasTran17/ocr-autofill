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

from app.services.environment_check import CheckResult, failed_checks, run_environment_checks
from shared.models import AppConfig


class EnvironmentTab(QWidget):
    def __init__(self, config_provider, parent=None) -> None:
        super().__init__(parent)
        self._config_provider = config_provider
        layout = QVBoxLayout(self)

        intro = QLabel("Kiểm tra nhanh các thành phần cần thiết trước khi chạy job (Playwright Chromium bắt buộc cho autofill).")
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
        for col in (2, 3):
            self.table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.table, 1)

        buttons = QHBoxLayout()
        self.refresh_button = QPushButton("Kiểm tra lại")
        self.refresh_button.clicked.connect(self.refresh)
        buttons.addWidget(self.refresh_button)
        buttons.addStretch(1)
        layout.addLayout(buttons)

    def refresh(self) -> list[CheckResult]:
        cfg = self._config_provider()
        results = run_environment_checks(cfg if isinstance(cfg, AppConfig) else None)
        self.table.setRowCount(0)
        for res in results:
            row = self.table.rowCount()
            self.table.insertRow(row)
            for col, val in enumerate(("OK" if res.ok else "LỖI", res.name, res.detail, res.hint)):
                item = QTableWidgetItem(val)
                if col == 0:
                    item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    item.setForeground(QColor("#137333" if res.ok else "#c5221f"))
                self.table.setItem(row, col, item)
        self.table.resizeColumnsToContents()
        for col in (2, 3):
            self.table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.Stretch)

        failures = failed_checks(results)
        if failures:
            names = ", ".join(item.name for item in failures)
            self.summary.setText(f"⚠ {len(failures)} mục cần xử lý: {names}")
            self.summary.setStyleSheet("color: #c5221f; font-weight: 600;")
        else:
            self.summary.setText("✓ Môi trường sẵn sàng.")
            self.summary.setStyleSheet("color: #137333; font-weight: 600;")
        return results
