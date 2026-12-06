"""Image loading and preprocessing helpers (OpenCV based)."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np


class ImageLoadError(RuntimeError):
    pass


def load_image(path: str | Path) -> np.ndarray:
    image = cv2.imread(str(path))
    if image is None:
        raise ImageLoadError(f"Không đọc được ảnh: {path}")
    return image


def resize_max_side(image: np.ndarray, max_side_px: int) -> np.ndarray:
    if max_side_px <= 0:
        return image
    height, width = image.shape[:2]
    longest = max(height, width)
    if longest <= max_side_px:
        return image
    scale = max_side_px / float(longest)
    return cv2.resize(
        image,
        (max(1, int(width * scale)), max(1, int(height * scale))),
        interpolation=cv2.INTER_AREA,
    )


def to_enhanced_gray(image: np.ndarray) -> np.ndarray:
    gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    return clahe.apply(gray)


def crop(image: np.ndarray, box: tuple[float, float, float, float]) -> np.ndarray:
    """Crop an image using a clamped (x0, y0, x1, y1) box."""

    height, width = image.shape[:2]
    x0, y0, x1, y1 = box
    x0 = max(0, min(int(round(x0)), width - 1))
    y0 = max(0, min(int(round(y0)), height - 1))
    x1 = max(x0 + 1, min(int(round(x1)), width))
    y1 = max(y0 + 1, min(int(round(y1)), height))
    return image[y0:y1, x0:x1]


def prepare_region(
    image: np.ndarray,
    box: tuple[float, float, float, float],
    min_height_px: int = 48,
) -> np.ndarray:
    """Crop a region and make it easier for the OCR engine to read."""

    region = crop(image, box)
    if region.size == 0:
        return region

    gray = to_enhanced_gray(region)
    if gray.shape[0] < min_height_px:
        scale = min_height_px / max(1.0, float(gray.shape[0]))
        gray = cv2.resize(
            gray,
            (max(1, int(gray.shape[1] * scale)), max(1, int(gray.shape[0] * scale))),
            interpolation=cv2.INTER_CUBIC,
        )
    return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)


def prepare_region_variants(
    image: np.ndarray,
    box: tuple[float, float, float, float],
    variants: int = 2,
) -> list[np.ndarray]:
    """Return a few differently enhanced crops of the same region.

    Handwritten digits are sensitive to contrast and scale, so a valid phone
    number can appear only in one variant.  Keeping the number of variants low
    matters for RAM/CPU on 3 GB machines.
    """

    region = crop(image, box)
    if region.size == 0:
        return []

    gray = region if region.ndim == 2 else cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
    prepared: list[np.ndarray] = []

    # Variant 0: the previous single-variant behaviour.
    prepared.append(prepare_region(image, box))

    if variants >= 2:
        # Variant 1: stronger local contrast + upscale short crops.  This is what
        # recovers "0912345678" / "0384920175" from the tight phone ROI.
        enhanced = cv2.createCLAHE(clipLimit=3.0, tileGridSize=(8, 8)).apply(gray)
        min_height = 96
        if enhanced.shape[0] < min_height:
            scale = min_height / max(1.0, float(enhanced.shape[0]))
            enhanced = cv2.resize(
                enhanced,
                (
                    max(1, int(enhanced.shape[1] * scale)),
                    max(1, int(enhanced.shape[0] * scale)),
                ),
                interpolation=cv2.INTER_CUBIC,
            )
        prepared.append(cv2.cvtColor(enhanced, cv2.COLOR_GRAY2BGR))

    return prepared
