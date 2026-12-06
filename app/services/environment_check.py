"""Runtime environment checks shown on the "Môi trường" screen.

The checks are intentionally read-only (except for a tiny write probe) so they
can run at startup without changing the user's configuration.
"""

from __future__ import annotations

import importlib.metadata
import os
import platform
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from shared.models import AppConfig
from shared.paths import configure_bundled_playwright, resolve_data_path

MIN_PYTHON = (3, 10)


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str = ""
    hint: str = ""


def _package_version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return ""


def _probe_writable(directory: Path) -> tuple[bool, str]:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            dir=directory, prefix=".ocra_write_", delete=True
        ) as handle:
            handle.write(b"ok")
            handle.flush()
        return True, str(directory)
    except OSError as exc:
        return False, f"{directory}: {exc}"


def _playwright_browser_roots() -> list[Path]:
    roots: list[Path] = []
    configure_bundled_playwright()
    env_path = os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if env_path == "0":
        # Playwright's "install into the package" mode.
        try:
            import playwright

            roots.append(
                Path(playwright.__file__).resolve().parent
                / "driver"
                / "package"
                / ".local-browsers"
            )
        except Exception:  # noqa: BLE001 - Playwright not installed
            pass
    elif env_path:
        roots.append(Path(env_path).expanduser())
    home = Path.home()
    if sys.platform.startswith("win"):
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            roots.append(Path(local) / "ms-playwright")
    elif sys.platform == "darwin":
        roots.append(home / "Library" / "Caches" / "ms-playwright")
    roots.append(home / ".cache" / "ms-playwright")
    return roots


def _find_chromium() -> Path | None:
    patterns = (
        "chromium-*/chrome-linux*/chrome",
        "chromium-*/chrome-win*/chrome.exe",
        "chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
        "chromium_headless_shell-*/chrome-headless-shell-linux*/chrome-headless-shell",
    )
    for root in _playwright_browser_roots():
        if not root.is_dir():
            continue
        for pattern in patterns:
            for candidate in root.glob(pattern):
                if candidate.is_file():
                    return candidate
    return None


def run_environment_checks(config: AppConfig | None = None) -> list[CheckResult]:
    results: list[CheckResult] = []

    python_ok = sys.version_info >= MIN_PYTHON
    results.append(
        CheckResult(
            name="Python",
            ok=python_ok,
            detail=f"{platform.python_version()} ({platform.system()} {platform.machine()})",
            hint="" if python_ok else "Cần Python 3.10 trở lên.",
        )
    )

    for module_name, package_name, label in (
        ("PySide6", "PySide6", "PySide6 (GUI)"),
        ("cv2", "opencv-python-headless", "OpenCV"),
        ("numpy", "numpy", "NumPy"),
        ("rapidocr_onnxruntime", "rapidocr-onnxruntime", "RapidOCR"),
        ("onnxruntime", "onnxruntime", "ONNXRuntime"),
        ("playwright", "playwright", "Playwright"),
    ):
        try:
            module = __import__(module_name)
            module_version = getattr(module, "__version__", "") or _package_version(package_name)
            detail = module_version or "đã cài đặt"
            results.append(CheckResult(name=label, ok=True, detail=detail))
        except Exception as exc:  # noqa: BLE001 - report any import failure to the user
            results.append(
                CheckResult(
                    name=label,
                    ok=False,
                    detail=str(exc),
                    hint=f"Cài lại dependency: pip install {package_name}",
                )
            )

    chromium = _find_chromium()
    results.append(
        CheckResult(
            name="Playwright Chromium",
            ok=chromium is not None,
            detail=str(chromium) if chromium else "Không tìm thấy Chromium",
            hint=""
            if chromium
            else "Chạy: playwright install chromium (bắt buộc cho autofill).",
        )
    )

    from app.services.config_store import DEFAULT_CONFIG_PATH

    config_writable, config_detail = _probe_writable(DEFAULT_CONFIG_PATH.parent)
    results.append(
        CheckResult(
            name="Thư mục cấu hình",
            ok=config_writable,
            detail=config_detail,
            hint="" if config_writable else "Cần quyền ghi để lưu key mapping.",
        )
    )

    output_dir = resolve_data_path(config.runtime.output_dir if config else "output")
    output_writable, output_detail = _probe_writable(output_dir)
    results.append(
        CheckResult(
            name="Thư mục output",
            ok=output_writable,
            detail=output_detail,
            hint="" if output_writable else "Cần quyền ghi để lưu result.json/status.json.",
        )
    )

    folder = (config.source.image_folder if config else "").strip()
    if not folder:
        results.append(
            CheckResult(
                name="Thư mục ảnh",
                ok=True,
                detail="Chưa cấu hình (sẽ chọn trên màn hình Chạy).",
            )
        )
    else:
        image_dir = Path(folder).expanduser()
        if not image_dir.is_absolute() and not image_dir.exists():
            image_dir = resolve_data_path(folder)
        exists = image_dir.is_dir()
        results.append(
            CheckResult(
                name="Thư mục ảnh",
                ok=exists,
                detail=str(image_dir),
                hint="" if exists else "Chọn lại thư mục chứa ảnh đầu vào.",
            )
        )

    return results


def failed_checks(results: list[CheckResult]) -> list[CheckResult]:
    return [item for item in results if not item.ok]
