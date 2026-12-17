"""OpenCV image quality inspection and targeted deskew / contrast correction."""

from __future__ import annotations

import json
from pathlib import Path

import cv2
import numpy as np

try:
    cv2.setNumThreads(1)
except Exception:  # pragma: no cover - defensive for minimal cv2 builds
    pass

PREPROCESS_VERSION = "idp-preprocess-3"
DESKEW_SEARCH_LIMIT = 4.0


def cv2_imread(path: str | Path, flags: int = cv2.IMREAD_COLOR) -> np.ndarray | None:
    """Read an image via NumPy + cv2.imdecode so Unicode Windows paths work."""
    target = Path(path)
    if not target.is_file():
        return None
    try:
        buf = np.fromfile(str(target), dtype=np.uint8)
    except OSError:
        return None
    if buf.size == 0:
        return None
    return cv2.imdecode(buf, flags)


def cv2_imwrite(path: str | Path, image: np.ndarray) -> bool:
    """Write an image via cv2.imencode + ndarray.tofile for Unicode Windows paths."""
    target = Path(path)
    ext = target.suffix or ".png"
    ok, encoded = cv2.imencode(ext, image)
    if not ok:
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        encoded.tofile(str(target))
    except OSError:
        return False
    return True


def _skew_angle(gray: np.ndarray) -> float:
    """Return the corrective OpenCV rotation, not the observed ink tilt."""
    h, w = gray.shape
    scale = min(1.0, 700.0 / max(h, w))
    small = cv2.resize(gray, (max(1, int(w * scale)), max(1, int(h * scale))))
    if not np.any(small < 190):
        return 0.0
    best_angle, best_score = 0.0, -1.0
    steps = int(DESKEW_SEARCH_LIMIT * 2)
    for angle in [x * 0.5 for x in range(-steps, steps + 1)]:
        matrix = cv2.getRotationMatrix2D((small.shape[1] / 2, small.shape[0] / 2), angle, 1.0)
        rotated = cv2.warpAffine(
            small, matrix, (small.shape[1], small.shape[0]),
            flags=cv2.INTER_LINEAR, borderValue=255,
        )
        binary = (rotated < 190).astype(np.uint8)
        row_sums = binary.sum(axis=1).astype(np.float32)
        score = float(np.var(row_sums))
        if score > best_score or (score == best_score and abs(angle) < abs(best_angle)):
            best_angle, best_score = angle, score
    return round(float(best_angle), 1)


