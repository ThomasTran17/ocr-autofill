"""Filesystem helpers that work both from source and from a frozen build."""

from __future__ import annotations

import os
import sys
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    """Return the folder that owns user data (config, output, profile).

    * Running from source: the repository root.
    * Running a PyInstaller build: the folder containing the executable, so
      config/output survive restarts instead of living in ``_MEIPASS``.
    """

    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def resolve_data_path(value: str | os.PathLike[str]) -> Path:
    """Resolve a user-configured path relative to the application root."""

    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    return (app_root() / path).resolve()


def configure_bundled_playwright() -> Path | None:
    """Point Playwright at browsers shipped next to the app, when present.

    The offline installer copies Chromium into ``<app>/playwright-browsers`` so
    autofill works without Internet.  An explicit environment variable always
    wins (useful for developers with a system-wide browser cache).
    """

    if os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip():
        return None
    candidate = app_root() / "playwright-browsers"
    if candidate.is_dir():
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(candidate)
        return candidate
    return None
