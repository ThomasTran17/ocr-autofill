#!/usr/bin/env python3
"""Benchmark handwriting providers on real forms.

Compares full-form vs name-crop scopes (Ollama) or the Gemini name-crop path on
the four sample images, reporting per-image latency, name accuracy and peak
RSS.  Each scope runs in a child process so the RAM numbers are not polluted by
the previous pass.

Examples:
    python scripts/bench_name_ocr.py
    python scripts/bench_name_ocr.py --model glm-ocr:q8_0 --scope both
    python scripts/bench_name_ocr.py --scope full_form --repeat 2
    python scripts/bench_name_ocr.py --provider gemini --gemini-model gemini-3.5-flash-lite
"""

from __future__ import annotations

import argparse
import json
import platform
import re
import resource
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from parser.extractor import normalize_match  # noqa: E402
from parser.service import ParserService, collect_images  # noqa: E402
from shared.models import AppConfig  # noqa: E402

BENCH_MARKER = "BENCH_JSON:"


def parse_truth(path: Path) -> list[dict[str, str]]:
    """Read the small ``real.md`` ground-truth format used by the samples."""

    text = path.read_text(encoding="utf-8")
    entries: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = re.match(r"^(?:ảnh|anh)\s*(\d+)\s*:?$", line, re.IGNORECASE)
        if match:
            current = {}
            entries.append(current)
            continue
        if current is None or ":" not in line:
            continue
        label, value = line.split(":", 1)
        label = normalize_match(label)
        if "ten" in label:
            current["name"] = value.strip()
        elif "thoai" in label or "sdt" in label or "phone" in label:
            current["phone"] = value.strip()
    return entries


def _peak_rss_mb() -> float:
    value = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    # Linux reports KiB, macOS reports bytes.
    if platform.system() == "Darwin":
        value /= 1024 * 1024
    else:
        value /= 1024
    return round(value, 1)


def _load_config(args: argparse.Namespace) -> AppConfig:
    path = Path(args.config)
    config = AppConfig.load(path) if path.is_file() else AppConfig()
    handwriting = config.handwriting
    handwriting.cache_enabled = bool(args.use_cache)
    if args.provider == "gemini":
        handwriting.provider_order = ["gemini"]
        handwriting.ollama.enabled = False
        handwriting.gemini.enabled = True
        handwriting.gemini.image_scope = "name_crop"
        handwriting.gemini.batch_size = max(1, args.batch_size)
        model = args.gemini_model or handwriting.gemini.model
        handwriting.gemini.model = model
    else:
        handwriting.provider_order = ["ollama"]
        handwriting.gemini.enabled = False
        handwriting.ollama.enabled = True
        handwriting.ollama.base_url = args.base_url.rstrip("/")
        handwriting.ollama.model = args.model
        handwriting.ollama.image_scope = args.scope
        handwriting.ollama.batch_size = 1
        model = args.model
    args._resolved_model = model
    # A temp output dir keeps cache/quota writes away from the repo.
    if args.output_dir:
        config.runtime.output_dir = args.output_dir
    else:
        temp_dir = tempfile.mkdtemp(prefix="ocr-autofill-bench-")
        config.runtime.output_dir = temp_dir
        args._temp_output_dir = temp_dir
    return config


def _run_worker(args: argparse.Namespace) -> int:
    config = _load_config(args)
    folder = Path(args.folder)
    truth_path = Path(args.truth) if args.truth else folder / "real.md"
    truth = parse_truth(truth_path) if truth_path.is_file() else []
    images = collect_images(folder)
    if not images:
        print(f"Không có ảnh trong {folder}", file=sys.stderr)
        return 2

    service = ParserService(config)
    rows: list[dict] = []
    started = time.monotonic()
    try:
        for index, image in enumerate(images):
            expected = truth[index] if index < len(truth) else {}
            before = time.monotonic()
            item = service.parse_image(image)
            elapsed = time.monotonic() - before
            name = item.fields.get("ho_ten") or ""
            meta = item.field_meta.get("ho_ten")
            expected_name = expected.get("name", "")
            match = bool(expected_name) and normalize_match(name) == normalize_match(
                expected_name
            )
            rows.append(
                {
                    "image": image.name,
                    "name": name,
                    "expected": expected_name,
                    "match": match,
                    "seconds": round(elapsed, 2),
                    "provider": getattr(meta, "source", "") if meta else "",
                    "confidence": round(getattr(meta, "confidence", 0.0), 2)
                    if meta
                    else 0.0,
                    "needs_review": bool(getattr(meta, "needs_review", False))
                    if meta
                    else True,
                    "notes": getattr(meta, "notes", "") if meta else "",
                }
            )
    finally:
        service.release()
        temp_dir = getattr(args, "_temp_output_dir", "")
        if temp_dir:
            import shutil

            shutil.rmtree(temp_dir, ignore_errors=True)

    times = [row["seconds"] for row in rows]
    summary = {
        "scope": args.scope,
        "provider": args.provider,
        "model": getattr(args, "_resolved_model", args.model),
        "images": len(rows),
        "correct": sum(1 for row in rows if row["match"]),
        "mean_seconds": round(sum(times) / len(times), 2) if times else 0.0,
        "max_seconds": max(times) if times else 0.0,
        "total_seconds": round(time.monotonic() - started, 2),
        "peak_rss_mb": _peak_rss_mb(),
        "handwriting_error": service.handwriting_error or "",
        "rows": rows,
    }
    print(BENCH_MARKER + json.dumps(summary, ensure_ascii=False))
    return 0


