#!/usr/bin/env python3
"""Diagnose parser accuracy against a hand-written ground-truth file.

Usage:
    python scripts/diagnose_batch.py
    python scripts/diagnose_batch.py --folder sandbox/batch4 --truth sandbox/batch4/real.md
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from parser.extractor import normalize_match  # noqa: E402
from parser.service import ParserService, collect_images  # noqa: E402
from shared.models import AppConfig  # noqa: E402


def parse_truth(path: Path) -> list[dict[str, str]]:
    text = path.read_text(encoding="utf-8")
    entries: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = re.match(r"^(?:ảnh|anh)\s*(\d+)\s*:?$", line, re.IGNORECASE)
        if match:
            current = {"index": match.group(1)}
            entries.append(current)
            continue
        if current is None:
            continue
        for label, field in (
            ("họ và tên", "name"),
            ("ho va ten", "name"),
            ("số điện thoại", "phone"),
            ("so dien thoai", "phone"),
        ):
            if line.lower().startswith(label):
                value = line.split(":", 1)[1].strip() if ":" in line else ""
                current[field] = value
                break
    return entries


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", default="sandbox/batch4")
    parser.add_argument("--truth", default="")
    parser.add_argument(
        "--config",
        default=str(PROJECT_ROOT / "configs" / "config.example.json"),
        help="Config JSON (handwriting/cloud settings included).",
    )
    args = parser.parse_args()

    folder = Path(args.folder)
    truth_path = Path(args.truth) if args.truth else folder / "real.md"
    if not truth_path.is_file():
        print(f"Không tìm thấy file ground truth: {truth_path}", file=sys.stderr)
        return 2

    truth = parse_truth(truth_path)
    images = collect_images(folder)
    if not images:
        print(f"Không có ảnh trong {folder}", file=sys.stderr)
        return 2

    config = AppConfig.load(args.config) if Path(args.config).is_file() else AppConfig()
    service = ParserService(config)

    phone_ok = 0
    name_ok = 0
    print(f"{'Ảnh':<28} {'Phone':<14} {'Name'}")
    print("-" * 90)

    for index, image in enumerate(images):
        expected = truth[index] if index < len(truth) else {}
        item = service.parse_image(image)
        phone = item.fields.get("so_dien_thoai") or ""
        name = item.fields.get("ho_ten") or ""

        expected_phone = expected.get("phone", "")
        expected_name = expected.get("name", "")
        phone_pass = bool(expected_phone) and phone == expected_phone
        name_pass = bool(expected_name) and normalize_match(name) == normalize_match(
            expected_name
        )
        phone_ok += int(phone_pass)
        name_ok += int(name_pass)

        phone_label = phone if phone_pass else f"{phone or '∅'} (cần {expected_phone})"
        name_label = name if name_pass else f"{name or '∅'} (cần {expected_name})"
        print(f"{image.name:<28} {phone_label:<14} {name_label}")

    service.release()
    total = len(images)
    print("-" * 90)
    print(f"Phone đúng: {phone_ok}/{total}")
    print(f"Name đúng (local/cloud theo config): {name_ok}/{total}")
    return 0 if phone_ok == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
