"""Shared constants for the OCR Autofill app."""

from __future__ import annotations

from enum import Enum


class ItemStatus(str, Enum):
    PENDING = "pending"
    PARSING = "parsing"
    PARSED = "parsed"
    FILLING = "filling"
    FILLED_WAITING_REVIEW = "filled_waiting_review"
    SUBMITTED = "submitted"
    SKIPPED = "skipped"
    ERROR = "error"


class JobState(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING_REVIEW = "waiting_review"
    DONE = "done"
    STOPPED = "stopped"
    ERROR = "error"


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff"}

DEFAULT_MAX_IMAGE_SIDE_PX = 1600
DEFAULT_CONFIDENCE_THRESHOLD = 0.75
DEFAULT_BROWSER_PROFILE_DIR = ".browser_profile"
DEFAULT_OUTPUT_DIR = "output"

POSTPROCESS_OPS = ("trim", "normalize_spaces", "digits_only", "uppercase", "lowercase")
VALUE_POSITIONS = ("right", "below", "right_or_below")