def _run_child(args: argparse.Namespace, scope: str) -> dict:
    command = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--worker",
        "--scope",
        "name_crop" if args.provider == "gemini" else scope,
        "--provider",
        args.provider,
        "--folder",
        args.folder,
        "--truth",
        args.truth or str(Path(args.folder) / "real.md"),
        "--config",
        args.config,
        "--model",
        args.model,
        "--gemini-model",
        args.gemini_model,
        "--batch-size",
        str(args.batch_size),
        "--base-url",
        args.base_url,
    ]
    if args.use_cache:
        command.append("--use-cache")
    completed = subprocess.run(
        command,
        cwd=str(PROJECT_ROOT),
        capture_output=True,
        text=True,
        timeout=args.timeout,
    )
    for line in reversed(completed.stdout.splitlines()):
        if line.startswith(BENCH_MARKER):
            return json.loads(line[len(BENCH_MARKER) :])
    raise RuntimeError(
        "Benchmark con thất bại.\n"
        f"stdout:\n{completed.stdout[-2000:]}\n"
        f"stderr:\n{completed.stderr[-2000:]}"
    )


def _print_report(report: dict) -> None:
    print()
    print(
        f"Scope: {report['scope']}  provider: {report.get('provider', 'ollama')}  "
        f"model: {report['model']}  ảnh: {report['images']}"
    )
    print(
        f"{'Ảnh':<16}{'Kết quả':<24}{'Cần':<22}{'Giây':>6}  "
        f"{'Conf':>5}  Review"
    )
    print("-" * 88)
    for row in report["rows"]:
        name = row["name"] or "∅"
        print(
            f"{row['image']:<16}{name[:22]:<24}{(row['expected'] or '∅')[:20]:<22}"
            f"{row['seconds']:>6.2f}  {row['confidence']:>5.2f}  "
            f"{'có' if row['needs_review'] else ''}"
        )
    print("-" * 88)
    print(
        f"Đúng: {report['correct']}/{report['images']}  "
        f"TB: {report['mean_seconds']}s/ảnh  "
        f"Max: {report['max_seconds']}s  "
        f"Peak RSS: {report['peak_rss_mb']} MB"
    )
    if report.get("handwriting_error"):
        print(f"Cảnh báo provider: {report['handwriting_error']}")
    provider = report.get("provider", "ollama")
    if not any(row["provider"] == provider for row in report["rows"]):
        if provider == "gemini":
            print(
                "Không có kết quả từ Gemini. Kiểm tra API key (UI hoặc "
                "GEMINI_API_KEY), model và quota."
            )
        else:
            print(
                "Không có kết quả từ Ollama. Kiểm tra Ollama đang chạy và model đã pull: "
                f"`ollama pull {report['model']}`."
            )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", default="sandbox/batch4")
    parser.add_argument("--truth", default="")
    parser.add_argument("--config", default="configs/config.example.json")
    parser.add_argument("--model", default="glm-ocr:q8_0")
    parser.add_argument(
        "--provider",
        choices=["ollama", "gemini"],
        default="ollama",
        help="Provider handwriting cần benchmark.",
    )
    parser.add_argument(
        "--gemini-model",
        default="",
        help="Model Gemini (mặc định lấy từ config).",
    )
    parser.add_argument("--batch-size", type=int, default=10)
    parser.add_argument("--base-url", default="http://127.0.0.1:11434")
    parser.add_argument(
        "--scope",
        choices=["full_form", "name_crop", "both"],
        default="both",
    )
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--timeout", type=int, default=1200)
    parser.add_argument(
        "--use-cache",
        action="store_true",
        help="Cho phép cache (mặc định tắt để đo latency thật).",
    )
    parser.add_argument("--output-dir", default="")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    folder = Path(args.folder)
    if not folder.is_dir():
        print(f"Không tìm thấy thư mục ảnh: {folder}", file=sys.stderr)
        return 2
    truth_path = Path(args.truth) if args.truth else folder / "real.md"
    if not truth_path.is_file():
        print(f"Không tìm thấy ground truth: {truth_path}", file=sys.stderr)
        return 2

    if args.worker:
        return _run_worker(args)

    scopes = ["full_form", "name_crop"] if args.scope == "both" else [args.scope]
    if args.provider == "gemini":
        scopes = ["name_crop"]
    try:
        for scope in scopes:
            reports = [
                _run_child(args, scope) for _ in range(max(1, args.repeat))
            ]
            report = reports[-1]
            if len(reports) > 1:
                report["mean_seconds"] = round(
                    sum(item["mean_seconds"] for item in reports) / len(reports), 2
                )
                report["max_seconds"] = max(
                    item["max_seconds"] for item in reports
                )
                report["total_seconds"] = round(
                    sum(item["total_seconds"] for item in reports), 2
                )
                report["correct"] = round(
                    sum(item["correct"] for item in reports) / len(reports)
                )
                report["peak_rss_mb"] = max(
                    item["peak_rss_mb"] for item in reports
                )
            _print_report(report)
    except (RuntimeError, subprocess.TimeoutExpired) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
