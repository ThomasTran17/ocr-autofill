from __future__ import annotations

import os

import shared.paths as paths


def test_configure_bundled_playwright_uses_app_folder(tmp_path, monkeypatch):
    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    monkeypatch.setattr(paths, "app_root", lambda: tmp_path)
    bundle = tmp_path / "playwright-browsers"
    bundle.mkdir()

    result = paths.configure_bundled_playwright()

    assert result == bundle
    assert os.environ["PLAYWRIGHT_BROWSERS_PATH"] == str(bundle)


def test_configure_bundled_playwright_respects_existing_env(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(tmp_path / "custom"))
    monkeypatch.setattr(paths, "app_root", lambda: tmp_path)
    (tmp_path / "playwright-browsers").mkdir()

    result = paths.configure_bundled_playwright()

    assert result is None
    assert os.environ["PLAYWRIGHT_BROWSERS_PATH"] == str(tmp_path / "custom")