def analyze_page(image_or_path: str | Path | np.ndarray) -> dict:
    """Measure skew, contrast, sharpness, ink density, and blank status."""
    if isinstance(image_or_path, np.ndarray):
        image = image_or_path
    else:
        image = cv2_imread(image_or_path)
    if image is None:
        return {"error": "cannot_read_image"}
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    h, w = gray.shape
    ink = gray < 245
    ys, xs = np.where(ink)
    if len(xs):
        x1, x2 = int(xs.min()), int(xs.max())
        y1, y2 = int(ys.min()), int(ys.max())
    else:
        x1 = y1 = 0
        x2, y2 = w - 1, h - 1
    margins = {
        "left": x1, "top": y1,
        "right": w - 1 - x2, "bottom": h - 1 - y2,
    }
    skew = _skew_angle(gray)
    contrast = float(np.std(gray))
    # Compute blur on the ink bounding box (with small padding) so sparse pages
    # with wide white margins are not falsely flagged as PAGE_BLURRY.
    if len(xs):
        pad = 8
        roi = gray[max(0, y1 - pad):min(h, y2 + pad + 1), max(0, x1 - pad):min(w, x2 + pad + 1)]
        blur = float(cv2.Laplacian(roi, cv2.CV_64F).var()) if roi.size else 0.0
    else:
        blur = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    ink_ratio = float((gray < 128).mean())
    # Detect uneven illumination / phone-photo shadows across a 4x4 grid.
    grid_means = [
        float(gray[r * h // 4 : (r + 1) * h // 4, c * w // 4 : (c + 1) * w // 4].mean())
        for r in range(4) for c in range(4)
        if (r + 1) * h // 4 > r * h // 4 and (c + 1) * w // 4 > c * w // 4
    ]
    illum_spread = round(float(max(grid_means) - min(grid_means)), 2) if grid_means else 0.0
    uneven_illumination = illum_spread > 45.0
    return {
        "preprocess_version": PREPROCESS_VERSION,
        "skew_angle_convention": "opencv_corrective_rotation_degrees",
        "width": w,
        "height": h,
        "skew_angle": skew,
        "skew_estimate_saturated": abs(skew) >= DESKEW_SEARCH_LIMIT,
        "deskew_supported": abs(skew) < DESKEW_SEARCH_LIMIT,
        "needs_deskew": abs(skew) >= 1.0,
        "contrast_std": round(contrast, 2),
        "low_contrast": contrast < 25,
        "illumination_spread": illum_spread,
        "uneven_illumination": uneven_illumination,
        "laplacian_variance": round(blur, 2),
        "blurry": blur < 100,
        "ink_ratio": round(ink_ratio, 5),
        "visible_ink_ratio": round(float(ink.mean()), 6),
        "faint_content_only": bool(len(xs) and ink_ratio < 0.003),
        "blank": not bool(len(xs)),
        "ink_bbox": [x1, y1, x2, y2],
        "margins": margins,
        "large_margin": any(
            margins[k] > (w if k in {"left", "right"} else h) * 0.05
            for k in margins
        ),
    }


def write_preprocess_metadata(result: dict, out_path: str | Path) -> None:
    Path(out_path).parent.mkdir(parents=True, exist_ok=True)
    Path(out_path).write_text(
        json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8"
    )


def normalize_shadowed_scan(image: np.ndarray) -> np.ndarray:
    """Remove uneven lighting / phone-photo shadows via background division on luminance."""
    lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
    l_ch, a_ch, b_ch = cv2.split(lab)
    ksize = max(31, (min(image.shape[:2]) // 20) | 1)
    bg = cv2.GaussianBlur(l_ch, (ksize, ksize), 0)
    bg = np.maximum(bg, 1)
    norm_l = np.clip((l_ch.astype(np.float32) / bg.astype(np.float32)) * 245.0, 0, 255).astype(np.uint8)
    norm_l = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(norm_l)
    return cv2.cvtColor(cv2.merge([norm_l, a_ch, b_ch]), cv2.COLOR_LAB2BGR)


def detect_coarse_orientation(gray: np.ndarray) -> int:
    """Return 90 when text lines appear vertical (sideways scan), else 0."""
    h, w = gray.shape
    scale = min(1.0, 600.0 / max(h, w))
    small = cv2.resize(gray, (max(1, int(w * scale)), max(1, int(h * scale))))
    binary = (small < 190).astype(np.uint8)
    if binary.sum() < 50:
        return 0
    horiz_var = float(np.var(binary.sum(axis=1).astype(np.float32)))
    vert_var = float(np.var(binary.sum(axis=0).astype(np.float32)))
    return 90 if vert_var > horiz_var * 2.5 else 0


def preprocess_image(
    image_path: str | Path,
    out_path: str | Path,
    analysis: dict,
) -> str:
    """Apply only corrections that were actually detected (deskew / LAB CLAHE)."""
    image = cv2_imread(image_path)
    if image is None:
        raise FileNotFoundError(image_path)
    if analysis.get("needs_deskew"):
        angle = float(analysis.get("skew_angle", 0.0))
        h, w = image.shape[:2]
        if abs(angle) < DESKEW_SEARCH_LIMIT:
            matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
            image = cv2.warpAffine(
                image, matrix, (w, h),
                flags=cv2.INTER_LINEAR,
                borderMode=cv2.BORDER_CONSTANT,
                borderValue=(255, 255, 255),
            )
    if analysis.get("uneven_illumination"):
        image = normalize_shadowed_scan(image)
    elif analysis.get("low_contrast"):
        lab = cv2.cvtColor(image, cv2.COLOR_BGR2LAB)
        l_channel, a_channel, b_channel = cv2.split(lab)
        l_channel = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(l_channel)
        image = cv2.cvtColor(
            cv2.merge([l_channel, a_channel, b_channel]), cv2.COLOR_LAB2BGR
        )
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if not cv2_imwrite(out_path, image):
        raise OSError(f"cannot write preprocessed image: {out_path}")
    return str(out_path)
