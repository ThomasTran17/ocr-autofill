"""Open the persistent Playwright browser so the user can log in manually."""

from __future__ import annotations

import threading
import time

from PySide6.QtCore import QThread, Signal

from autofill.browser import BrowserSession


class LoginRunner(QThread):
    """Run Chromium with the same profile that the autofill job will use.

    The user logs in (including 2FA if needed) and closes the window. Cookies
    and local storage are saved to the persistent profile so the background
    job starts already authenticated.
    """

    log = Signal(str)
    succeeded = Signal()
    failed = Signal(str)

    def __init__(
        self,
        url: str,
        profile_dir: str = ".browser_profile",
        timeout_seconds: int = 1800,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.url = url
        self.profile_dir = profile_dir
        self.timeout_seconds = timeout_seconds
        self._stop = threading.Event()

    def request_stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        session = BrowserSession(headless=False, profile_dir=self.profile_dir)
        try:
            session.start()
            session.goto(self.url)
            self.log.emit(
                "Đã mở trình duyệt đăng nhập. Hãy đăng nhập, sau đó ĐÓNG cửa sổ "
                "trình duyệt để lưu phiên."
            )
            deadline = time.monotonic() + max(60, self.timeout_seconds)
            while not self._stop.is_set() and time.monotonic() < deadline:
                try:
                    if session.page.is_closed():
                        break
                    session.page.wait_for_timeout(500)
                except Exception:  # noqa: BLE001 - window/context already closed
                    break
            if self._stop.is_set():
                self.failed.emit("Đã hủy phiên đăng nhập.")
            elif time.monotonic() >= deadline:
                self.failed.emit("Hết thời gian chờ đăng nhập.")
            else:
                self.succeeded.emit()
        except Exception as exc:  # noqa: BLE001 - surface error to the GUI
            self.failed.emit(str(exc))
        finally:
            session.close()
