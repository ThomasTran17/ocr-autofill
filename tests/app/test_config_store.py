from __future__ import annotations

import json
from pathlib import Path

from app.services.config_store import ConfigStore
from shared.models import AppConfig, validate_config


def test_example_config_uses_handwriting_and_validates():
    path = Path(__file__).resolve().parents[2] / "configs" / "config.example.json"
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert "handwriting" in payload
    assert "cloud" not in payload
    assert validate_config(AppConfig.from_dict(payload)) == []


def test_config_store_returns_default_when_missing(tmp_path):
    store = ConfigStore(tmp_path / "config.json")
    config = store.load()
    assert config.profile_name == "default"
    assert {key.key for key in config.keys} == {"ho_ten", "so_dien_thoai"}
    assert validate_config(config) == []


def test_config_store_roundtrip(tmp_path):
    path = tmp_path / "nested" / "config.json"
    store = ConfigStore(path)
    config = store.load()
    config.source.image_folder = str(tmp_path / "images")
    store.save(config)

    assert path.exists()
    loaded = ConfigStore(path).load()
    assert loaded.source.image_folder == str(tmp_path / "images")
    assert loaded.to_dict() == config.to_dict()


def test_config_store_falls_back_on_corrupted_file(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{not valid json", encoding="utf-8")
    config = ConfigStore(path).load()
    assert config.profile_name == "default"
