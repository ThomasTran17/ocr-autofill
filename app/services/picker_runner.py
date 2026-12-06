"""Background thread that opens a browser so the user can click an element."""

from __future__ import annotations

import threading

from PySide6.QtCore import QThread, Signal

from autofill.browser import BrowserSession
from autofill.selectors import start_picker, wait_for_pick


class PickerRunner(QThread):
    picked = Signal(dict)
    failed = Signal(str)
    log = Signal(str)

    def __init__(
        self,
        url: str,
        headless: bool = False,
        profile_dir: str = ".browser_profile",
        timeout_seconds: int = 180,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.url = url
        self.headless = headless
        self.profile_dir = profile_dir
        self.timeout_seconds = timeout_seconds
        self._stop = threading.Event()

    def request_stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        session = BrowserSession(headless=self.headless, profile_dir=self.profile_dir)
        try:
            session.start()
            session.goto(self.url)
            self.log.emit("Trình duyệt đã mở. Hãy click vào phần tử cần lấy selector.")
            start_picker(session.page)
            picked = wait_for_pick(
                session.page, self.timeout_seconds, stop_event=self._stop
            )
            if picked is not None:
                self.picked.emit(picked)
            elif not self._stop.is_set():
                self.failed.emit(
                    "Không chọn được phần tử (đã đóng trình duyệt hoặc hết thời gian)."
                )
        except Exception as exc:  # noqa: BLE001 - surface error to the GUI
            if not self._stop.is_set():
                self.failed.emit(str(exc))
        finally:
            session.close()
