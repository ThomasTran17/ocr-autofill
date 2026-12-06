"""OCR engine abstraction + RapidOCR implementation.

The parser only depends on the small :class:`OcrEngine` contract, which makes
it easy to swap RapidOCR for Tesseract/PaddleOCR later without touching the
field extraction logic.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol, Sequence

import numpy as np


@dataclass
class OcrBlock:
    text: str
    confidence: float
    box: tuple[float, float, float, float]  # x0, y0, x1, y1

    @property
    def height(self) -> float:
        return max(0.0, self.box[3] - self.box[1])

    @property
    def width(self) -> float:
        return max(0.0, self.box[2] - self.box[0])


@dataclass
class OcrResult:
    blocks: list[OcrBlock] = field(default_factory=list)

    def text(self) -> str:
        return " ".join(block.text for block in self.blocks)


class OcrEngine(Protocol):
    name: str

    def load(self) -> None: ...

    def recognize(self, image: np.ndarray, **options) -> OcrResult: ...


class RapidOcrEngine:
    """CPU-only OCR engine that keeps memory usage low (ONNXRuntime)."""

    name = "rapidocr"

    def __init__(self, text_score: float = 0.2, box_thresh: float = 0.2) -> None:
        self._text_score = text_score
        self._box_thresh = box_thresh
        self._engine = None

    def load(self) -> None:
        if self._engine is None:
            from rapidocr_onnxruntime import RapidOCR

            self._engine = RapidOCR()

    def release(self) -> None:
        """Free the ONNX session; ``recognize`` will lazily reload it."""

        self._engine = None

    def recognize(self, image: np.ndarray, **options) -> OcrResult:
        self.load()
        assert self._engine is not None
        text_score = float(options.get("text_score", self._text_score))
        box_thresh = float(options.get("box_thresh", self._box_thresh))
        raw_result, _elapse = self._engine(
            image, text_score=text_score, box_thresh=box_thresh
        )

        blocks: list[OcrBlock] = []
        for item in raw_result or []:
            try:
                box, text, confidence = item
            except (TypeError, ValueError):
                continue
            if not text:
                continue
            xs = [point[0] for point in box]
            ys = [point[1] for point in box]
            blocks.append(
                OcrBlock(
                    text=str(text),
                    confidence=float(confidence),
                    box=(min(xs), min(ys), max(xs), max(ys)),
                )
            )
        return OcrResult(blocks)


def build_ocr_engine(name: str = "rapidocr") -> OcrEngine:
    normalized = (name or "rapidocr").strip().lower()
    if normalized in {"rapidocr", "rapidocr_onnxruntime", "default"}:
        return RapidOcrEngine()
    raise ValueError(
        f"OCR engine '{name}' chưa được hỗ trợ. Hiện hỗ trợ: rapidocr."
    )


def blocks_to_text(blocks: Sequence[OcrBlock]) -> str:
    return " ".join(block.text for block in blocks)
