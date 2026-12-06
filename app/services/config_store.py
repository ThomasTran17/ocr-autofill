"""Load/save the app configuration and provide sensible MVP defaults."""

from __future__ import annotations

import os
from pathlib import Path

from shared.models import (
    AppConfig,
    HandwritingConfig,
    InputTarget,
    KeyConfig,
    OllamaConfig,
    GeminiConfig,
    ParseRule,
    RuntimeConfig,
    SourceConfig,
    SubmitTarget,
    TargetConfig,
)
from shared.paths import app_root

PROJECT_ROOT = app_root()
DEFAULT_CONFIG_PATH = Path(
    os.environ.get("OCR_AUTOFILL_CONFIG", PROJECT_ROOT / "configs" / "config.json")
).expanduser()
EXAMPLE_CONFIG_PATH = PROJECT_ROOT / "configs" / "config.example.json"


def default_config() -> AppConfig:
    """Default MVP config (2 fields from the spec)."""

    return AppConfig(
        version=1,
        profile_name="default",
        source=SourceConfig(image_folder="", recursive=False),
        target=TargetConfig(
            url="",
            url_pattern="",
            # The submit button is always configured from the target UI (picker)
            # instead of being hardcoded in the app.
            submit=SubmitTarget(),
        ),
        runtime=RuntimeConfig(
            auto_submit=False,
            headless=False,
            ocr_engine="rapidocr",
            language=["vi", "en"],
            max_image_side_px=1600,
            confidence_threshold=0.75,
            browser_profile_dir=".browser_profile",
            output_dir="output",
        ),
        handwriting=HandwritingConfig(
            # Gemini (cloud, name crop only) is the primary name reader and the
            # only source allowed to auto-submit; it stays disabled until the
            # user adds a key.
            gemini=GeminiConfig(enabled=False),
            # Local Ollama is an offline fallback for names; its results always
            # require a human review.
            ollama=OllamaConfig(enabled=True),
        ),
        keys=[
            KeyConfig(
                key="ho_ten",
                label="Họ tên",
                image_label="Họ và tên",
                enabled=True,
                required=True,
                input=InputTarget(selector="#fullNameInput", xpath="//*[@id='fullNameInput']"),
                parse=ParseRule(
                    value_position="right",
                    postprocess=["trim", "normalize_spaces"],
                    value_type="name",
                    roi=[0.03, 0.20, 0.95, 0.33],
                ),
            ),
            KeyConfig(
                key="so_dien_thoai",
                label="Số điện thoại",
                image_label="SĐT HỌC SINH",
                enabled=True,
                required=True,
                input=InputTarget(selector="#phoneInput", xpath="//*[@id='phoneInput']"),
                parse=ParseRule(
                    value_position="below",
                    postprocess=["trim", "normalize_phone"],
                    value_type="phone",
                ),
            ),
        ],
    )


class ConfigStore:
    def __init__(self, path: str | Path = DEFAULT_CONFIG_PATH) -> None:
        self.path = Path(path)

    def load(self) -> AppConfig:
        if self.path.exists():
            try:
                return AppConfig.load(self.path)
            except Exception:  # noqa: BLE001 - fall back to defaults if corrupted
                return default_config()
        return default_config()

    def save(self, config: AppConfig) -> None:
        config.save(self.path)
