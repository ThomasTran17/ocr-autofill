"""CLI kiểm tra môi trường (dùng cho CI hoặc trước khi build).

Usage:
    .venv/bin/python scripts/check_environment.py [--config configs/config.json]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.services.config_store import ConfigStore  # noqa: E402
from app.services.environment_check import failed_checks, run_environment_checks  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Kiểm tra môi trường OCR Autofill")
    parser.add_argument("--config", default="", help="Đường dẫn config JSON (tùy chọn)")
    args = parser.parse_args()

    config = ConfigStore(args.config).load() if args.config else ConfigStore().load()
    results = run_environment_checks(config)

    for result in results:
        status = "OK  " if result.ok else "LỖI "
        print(f"[{status}] {result.name}: {result.detail}")
        if not result.ok and result.hint:
            print(f"        -> {result.hint}")

    failures = failed_checks(results)
    if failures:
        print(f"\n{len(failures)} mục cần xử lý.")
        return 1
    print("\nMôi trường sẵn sàng.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
