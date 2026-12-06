"""Provider-agnostic handwriting OCR (Ollama local, Gemini cloud fallback)."""

from parser.handwriting.base import (
    FormExtraction,
    HandwritingError,
    HandwritingProvider,
    NameExtraction,
    QuotaExceeded,
    encode_jpeg,
    load_prompt,
)
from parser.handwriting.service import HandwritingService, quota_snapshot

__all__ = [
    "FormExtraction",
    "HandwritingError",
    "HandwritingProvider",
    "HandwritingService",
    "NameExtraction",
    "QuotaExceeded",
    "encode_jpeg",
    "load_prompt",
    "quota_snapshot",
]
