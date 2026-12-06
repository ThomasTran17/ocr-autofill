from __future__ import annotations

from app.services.config_store import default_config
from app.services.environment_check import failed_checks, run_environment_checks


def test_environment_checks_cover_required_components(tmp_path):
    config = default_config()
    config.runtime.output_dir = str(tmp_path / "output")

    results = run_environment_checks(config)
    names = {item.name for item in results}
    assert "Python" in names
    assert "RapidOCR" in names
    assert "Playwright Chromium" in names
    assert "Thư mục output" in names

    output_check = next(item for item in results if item.name == "Thư mục output")
    assert output_check.ok is True
    assert (tmp_path / "output").is_dir()


def test_failed_checks_filters_successes():
    config = default_config()
    results = run_environment_checks(config)
    failures = failed_checks(results)
    assert all(not item.ok for item in failures)
