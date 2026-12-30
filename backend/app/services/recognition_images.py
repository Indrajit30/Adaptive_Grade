"""Bounded rendering and optional mild variants; called only inside the PDF worker."""

import base64
import hashlib
import math

import pymupdf


def packed(pixmap):
    png = pixmap.tobytes("png")
    if len(png) > 24 * 1024**2:
        raise ValueError("Recognition image exceeds the output limit")
    return {
        "png": base64.b64encode(png).decode(),
        "sha256": hashlib.sha256(png).hexdigest(),
        "width": pixmap.width,
        "height": pixmap.height,
    }


def render(page, *, bbox=None, dpi=300, max_pixels=12000000):
    if not 72 <= dpi <= 300 or not 10000 <= max_pixels <= 12000000:
        raise ValueError("Recognition rendering exceeds the configured limits")
    box = bbox or (0, 0, 1, 1)
    x0, y0, x1, y1 = box
    if not (0 <= x0 < x1 <= 1 and 0 <= y0 < y1 <= 1):
        raise ValueError("Invalid recognition bounds")
    clip = pymupdf.Rect(
        x0 * page.rect.width,
        y0 * page.rect.height,
        x1 * page.rect.width,
        y1 * page.rect.height,
    )
    if not math.isfinite(clip.get_area()) or clip.get_area() <= 0:
        raise ValueError("Invalid recognition geometry")
    scale = min(
        dpi / 72, math.sqrt(max_pixels / clip.get_area()), 6000 / max(clip.width, clip.height)
    )
    # Leave a small margin for raster rounding so the cap is strict.
    scale *= 0.999
    original = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip, alpha=False)
    if original.width * original.height > max_pixels or min(original.width, original.height) < 8:
        raise ValueError("Recognition image is too large or too small")
    gray = pymupdf.Pixmap(pymupdf.csGRAY, original)
    samples = gray.samples_mv
    stride = max(1, len(samples) // 100000)
    histogram = [0] * 256
    for value in samples[::stride]:
        histogram[value] += 1
    count = sum(histogram)
    mean = sum(i * n for i, n in enumerate(histogram)) / count
    contrast = math.sqrt(sum(n * (i - mean) ** 2 for i, n in enumerate(histogram)) / count)
    flags = ["ORIENTATION_AND_LAYOUT_REVIEW_REQUIRED", "IMAGE_QUALITY_NOT_CALIBRATED"]
    if scale * 72 < dpi - 1:
        flags.append("RENDER_RESOLUTION_CAPPED")
    if contrast < 12:
        flags.append("LOW_CONTRAST_REVIEW_REQUIRED")
    if mean < 70:
        flags.append("DARK_PAGE_REVIEW_REQUIRED")
    # A comparison variant, never a replacement and never selected automatically for recognition.
    gray.gamma_with(0.9)
    return {
        "renderer": "recognition-render-v1",
        "page": page.number + 1,
        "bbox": list(box),
        "requested_dpi": dpi,
        "effective_dpi": round(scale * 72, 2),
        "original": packed(original),
        "variant": {
            **packed(gray),
            "method": "grayscale-gamma-0.9",
            "validated_improvement": False,
        },
        "quality": {"mean_luminance": round(mean, 2), "luminance_stddev": round(contrast, 2)},
        "flags": flags,
    }
