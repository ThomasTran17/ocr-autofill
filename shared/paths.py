"""Filesystem helpers that work both from source and from a frozen build."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def app_root() -> Path:
    """Return the folder owning user data (config, output, browser profile)."""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


def resolve_data_path(value: str | os.PathLike[str]) -> Path:
    """Resolve a user-configured path relative to the application root."""
    path = Path(value).expanduser()
    return path if path.is_absolute() else (app_root() / path).resolve()


def atomic_write_json(path: Path, payload: dict) -> None:
    """Atomically write JSON via a temporary sibling file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
