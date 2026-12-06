#!/usr/bin/env bash
# Build bản portable Linux bằng PyInstaller.
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ -x ".venv/bin/python" ]]; then
  PYTHON=".venv/bin/python"
else
  PYTHON="${PYTHON:-python3}"
fi

if ! "$PYTHON" -c "import PyInstaller" >/dev/null 2>&1; then
  echo "Thiếu PyInstaller. Cài bằng: $PYTHON -m pip install -e '.[dev]'" >&2
  exit 1
fi

"$PYTHON" -m PyInstaller --noconfirm --clean packaging/ocr_autofill.spec

echo
echo "Build xong: dist/OCR-Autofill/"
echo "Trước khi dùng autofill, cài Chromium cho Playwright:"
echo "  .venv/bin/playwright install chromium"
