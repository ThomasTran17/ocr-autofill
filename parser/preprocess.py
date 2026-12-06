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
    h, w = image.shape[:2]
    longest = max(h, w)
    if longest <= max_side_px:
        return image
    scale = max_side_px / float(longest)
    return cv2.resize(image, (max(1, int(w * scale)), max(1, int(h * scale))), interpolation=cv2.INTER_AREA)


def crop(image: np.ndarray, box: tuple[float, float, float, float]) -> np.ndarray:
    h, w = image.shape[:2]
    x0, y0, x1, y1 = box
    x0 = max(0, min(int(round(x0)), w - 1))
    y0 = max(0, min(int(round(y0)), h - 1))
    x1 = max(x0 + 1, min(int(round(x1)), w))
    y1 = max(y0 + 1, min(int(round(y1)), h))
    return image[y0:y1, x0:x1]


def _enhance_upscale(gray: np.ndarray, clip_limit: float, min_height: int) -> np.ndarray:
    enhanced = cv2.createCLAHE(clipLimit=clip_limit, tileGridSize=(8, 8)).apply(gray)
    if enhanced.shape[0] < min_height:
        scale = min_height / max(1.0, float(enhanced.shape[0]))
        enhanced = cv2.resize(
            enhanced,
            (max(1, int(enhanced.shape[1] * scale)), max(1, int(enhanced.shape[0] * scale))),
            interpolation=cv2.INTER_CUBIC,
        )
    return cv2.cvtColor(enhanced, cv2.COLOR_GRAY2BGR)


def prepare_region(
    image: np.ndarray, box: tuple[float, float, float, float], min_height_px: int = 48
) -> np.ndarray:
    region = crop(image, box)
    if region.size == 0:
        return region
    gray = region if region.ndim == 2 else cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
    return _enhance_upscale(gray, clip_limit=2.0, min_height=min_height_px)


def prepare_region_variants(
    image: np.ndarray, box: tuple[float, float, float, float], variants: int = 2
) -> list[np.ndarray]:
    region = crop(image, box)
    if region.size == 0:
        return []
    gray = region if region.ndim == 2 else cv2.cvtColor(region, cv2.COLOR_BGR2GRAY)
    out = [_enhance_upscale(gray, clip_limit=2.0, min_height=48)]
    if variants >= 2:
        out.append(_enhance_upscale(gray, clip_limit=3.0, min_height=96))
    return out
