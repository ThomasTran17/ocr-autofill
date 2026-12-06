from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer

from app.services.job_runner import JobRunner
from autofill.browser import BrowserSession
from autofill.service import AutofillService
from parser.service import ParserService
from shared.models import AppConfig


class _FakeOllamaHandler(BaseHTTPRequestHandler):
    """Minimal Ollama API so the e2e test exercises the real client path."""

    def do_POST(self) -> None:  # noqa: N802 - http.server API
        length = int(self.headers.get("Content-Length", "0") or 0)
        body = self.rfile.read(length) if length else b"{}"
        if self.path == "/api/chat":
            payload = json.loads(body or b"{}")
            images = (payload.get("messages") or [{}])[0].get("images") or []
            rows = [
                {
                    "index": index,
                    "ho_va_ten": "Nguyễn Văn A",
                    "sdt_hoc_sinh": "0912345678",
                    "confidence": 0.99,
                }
                for index in range(len(images))
            ]
            response = {
                "message": {
                    "content": json.dumps({"results": rows}, ensure_ascii=False)
                }
            }
        else:
            response = {"done": True}
        data = json.dumps(response, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802 - http.server API
        if self.path == "/api/version":
            response = {"version": "fake"}
        elif self.path == "/api/tags":
            response = {"models": [{"name": "glm-ocr:q8_0"}]}
        else:
            response = {}
        data = json.dumps(response).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:  # silence test output
        return


@pytest.fixture
def fake_ollama(monkeypatch):
    import parser.handwriting.ollama as ollama_module

    # Force the HTTP client path even if the optional package is installed.    monkeypatch.setattr(ollama_module, "_ollama", None)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeOllamaHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


class FakeGeminiProvider:
    """Deterministic Gemini stand-in for the e2e auto-submit path."""

    name = "gemini"

    def __init__(
        self,
        api_key: str,
        model: str,
        image_scope: str = "name_crop",
        batch_size: int = 10,
        timeout: int = 60,
        transport=None,
    ) -> None:
        self.model = model
        self.image_scope = image_scope
        self.batch_size = batch_size

    def extract(self, images, prompt):
        from parser.handwriting import FormExtraction

        return [
            FormExtraction(
                name="Nguyễn Văn A",
                confidence=0.99,
                provider=self.name,
                model=self.model,
            )
            for _ in images
        ]

    def test_connection(self) -> str:
        return "OK"

    def release(self) -> None:
        return None


def _sandbox_config(project_root: Path, tmp_path: Path, *, with_target: bool) -> AppConfig:
    config = AppConfig.load(project_root / "configs" / "config.example.json")
    config.source.image_folder = str(project_root / "sandbox" / "resources")
    config.runtime.headless = True
    config.runtime.output_dir = str(tmp_path / "output")
    config.runtime.browser_profile_dir = str(tmp_path / "profile")
    # Keep e2e deterministic: never call a real Ollama/Gemini server that a
    # developer may have running.  Tests that need a provider point it at the
    # fake HTTP server explicitly.
    config.handwriting.ollama.enabled = False
    config.handwriting.ollama.manage_sidecar = False
    config.handwriting.gemini.enabled = False
    if not with_target:
        config.target.url = ""
    return config


@pytest.mark.e2e
def test_parse_fill_submit_sandbox(sandbox_dir: Path, project_root: Path, tmp_path: Path):
    image = sandbox_dir / "resources" / "input_img_need_to_parse.jpeg"
    html = sandbox_dir / "resources" / "phieu-khao-sat-tay-do.html"
    if not image.exists() or not html.exists():
        pytest.skip("Thiếu ảnh hoặc form sandbox")

    config = _sandbox_config(project_root, tmp_path, with_target=True)
    item = ParserService(config).parse_image(image)

    assert item.status == "parsed"
    assert item.fields["so_dien_thoai"] == "0799769482"
    assert item.fields["ho_ten"]

    with BrowserSession(
        headless=True, profile_dir=str(tmp_path / "profile")
    ) as session:
        service = AutofillService(session)
        service.open(str(html))

        values = {key: (value or "") for key, value in item.fields.items()}
        filled, errors = service.fill(values, config.keys)
        assert errors == []
        assert filled >= 1
        assert session.page.input_value("#phoneInput") == "0799769482"
        assert session.page.input_value("#fullNameInput") == values["ho_ten"]

        before = session.page.evaluate(
            "() => (typeof studentsData !== 'undefined' ? studentsData.length : -1)"
        )
        ok, message = service.submit(config.target.submit)
        after = session.page.evaluate(
            "() => (typeof studentsData !== 'undefined' ? studentsData.length : -1)"
        )

        assert ok, message
        assert after == before + 1


@pytest.mark.e2e
def test_job_runner_parse_only_writes_outputs(
    sandbox_dir: Path, project_root: Path, tmp_path: Path
):
    image_dir = sandbox_dir / "resources"
    if not (image_dir / "input_img_need_to_parse.jpeg").exists():
        pytest.skip("Thiếu ảnh sandbox")

    config = _sandbox_config(project_root, tmp_path, with_target=False)
    runner = JobRunner(config)
    runner.run()

    assert runner.job_dir is not None
    assert (runner.job_dir / "result.json").exists()
    assert (runner.job_dir / "status.json").exists()
    assert (runner.job_dir / "job.log").exists()
    assert runner.status.state == "done"
    assert len(runner.result.items) == 1
    assert runner.result.items[0].fields["so_dien_thoai"] == "0799769482"


@pytest.mark.e2e
def test_job_runner_auto_submit(
    sandbox_dir: Path,
    project_root: Path,
    tmp_path: Path,
    fake_ollama: str,
    monkeypatch,
):
    image_dir = sandbox_dir / "resources"
    html = image_dir / "phieu-khao-sat-tay-do.html"
    if not (image_dir / "input_img_need_to_parse.jpeg").exists() or not html.exists():
        pytest.skip("Thiếu ảnh hoặc form sandbox")

    app = QCoreApplication.instance() or QCoreApplication([])
    config = _sandbox_config(project_root, tmp_path, with_target=True)
    config.target.url = str(html)
    config.runtime.auto_submit = True
    config.runtime.confidence_threshold = 0.0
    # Only a trusted cloud reading may auto-submit.  Replace the Gemini provider
    # with a deterministic fake so no real API key/network is needed.
    monkeypatch.setattr(
        "parser.handwriting.service.GeminiProvider", FakeGeminiProvider
    )
    config.handwriting.ollama.enabled = False
    config.handwriting.gemini.enabled = True
    config.handwriting.gemini.api_key = "test-key"
    config.handwriting.gemini.image_scope = "name_crop"
    config.handwriting.gemini.batch_size = 1

    runner = JobRunner(config)
    loop = QEventLoop()
    runner.finished.connect(loop.quit)
    QTimer.singleShot(90_000, loop.quit)
    runner.start()
    loop.exec()
    runner.wait(5000)

    assert runner.isFinished()
    assert runner.status.state == "done"
    assert runner.result.summary.get("submitted") == 1
    assert runner.result.items[0].status == "submitted"
    app.processEvents()


@pytest.mark.e2e
def test_job_runner_manual_review_submits_edited_values(
    sandbox_dir: Path, project_root: Path, tmp_path: Path
):
    image_dir = sandbox_dir / "resources"
    html = image_dir / "phieu-khao-sat-tay-do.html"
    if not (image_dir / "input_img_need_to_parse.jpeg").exists() or not html.exists():
        pytest.skip("Thiếu ảnh hoặc form sandbox")

    app = QCoreApplication.instance() or QCoreApplication([])
    config = _sandbox_config(project_root, tmp_path, with_target=True)
    config.target.url = str(html)
    config.runtime.auto_submit = False

    runner = JobRunner(config)
    reviewed: list[dict[str, str]] = []

    def on_waiting_review(item) -> None:
        reviewed.append(dict(item.fields))
        runner.resolve_decision(
            True,
            {"ho_ten": "Nguyễn Văn A", "so_dien_thoai": "0912345678"},
        )

    runner.waiting_review.connect(on_waiting_review)

    loop = QEventLoop()
    runner.finished.connect(loop.quit)
    QTimer.singleShot(90_000, loop.quit)
    runner.start()
    loop.exec()
    runner.wait(5000)

    assert runner.isFinished()
    assert reviewed, "GUI không nhận được tín hiệu chờ duyệt"
    assert runner.status.state == "done"
    assert runner.result.summary.get("submitted") == 1

    item = runner.result.items[0]
    assert item.status == "submitted"
    assert item.fields["so_dien_thoai"] == "0912345678"
    assert "Duyệt" in (runner.job_dir / "job.log").read_text(encoding="utf-8")
    app.processEvents()
