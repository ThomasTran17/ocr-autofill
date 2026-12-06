#!/usr/bin/env python3
"""Assemble an offline bundle: PyInstaller app + Ollama runtime + model blobs.

This script does not download anything.  Put an Ollama CPU binary and the model
blobs on the build machine first (``ollama pull glm-ocr:q8_0``), then run:

    python scripts/build_linux.sh
    python scripts/build_offline_bundle.py \\
        --app-dist dist/OCR-Autofill \\
        --ollama-bin /usr/local/bin/ollama \\
        --models-dir ~/.ollama/models \\
        --platform linux --archive

The resulting folder is self-contained: ``OCR-Autofill/ollama/ollama`` is
auto-detected at runtime, a private ``ollama serve`` is started with
``OLLAMA_MODELS`` pointing at the bundled blobs, and the server is stopped when
the job releases the parser.
"""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import sys
import tarfile
from pathlib import Path

def _dir_size(path: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += (Path(root) / name).stat().st_size
            except OSError:
                continue
    return total


def _human(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def _copy_tree(source: Path, target: Path) -> None:
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(source, target)


def _default_browser_dirs(platform: str) -> list[Path]:
    home = Path.home()
    candidates: list[Path] = []
    if platform == "windows":
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            candidates.append(Path(local) / "ms-playwright")
    elif platform == "linux":
        candidates.append(home / ".cache" / "ms-playwright")
    candidates.append(home / ".cache" / "ms-playwright")
    return candidates


def _resolve_browsers(value: str, platform: str) -> Path | None:
    if value.strip():
        path = Path(value).expanduser().resolve()
        return path if path.is_dir() else None
    for candidate in _default_browser_dirs(platform):
        if candidate.is_dir():
            return candidate
    return None


def _write_launcher(stage: Path, platform: str) -> None:
    if platform == "windows":
        launcher = stage / "run.bat"
        launcher.write_text(
            "@echo off\r\n"
            'cd /d "%~dp0OCR-Autofill"\r\n'
            "start \"\" OCR-Autofill.exe\r\n",
            encoding="utf-8",
        )
        return
    launcher = stage / "run.sh"
    launcher.write_text(
        "#!/usr/bin/env bash\n"
        'set -euo pipefail\n'
        'cd "$(dirname "$0")/OCR-Autofill"\n'
        'exec ./OCR-Autofill "$@"\n',
        encoding="utf-8",
    )
    launcher.chmod(launcher.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _write_readme(stage: Path, platform: str) -> None:
    run = "run.bat" if platform == "windows" else "./run.sh"
    (stage / "README-OFFLINE.txt").write_text(
        "OCR Autofill — bản offline\n"
        "=========================\n\n"
        f"Chạy: {run}\n\n"
        "- Ứng dụng tự khởi động Ollama bundled trên cổng trong config\n"
        "  (mặc định 11434) với model blobs đi kèm.\n"
        "- Không cần cài Ollama hoặc Internet; chỉ cần Playwright Chromium\n"
        "  đã được đóng gói/cài sẵn để dùng autofill.\n"
        "- Nếu máy đã có Ollama đang chạy, app sẽ dùng server đó thay vì\n"
        "  khởi động bản bundled.\n\n"
        "Dữ liệu người dùng (configs/, output/, .browser_profile/) được tạo\n"
        "cạnh file chạy và không bị ghi đè khi cập nhật.\n",
        encoding="utf-8",
    )


def _write_linux_installer(stage: Path) -> None:
    installer = stage / "install.sh"
    installer.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'here="$(cd "$(dirname "$0")" && pwd)"\n'
        'prefix="${PREFIX:-$HOME/.local/share/ocr-autofill}"\n'
        'mkdir -p "$prefix"\n'
        'cp -a "$here/OCR-Autofill/." "$prefix/"\n'
        'chmod +x "$prefix/OCR-Autofill" 2>/dev/null || true\n'
        'chmod +x "$prefix/ollama/ollama" 2>/dev/null || true\n'
        'apps="$HOME/.local/share/applications"\n'
        'mkdir -p "$apps"\n'
        'cat > "$apps/ocr-autofill.desktop" <<EOF\n'
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=OCR Autofill\n"
        'Exec="$prefix/OCR-Autofill"\n'
        "Terminal=false\n"
        "Categories=Utility;\n"
        "EOF\n"
        'echo "Đã cài vào $prefix"\n'
        'echo "Chạy: $prefix/OCR-Autofill"\n',
        encoding="utf-8",
    )
    installer.chmod(
        installer.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH
    )


def _archive(stage: Path, platform: str) -> Path:
    archive = stage.parent / f"OCR-Autofill-{platform}.tar.gz"
    with tarfile.open(archive, "w:gz") as handle:
        handle.add(stage, arcname=stage.name)
    return archive


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-dist", default="dist/OCR-Autofill")
    parser.add_argument("--ollama-bin", required=True)
    parser.add_argument("--models-dir", default=str(Path.home() / ".ollama" / "models"))
    parser.add_argument(
        "--playwright-browsers",
        default="",
        help="Thư mục Chromium của Playwright (mặc định tự dò cache hệ thống).",
    )
    parser.add_argument(
        "--no-browsers",
        action="store_true",
        help="Bỏ qua Chromium (dùng khi chỉ test đóng gói).",
    )
    parser.add_argument("--output", default="dist/offline")
    parser.add_argument(
        "--platform",
        choices=["auto", "linux", "windows"],
        default="auto",
    )
    parser.add_argument("--archive", action="store_true")
    parser.add_argument(
        "--max-size-gb",
        type=float,
        default=4.0,
        help="Cảnh báo nếu bundle vượt ngưỡng này.",
    )
    args = parser.parse_args(argv)

    platform = args.platform
    if platform == "auto":
        platform = "windows" if sys.platform == "win32" else "linux"

    app_dist = Path(args.app_dist).expanduser().resolve()
    ollama_bin = Path(args.ollama_bin).expanduser().resolve()
    models_dir = Path(args.models_dir).expanduser().resolve()
    output = Path(args.output).expanduser().resolve()

    if not app_dist.is_dir():
        print(f"Không thấy app dist: {app_dist}", file=sys.stderr)
        print("Chạy scripts/build_linux.sh hoặc scripts/build_windows.ps1 trước.", file=sys.stderr)
        return 2
    if not ollama_bin.is_file():
        print(f"Không thấy Ollama binary: {ollama_bin}", file=sys.stderr)
        return 2
    if not models_dir.is_dir():
        print(f"Không thấy thư mục model: {models_dir}", file=sys.stderr)
        print("Chạy `ollama pull glm-ocr:q8_0` trước khi đóng gói.", file=sys.stderr)
        return 2

    stage = output / platform
    app_target = stage / "OCR-Autofill"
    print(f"Đang copy app → {app_target}")
    _copy_tree(app_dist, app_target)

    ollama_target = app_target / "ollama"
    ollama_target.mkdir(parents=True, exist_ok=True)
    binary_name = "ollama.exe" if platform == "windows" else "ollama"
    shutil.copy2(ollama_bin, ollama_target / binary_name)
    if platform != "windows":
        (ollama_target / binary_name).chmod(0o755)

    models_target = ollama_target / "models"
    print(f"Đang copy model blobs → {models_target}")
    _copy_tree(models_dir, models_target)

    browsers = (
        None
        if args.no_browsers
        else _resolve_browsers(args.playwright_browsers, platform)
    )
    if args.no_browsers:
        print("Bỏ qua Chromium (--no-browsers).")
    elif browsers is None:
        print(
            "Cảnh báo: không tìm thấy Chromium của Playwright. Autofill sẽ cần "
            "Internet hoặc cài browser trên máy đích.",
            file=sys.stderr,
        )
    else:
        browsers_target = app_target / "playwright-browsers"
        print(f"Đang copy Chromium → {browsers_target}")
        _copy_tree(browsers, browsers_target)

    _write_launcher(stage, platform)
    _write_readme(stage, platform)
    if platform == "linux":
        _write_linux_installer(stage)

    total = _dir_size(stage)
    print(f"Bundle: {stage}")
    print(f"Kích thước: {_human(total)}")
    if total > args.max_size_gb * 1024**3:
        print(
            f"Cảnh báo: bundle vượt {args.max_size_gb:.1f} GB. "
            "Kiểm tra model blobs (có thể còn model khác trong thư mục).",
            file=sys.stderr,
        )

    if args.archive:
        archive = _archive(stage, platform)
        print(f"Archive: {archive} ({_human(archive.stat().st_size)})")

    print("\nBước tiếp theo:")
    if platform == "windows":
        print("  - Tạo installer bằng Inno Setup: packaging/windows/installer.iss")
    else:
        print("  - Chạy ./install.sh (hoặc ./run.sh để chạy trực tiếp)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
