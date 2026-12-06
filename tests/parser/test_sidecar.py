from __future__ import annotations

from types import SimpleNamespace

from parser.handwriting.sidecar import (
    OllamaSidecar,
    bundled_models_dir,
    find_bundled_binary,
    maybe_start_ollama,
)


class FakeProcess:
    def __init__(self) -> None:
        self.terminated = False
        self.killed = False
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True

    def wait(self, timeout=None):
        self.returncode = 0
        return 0

    def kill(self) -> None:
        self.killed = True


def test_find_bundled_binary_env_override(tmp_path, monkeypatch):
    binary = tmp_path / "ollama-custom"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("OCR_AUTOFILL_OLLAMA_BIN", str(binary))

    assert find_bundled_binary(tmp_path) == binary


def test_find_bundled_binary_returns_none_without_files(tmp_path):
    assert find_bundled_binary(tmp_path) is None


def test_bundled_models_dir_env_override(tmp_path, monkeypatch):
    monkeypatch.setenv("OCR_AUTOFILL_OLLAMA_MODELS", str(tmp_path / "models"))
    assert bundled_models_dir(tmp_path) == tmp_path / "models"


def test_start_spawns_and_stop_terminates(tmp_path):
    binary = tmp_path / "ollama"
    binary.write_text("", encoding="utf-8")
    calls: list[list[str]] = []
    process = FakeProcess()
    checks = {"count": 0}

    def factory(command, **kwargs):
        calls.append(list(command))
        assert kwargs["env"]["OLLAMA_MODELS"] == str(tmp_path / "models")
        assert kwargs["env"]["OLLAMA_NUM_PARALLEL"] == "1"
        return process

    def probe(_url):
        checks["count"] += 1
        return checks["count"] > 1

    sidecar = OllamaSidecar(
        base_url="http://127.0.0.1:11435",
        binary=binary,
        models_dir=tmp_path / "models",
        process_factory=factory,
        probe=probe,
    )

    assert sidecar.start() is True
    assert sidecar.managed is True
    assert calls == [[str(binary), "serve"]]

    sidecar.stop()
    assert process.terminated is True
    assert sidecar.managed is False
    assert sidecar.process is None


def test_existing_server_is_not_spawned(tmp_path):
    binary = tmp_path / "ollama"
    binary.write_text("", encoding="utf-8")

    def factory(*_args, **_kwargs):  # pragma: no cover - must not be called
        raise AssertionError("must not spawn a second server")

    sidecar = OllamaSidecar(
        binary=binary,
        models_dir=tmp_path / "models",
        process_factory=factory,
        probe=lambda _url: True,
    )

    assert sidecar.start() is True
    assert sidecar.managed is False
    assert sidecar.process is None


def test_missing_binary_is_a_noop(tmp_path):
    sidecar = OllamaSidecar(
        binary=tmp_path / "missing",
        models_dir=tmp_path / "models",
        process_factory=lambda *_a, **_k: None,
        probe=lambda _url: False,
    )

    assert sidecar.start() is False
    assert sidecar.process is None


def test_timeout_stops_process(tmp_path):
    binary = tmp_path / "ollama"
    binary.write_text("", encoding="utf-8")
    process = FakeProcess()

    sidecar = OllamaSidecar(
        binary=binary,
        models_dir=tmp_path / "models",
        startup_timeout=0.0,
        process_factory=lambda *_a, **_k: process,
        probe=lambda _url: False,
    )

    assert sidecar.start() is False
    assert process.terminated is True


def test_maybe_start_skips_when_disabled(tmp_path):
    config = SimpleNamespace(
        enabled=False,
        manage_sidecar=True,
        base_url="http://127.0.0.1:11435",
        startup_timeout_seconds=1,
    )
    assert maybe_start_ollama(config, root=tmp_path) is None


def test_maybe_start_skips_without_bundled_binary(tmp_path):
    config = SimpleNamespace(
        enabled=True,
        manage_sidecar=True,
        base_url="http://127.0.0.1:11435",
        startup_timeout_seconds=1,
    )
    assert maybe_start_ollama(config, root=tmp_path) is None


def test_maybe_start_skips_non_local_url(tmp_path):
    binary = tmp_path / "ollama" / "ollama"
    binary.parent.mkdir(parents=True)
    binary.write_text("", encoding="utf-8")
    config = SimpleNamespace(
        enabled=True,
        manage_sidecar=True,
        base_url="http://example.com:11435",
        startup_timeout_seconds=1,
    )
    assert maybe_start_ollama(config, root=tmp_path) is None
