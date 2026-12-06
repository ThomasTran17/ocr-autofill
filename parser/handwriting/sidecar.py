"""Start/stop a bundled Ollama server on a private port.

The installer ships an Ollama runtime and pre-pulled model blobs.  When the app
runs from that bundle we start the sidecar ourselves with a small, predictable
memory footprint; when the user already runs ``ollama serve`` (the common
developer setup) we detect it and leave it alone.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from shared.paths import app_root


def _is_local_url(base_url: str) -> bool:
    host = (urlparse(base_url).hostname or "").lower()
    return host in {"127.0.0.1", "localhost", "::1"}


def _reachable(base_url: str, timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(f"{base_url}/api/version", timeout=timeout):
            return True
    except Exception:  # noqa: BLE001 - any failure means "not ready"
        return False


def find_bundled_binary(root: str | Path | None = None) -> Path | None:
    override = os.environ.get("OCR_AUTOFILL_OLLAMA_BIN", "").strip()
    if override:
        path = Path(override).expanduser()
        return path if path.is_file() else None
    root = Path(root) if root is not None else app_root()
    candidates = [
        root / "ollama" / "ollama.exe",
        root / "ollama" / "ollama",
        root / "ollama" / "bin" / "ollama.exe",
        root / "ollama" / "bin" / "ollama",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def bundled_models_dir(root: str | Path | None = None) -> Path:
    override = os.environ.get("OCR_AUTOFILL_OLLAMA_MODELS", "").strip()
    if override:
        return Path(override).expanduser()
    root = Path(root) if root is not None else app_root()
    return root / "ollama" / "models"


class OllamaSidecar:
    """A managed ``ollama serve`` child process."""

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11435",
        binary: str | Path | None = None,
        models_dir: str | Path | None = None,
        startup_timeout: float = 60.0,
        process_factory=None,
        probe=None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.binary = Path(binary) if binary else find_bundled_binary()
        self.models_dir = (
            Path(models_dir) if models_dir else bundled_models_dir()
        )
        self.startup_timeout = startup_timeout
        self._process_factory = process_factory or subprocess.Popen
        self._probe = probe or _reachable
        self.process = None
        # True when we own the process and should stop it on release.
        self.managed = False
        self.message = ""

    def start(self) -> bool:
        if not self.binary or not Path(self.binary).is_file():
            self.message = "Không tìm thấy Ollama bundled."
            return False
        if not _is_local_url(self.base_url):
            self.message = "Ollama không phải server local; không tự quản lý."
            return False
        if self._probe(self.base_url):
            # The user (or another process) already serves this port.
            self.message = "Ollama đã chạy sẵn."
            return True

        port = urlparse(self.base_url).port or 11435
        env = os.environ.copy()
        env.update(
            {
                "OLLAMA_HOST": f"127.0.0.1:{port}",
                "OLLAMA_MODELS": str(self.models_dir),
                "OLLAMA_KEEP_ALIVE": "0",
                "OLLAMA_NUM_PARALLEL": "1",
                "OLLAMA_MAX_LOADED_MODELS": "1",
            }
        )
        kwargs = {
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(
                subprocess, "CREATE_NO_WINDOW", 0
            )
        try:
            self.process = self._process_factory(
                [str(self.binary), "serve"], **kwargs
            )
        except OSError as exc:
            self.message = f"Không khởi động được Ollama: {exc}"
            return False

        deadline = time.monotonic() + self.startup_timeout
        while time.monotonic() < deadline:
            if self._probe(self.base_url):
                self.managed = True
                self.message = "Đã khởi động Ollama bundled."
                return True
            process = self.process
            poll = getattr(process, "poll", None)
            if process is not None and callable(poll) and poll() is not None:
                self.message = "Ollama bundled thoát khi khởi động."
                self.process = None
                return False
            time.sleep(0.5)
        self.stop()
        self.message = "Ollama bundled không sẵn sàng kịp thời."
        return False

    def stop(self) -> None:
        process = self.process
        self.process = None
        self.managed = False
        if process is None:
            return
        try:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        except Exception:  # noqa: BLE001 - best effort shutdown
            pass

    def __enter__(self) -> "OllamaSidecar":
        self.start()
        return self

    def __exit__(self, *_exc) -> None:
        self.stop()


def maybe_start_ollama(config, root: str | Path | None = None) -> OllamaSidecar | None:
    """Start the bundled server only when it is usable.

    Returns ``None`` when the app should simply use an external server or when
    no bundled runtime exists (source checkout, developer machine).
    """

    if not getattr(config, "enabled", False):
        return None
    if not getattr(config, "manage_sidecar", True):
        return None
    if not _is_local_url(config.base_url):
        return None
    if find_bundled_binary(root) is None:
        return None

    sidecar = OllamaSidecar(
        base_url=config.base_url,
        binary=find_bundled_binary(root),
        models_dir=bundled_models_dir(root),
        startup_timeout=float(getattr(config, "startup_timeout_seconds", 60)),
    )
    # An already running external server is left untouched.
    if _reachable(config.base_url):
        return None
    sidecar.start()
    return sidecar
