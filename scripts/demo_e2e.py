"""End-to-end demo: parse the sandbox image and fill the sandbox HTML form.

Usage:
    .venv/bin/python scripts/demo_e2e.py

The script exits with a non-zero code if the pipeline fails, so it can be used
as a smoke test in CI/dev machines.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from autofill.browser import BrowserSession  # noqa: E402
from autofill.service import AutofillService  # noqa: E402
from parser.service import ParserService  # noqa: E402
from shared.models import AppConfig  # noqa: E402

SANDBOX = PROJECT_ROOT / "sandbox"
DEFAULT_IMAGE = SANDBOX / "resources" / "input_img_need_to_parse.jpeg"
DEFAULT_HTML = SANDBOX / "resources" / "phieu-khao-sat-tay-do.html"
DEFAULT_CONFIG = PROJECT_ROOT / "configs" / "config.example.json"


def main() -> int:
    parser = argparse.ArgumentParser(description="OCR Autofill end-to-end demo")
    parser.add_argument("--image", default=str(DEFAULT_IMAGE))
    parser.add_argument("--html", default=str(DEFAULT_HTML))
    parser.add_argument("--config", default=str(DEFAULT_CONFIG))
    parser.add_argument("--headful", action="store_true", help="Hiện cửa sổ trình duyệt")
    args = parser.parse_args()

    config = AppConfig.load(args.config)
    image = Path(args.image)
    html = Path(args.html)
    if not image.exists():
        print(f"Không thấy ảnh: {image}")
        return 2
    if not html.exists():
        print(f"Không thấy form HTML: {html}")
        return 2

    print(f"[1/4] Parse ảnh: {image.name}")
    parse_service = ParserService(config)
    item = parse_service.parse_image(image)
    print(json.dumps(item.to_dict(), ensure_ascii=False, indent=2))

    phone = item.fields.get("so_dien_thoai")
    if phone != "0799769482":
        print(f"FAIL: Số điện thoại parse được là {phone!r}, mong đợi '0799769482'")
        return 1

    print("[2/4] Mở form HTML bằng Playwright")
    with BrowserSession(
        headless=not args.headful,
        profile_dir=str(SANDBOX / ".browser_profile"),
    ) as session:
        service = AutofillService(session)
        service.open(str(html))

        values = {key: (value or "") for key, value in item.fields.items()}
        print("[3/4] Điền dữ liệu:", values)
        filled, errors = service.fill(values, config.keys)
        if errors:
            print("FAIL: lỗi điền form:", errors)
            return 1
        print(f"      Đã điền {filled} trường.")

        name_value = session.page.input_value("#fullNameInput")
        phone_value = session.page.input_value("#phoneInput")
        print(f"      UI nhận: name={name_value!r}, phone={phone_value!r}")
        if phone_value != "0799769482":
            print("FAIL: ô phone trên UI không đúng giá trị parse.")
            return 1

        print("[4/4] Submit form")
        before = session.page.evaluate("() => studentsData.length")
        ok, message = service.submit(config.target.submit)
        after = session.page.evaluate("() => studentsData.length")
        print(f"      {message}; records: {before} -> {after}")
        if not ok or after != before + 1:
            print("FAIL: submit không tạo bản ghi mới.")
            return 1

        screenshot = SANDBOX / "e2e_after_submit.png"
        session.page.screenshot(path=str(screenshot), full_page=True)
        print(f"      Screenshot: {screenshot}")

    print("E2E PASS: parse -> fill -> submit hoạt động.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
