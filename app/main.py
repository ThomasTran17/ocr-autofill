"""Application entrypoint."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from app.ui.main_window import MainWindow
from shared.paths import configure_bundled_playwright


def main() -> int:
    configure_bundled_playwright()
    app = QApplication(sys.argv)
    app.setApplicationName("OCR Autofill")
    app.setApplicationDisplayName("OCR Autofill")
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
