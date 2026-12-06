"""Runtime environment checks shown on the 'Môi trường' tab."""

from __future__ import annotations

import importlib.metadata
import os
import platform
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from shared.models import AppConfig
from shared.paths import resolve_data_path

MIN_PYTHON = (3, 10)


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str = ""
    hint: str = ""


def _probe_writable(directory: Path) -> tuple[bool, str]:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".ocra_write_", delete=True) as handle:
            handle.write(b"ok")
            handle.flush()
        return True, str(directory)
    except OSError as exc:
        return False, f"{directory}: {exc}"


def _find_chromium() -> Path | None:
    roots: list[Path] = []
    env_path = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if env_path and env_path != "0":
        roots.append(Path(env_path).expanduser())
    home = Path.home()
    if sys.platform.startswith("win") and os.environ.get("LOCALAPPDATA"):
        roots.append(Path(os.environ["LOCALAPPDATA"]) / "ms-playwright")
    elif sys.platform == "darwin":
        roots.append(home / "Library" / "Caches" / "ms-playwright")
    roots.append(home / ".cache" / "ms-playwright")

    patterns = (
        "chromium-*/chrome-linux*/chrome",
        "chromium-*/chrome-win*/chrome.exe",
        "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
        "chromium_headless_shell-*/chrome-headless-shell-linux*/chrome-headless-shell",
    )
    for root in roots:
        if not root.is_dir():
            continue
        for pattern in patterns:
            for candidate in root.glob(pattern):
                if candidate.is_file():
                    return candidate
    return None


def run_environment_checks(config: AppConfig | None = None) -> list[CheckResult]:
    python_ok = sys.version_info >= MIN_PYTHON
    results = [
        CheckResult(
            name="Python",
            ok=python_ok,
            detail=f"{platform.python_version()} ({platform.system()} {platform.machine()})",
            hint="" if python_ok else "Cần Python 3.10 trở lên.",
        )
    ]

    for mod_name, pkg_name, label in (
        ("PySide6", "PySide6", "PySide6 (GUI)"),
        ("cv2", "opencv-python-headless", "OpenCV"),
        ("numpy", "numpy", "NumPy"),
        ("rapidocr_onnxruntime", "rapidocr-onnxruntime", "RapidOCR"),
        ("onnxruntime", "onnxruntime", "ONNXRuntime"),
        ("playwright", "playwright", "Playwright"),
    ):
        try:
            mod = __import__(mod_name)
            ver = getattr(mod, "__version__", "") or importlib.metadata.version(pkg_name)
            results.append(CheckResult(name=label, ok=True, detail=ver or "đã cài đặt"))
        except Exception as exc:  # noqa: BLE001
            results.append(
                CheckResult(name=label, ok=False, detail=str(exc), hint=f"pip install {pkg_name}")
            )

    chromium = _find_chromium()
    results.append(
        CheckResult(
            name="Playwright Chromium",
            ok=chromium is not None,
            detail=str(chromium) if chromium else "Không tìm thấy Chromium",
            hint="" if chromium else "Chạy: playwright install chromium.",
        )
    )

    from app.services.config_store import DEFAULT_CONFIG_PATH

    for label, directory, hint in (
        ("Thư mục cấu hình", DEFAULT_CONFIG_PATH.parent, "Cần quyền ghi để lưu key mapping."),
        ("Thư mục output", resolve_data_path(config.runtime.output_dir if config else "output"), "Cần quyền ghi để lưu output."),
    ):
        ok, detail = _probe_writable(directory)
        results.append(CheckResult(name=label, ok=ok, detail=detail, hint="" if ok else hint))

    folder = (config.source.image_folder if config else "").strip()
    if not folder:
        results.append(CheckResult(name="Thư mục ảnh", ok=True, detail="Chưa cấu hình (sẽ chọn trên màn hình Chạy)."))
    else:
        img_dir = Path(folder).expanduser()
        if not img_dir.is_absolute() and not img_dir.exists():
            img_dir = resolve_data_path(folder)
        exists = img_dir.is_dir()
        results.append(
            CheckResult(
                name="Thư mục ảnh",
                ok=exists,
                detail=str(img_dir),
                hint="" if exists else "Chọn lại thư mục chứa ảnh đầu vào.",
            )
        )
    return results


def failed_checks(results: list[CheckResult]) -> list[CheckResult]:
    return [item for item in results if not item.ok]
