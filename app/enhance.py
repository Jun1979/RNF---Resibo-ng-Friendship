"""Make a webcam photo look like it came from a better camera, on the booth PC (no internet, no AI).

A cheap webcam gives soft, grainy, dim pictures with a colour cast. Next to the crisp backgrounds, frames and covers
that shows at once. `webcam()` fixes what can be fixed without changing the person:
  1. grain: smooth flat areas only, first (edges such as eyes, hair and lips keep their detail)
  2. brightness range: stretch the darkest and brightest parts a little (never a big jump)
  3. colour cast: a mild grey-world white balance (gains kept close to 1)
  4. dim photos: lift the mid tones gently
  5. sharpness: a fine sharpen on the edges, then a wide soft one for depth ("clarity")
  6. colour: a small saturation lift
It never raises: on any problem the photo comes back as it was. Size and mode stay the same (RGB).
"""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageFilter

MAX_GAIN = 1.6          # levels stretch at most this much
WB_LIMIT = 0.18         # white balance moves each colour at most 18 %


def _levels(a: np.ndarray, strength: float) -> np.ndarray:
    """Pull a grey black point down to black and a dull white point up, a little. A photo that already uses the
    whole range is left almost as it is."""
    luma = a @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    lo, hi = np.percentile(luma, [0.6, 99.4])
    if hi - lo < 0.08:                         # flat or black picture: nothing sensible to stretch
        return a
    black, white = min(float(lo), 0.10), max(float(hi), 0.85)
    gain = min(MAX_GAIN, 0.97 / (white - black))
    out = (a - black) * gain + 0.015
    return a + (np.clip(out, 0, 1) - a) * strength


def _white_balance(a: np.ndarray, strength: float) -> np.ndarray:
    luma = a.mean(axis=2)
    mask = (luma > 0.08) & (luma < 0.92)       # ignore black and blown-out parts
    if mask.sum() < 100:
        return a
    means = a[mask].mean(axis=0)
    grey = float(means.mean())
    if grey <= 0.02:
        return a
    gains = np.clip(grey / np.maximum(means, 1e-3), 1 - WB_LIMIT, 1 + WB_LIMIT)
    gains = 1 + (gains - 1) * 0.7 * strength   # only part of the way: warm venue light may be wanted
    return np.clip(a * gains, 0, 1)


def _lift(a: np.ndarray, strength: float) -> np.ndarray:
    mean = float(a.mean())
    if mean >= 0.42 or mean <= 0.03:
        return a
    target = 0.44
    gamma = np.log(target) / np.log(mean)
    gamma = max(0.62, min(1.0, gamma))
    gamma = 1 + (gamma - 1) * strength
    return np.power(np.clip(a, 0, 1), gamma)


def _denoise(img: Image.Image, strength: float) -> Image.Image:
    """Smooth only where the picture is flat (grain); edges stronger than the grain keep their detail."""
    soft = img.filter(ImageFilter.GaussianBlur(1.6))
    a, b = np.asarray(img, dtype=np.float32) / 255.0, np.asarray(soft, dtype=np.float32) / 255.0
    hp = (a - b).mean(axis=2)
    sigma = max(0.004, float(np.median(np.abs(hp))) / 0.6745)          # how grainy this camera is
    detail = np.abs(a - b).max(axis=2)
    detail = np.asarray(Image.fromarray((np.clip(detail * 2, 0, 1) * 255).astype(np.uint8))
                        .filter(ImageFilter.GaussianBlur(2.0)), dtype=np.float32) / 255.0 / 2
    keep = np.clip((detail - 1.6 * sigma) / (2.5 * sigma), 0, 1)[..., None]   # 1 = edge (keep), 0 = grain (smooth)
    mix = 1 - (1 - keep) * min(1.0, 0.9 * strength)
    out = b + (a - b) * mix
    return Image.fromarray((np.clip(out, 0, 1) * 255 + 0.5).astype(np.uint8), "RGB")


def _sharpen(img: Image.Image, strength: float) -> Image.Image:
    side = max(img.size)
    fine = img.filter(ImageFilter.UnsharpMask(radius=max(1.0, side / 900), percent=int(110 * strength), threshold=6))
    return fine.filter(ImageFilter.UnsharpMask(radius=max(6, side // 90), percent=int(22 * strength), threshold=2))


def _saturate(a: np.ndarray, k: float) -> np.ndarray:
    grey = a.mean(axis=2, keepdims=True)
    return np.clip(grey + (a - grey) * k, 0, 1)


def webcam(img: Image.Image, strength: float = 1.0) -> Image.Image:
    """A cleaner, sharper, better lit copy of a webcam photo (same size, RGB). Never raises."""
    try:
        strength = max(0.0, min(1.0, float(strength)))
        src = img.convert("RGB")
        if strength <= 0 or min(src.size) < 16:
            return src
        src = _denoise(src, strength)                  # grain first, so the brightening below does not grow it
        a = np.asarray(src, dtype=np.float32) / 255.0
        a = _levels(a, strength)
        a = _white_balance(a, strength)
        a = _lift(a, strength)
        out = Image.fromarray((np.clip(a, 0, 1) * 255 + 0.5).astype(np.uint8), "RGB")
        out = _sharpen(out, strength)
        a = np.asarray(out, dtype=np.float32) / 255.0
        a = _saturate(a, 1 + 0.08 * strength)
        return Image.fromarray((a * 255 + 0.5).astype(np.uint8), "RGB")
    except Exception:      # noqa: BLE001 - a photo that cannot be improved is still a photo
        try:
            return img.convert("RGB")
        except Exception:  # noqa: BLE001
            return img
