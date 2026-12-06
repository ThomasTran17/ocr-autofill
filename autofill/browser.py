"""Playwright browser session management."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from shared.paths import resolve_data_path


def resolve_url(url: str) -> str:
    """Convert a local path/relative path to a file:// URL; keep web URLs as-is."""

    value = (url or "").strip()
    if not value:
        return value
    if value.startswith(("http://", "https://", "file://")):
        return value
    path = Path(value).expanduser()
    if not path.is_absolute() and not path.exists():
        path = resolve_data_path(value)
    if path.exists():
        return path.resolve().as_uri()
    return value


class BrowserSession:
    """A persistent Chromium context driven by Playwright.

    Playwright's automation does not move the real OS mouse/keyboard, so it can
    run in the background. ``headless=False`` is used for picking elements.
    """

    def __init__(
        self,
        headless: bool = True,
        profile_dir: str = ".browser_profile",
    ) -> None:
        self.headless = headless
        self.profile_dir = profile_dir
        self._playwright = None
        self._context = None
        self._page = None

    @property
    def page(self):
        if self._page is None:
            raise RuntimeError("BrowserSession chưa được start().")
        return self._page

    def start(self) -> None:
        if self._context is not None:
            return
        from playwright.sync_api import sync_playwright

        profile = resolve_data_path(self.profile_dir)
        profile.mkdir(parents=True, exist_ok=True)

        args = ["--disable-dev-shm-usage"]
        if os.name != "nt":
            # Required in many Linux containers; harmless on regular desktops.
            args.append("--no-sandbox")

        self._playwright = sync_playwright().start()
        last_error: Exception | None = None
        # A browser profile briefly stays locked after the login window closes;
        # a couple of retries make "login then start job" seamless.
        for attempt in range(3):
            try:
                self._context = self._playwright.chromium.launch_persistent_context(
                    user_data_dir=str(profile),
                    headless=self.headless,
                    args=args,
                )
                break
            except Exception as exc:  # noqa: BLE001 - retry profile lock
                last_error = exc
                if attempt < 2:
                    time.sleep(1.0)
        if self._context is None:
            self._playwright.stop()
            self._playwright = None
            assert last_error is not None
            raise last_error

        self._context.set_default_timeout(10000)
        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
        self._page.on("dialog", self._on_dialog)

    @staticmethod
    def _on_dialog(dialog: Any) -> None:
        try:
            dialog.accept()
        except Exception:  # noqa: BLE001 - dialog may already be handled
            pass

    def goto(self, url: str) -> None:
        resolved = resolve_url(url)
        if not resolved:
            raise ValueError("Chưa cấu hình URL trang đích.")
        self.page.goto(resolved, wait_until="domcontentloaded")

    def close(self) -> None:
        try:
            if self._context is not None:
                try:
                    self._context.close()
                except Exception:  # noqa: BLE001 - user may have closed the window
                    pass
        finally:
            self._context = None
            self._page = None
            if self._playwright is not None:
                try:
                    self._playwright.stop()
                except Exception:  # noqa: BLE001 - driver may already be gone
                    pass
                self._playwright = None

    def __enter__(self) -> "BrowserSession":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
