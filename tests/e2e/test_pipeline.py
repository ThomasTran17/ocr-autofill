from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer

from app.services.job_runner import JobRunner
from autofill.browser import BrowserSession
from autofill.service import AutofillService
from parser.handwriting import FormExtraction
from parser.service import ParserService
from shared.models import AppConfig


class FakeGeminiProvider:
    """Deterministic Gemini stand-in for the e2e auto-submit path."""

    name = "gemini"

    def __init__(self, api_key: str, model: str, image_scope: str = "name_crop", batch_size: int = 10, timeout: int = 60, transport=None) -> None:
        self.model = model
        self.image_scope = image_scope
        self.batch_size = batch_size

    def extract(self, images, _prompt):
        return [FormExtraction(name="Nguyễn Văn A", confidence=0.99, provider=self.name, model=self.model) for _ in images]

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

    with BrowserSession(headless=True, profile_dir=str(tmp_path / "profile")) as session:
        service = AutofillService(session)
        service.open(str(html))
        values = {k: (v or "") for k, v in item.fields.items()}
        filled, errors = service.fill(values, config.keys)
        assert errors == [] and filled >= 1
        assert session.page.input_value("#phoneInput") == "0799769482"
        assert session.page.input_value("#fullNameInput") == values["ho_ten"]

        before = session.page.evaluate("() => (typeof studentsData !== 'undefined' ? studentsData.length : -1)")
        ok, message = service.submit(config.target.submit)
        after = session.page.evaluate("() => (typeof studentsData !== 'undefined' ? studentsData.length : -1)")
        assert ok, message
        assert after == before + 1


@pytest.mark.e2e
def test_job_runner_parse_only_writes_outputs(sandbox_dir: Path, project_root: Path, tmp_path: Path):
    if not (sandbox_dir / "resources" / "input_img_need_to_parse.jpeg").exists():
        pytest.skip("Thiếu ảnh sandbox")
    runner = JobRunner(_sandbox_config(project_root, tmp_path, with_target=False))
    runner.run()
    assert runner.job_dir is not None
    assert (runner.job_dir / "result.json").exists()
    assert (runner.job_dir / "status.json").exists()
    assert (runner.job_dir / "job.log").exists()
    assert runner.status.state == "done"
    assert runner.result.items[0].fields["so_dien_thoai"] == "0799769482"


@pytest.mark.e2e
def test_job_runner_auto_submit(sandbox_dir: Path, project_root: Path, tmp_path: Path, monkeypatch):
    html = sandbox_dir / "resources" / "phieu-khao-sat-tay-do.html"
    if not (sandbox_dir / "resources" / "input_img_need_to_parse.jpeg").exists() or not html.exists():
        pytest.skip("Thiếu ảnh hoặc form sandbox")

    app = QCoreApplication.instance() or QCoreApplication([])
    config = _sandbox_config(project_root, tmp_path, with_target=True)
    config.target.url = str(html)
    config.runtime.auto_submit = True
    config.runtime.confidence_threshold = 0.0
    monkeypatch.setattr("parser.handwriting.service.GeminiProvider", FakeGeminiProvider)
    config.handwriting.gemini.enabled = True
    config.handwriting.gemini.api_key = "test-key"
    config.handwriting.gemini.batch_size = 1

    runner = JobRunner(config)
    loop = QEventLoop()
    runner.finished.connect(loop.quit)
    QTimer.singleShot(90_000, loop.quit)
    runner.start()
    loop.exec()
    runner.wait(5000)

    assert runner.isFinished() and runner.status.state == "done"
    assert runner.result.summary.get("submitted") == 1
    assert runner.result.items[0].status == "submitted"
    app.processEvents()


@pytest.mark.e2e
def test_job_runner_manual_review_submits_edited_values(sandbox_dir: Path, project_root: Path, tmp_path: Path):
    html = sandbox_dir / "resources" / "phieu-khao-sat-tay-do.html"
    if not (sandbox_dir / "resources" / "input_img_need_to_parse.jpeg").exists() or not html.exists():
        pytest.skip("Thiếu ảnh hoặc form sandbox")

    app = QCoreApplication.instance() or QCoreApplication([])
    config = _sandbox_config(project_root, tmp_path, with_target=True)
    config.target.url = str(html)
    config.runtime.auto_submit = False

    runner = JobRunner(config)
    reviewed: list[dict[str, str]] = []

    def on_waiting_review(item) -> None:
        reviewed.append(dict(item.fields))
        runner.resolve_decision(True, {"ho_ten": "Nguyễn Văn A", "so_dien_thoai": "0912345678"})

    runner.waiting_review.connect(on_waiting_review)
    loop = QEventLoop()
    runner.finished.connect(loop.quit)
    QTimer.singleShot(90_000, loop.quit)
    runner.start()
    loop.exec()
    runner.wait(5000)

    assert runner.isFinished() and reviewed and runner.status.state == "done"
    assert runner.result.summary.get("submitted") == 1
    assert runner.result.items[0].status == "submitted"
    assert runner.result.items[0].fields["so_dien_thoai"] == "0912345678"
    assert "Duyệt" in (runner.job_dir / "job.log").read_text(encoding="utf-8")
    app.processEvents()
