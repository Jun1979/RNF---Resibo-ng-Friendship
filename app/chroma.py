"""Green screen (chroma key) for the Event photo booth: fully offline, numpy only (OpenCV not needed).

How it works: for a green cloth the "screen strength" of a pixel is G - max(R, B) (for a blue cloth B - max(R, G)),
divided by the same number for the cloth colour. A pixel that is as strongly green as the cloth is background (cut
out), skin / hair / clothes are far below it and stay. Shadows on the cloth are a little weaker, which is what the
tolerance is for; "Calibrate" measures the empty cloth and sets the tolerance so the whole cloth is removed.

Edges: a soft ramp (softness), a small speckle clean-up (thin hair is kept), and "despill", which takes the
green tint off hair and shoulders that the cloth reflected onto the person; on the soft edge itself all the green
is taken off, so no green rim is left on the new background.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageFilter

DEFAULT_COLOR = (40, 170, 70)        # a typical green photo cloth seen by a webcam
MIN_STRENGTH = 30                     # a key colour weaker than this is not a usable green / blue screen


@dataclass(frozen=True)
class Params:
    color: tuple = DEFAULT_COLOR      # the cloth colour (RGB)
    tolerance: int = 50               # 0..100: more = removes darker / weaker parts of the cloth too
    softness: int = 30                # 0..100: width of the soft edge
    spill: int = 60                   # 0..100: how much green tint is taken off the person

    @staticmethod
    def from_settings(s: dict) -> "Params":
        return Params(tuple(int(x) for x in s["chroma_color"]), int(s["chroma_tolerance"]),
                      int(s["chroma_softness"]), int(s["chroma_spill"]))


def channel(color) -> int:
    """Which channel the cloth is strong in: 1 = green, 2 = blue (0 = red is allowed but unusual)."""
    return int(np.argmax(np.asarray(color[:3], dtype=np.int32)))


def strength(arr: np.ndarray, ch: int) -> np.ndarray:
    """Screen strength per pixel: the cloth channel minus the larger of the other two (float32, can be negative)."""
    others = [c for c in range(3) if c != ch]
    return arr[..., ch] - np.maximum(arr[..., others[0]], arr[..., others[1]])


def key_strength(color) -> float:
    a = np.asarray(color[:3], dtype=np.float32)[None, None, :]
    return float(strength(a, channel(color))[0, 0])


def usable(color) -> bool:
    try:
        return len(color) == 3 and all(0 <= int(c) <= 255 for c in color) and key_strength(color) >= MIN_STRENGTH
    except (TypeError, ValueError):
        return False


def ramp(p: Params) -> tuple[float, float]:
    """(lo, hi) of the strength ratio: <= lo is the person, >= hi is the cloth, soft in between."""
    hi = min(0.95, max(0.08, 1.0 - p.tolerance / 100.0))
    width = 0.03 + p.softness / 100.0 * 0.45
    return max(0.0, hi - width), hi


def alpha(img: Image.Image, p: Params) -> Image.Image:
    """"L" picture, same size: 255 = person (keep), 0 = cloth (replace), soft in between."""
    rgb = img.convert("RGB")
    arr = np.asarray(rgb, dtype=np.float32)
    ks = max(float(MIN_STRENGTH), key_strength(p.color))
    ratio = strength(arr, channel(p.color)) / ks
    lo, hi = ramp(p)
    a = np.clip((hi - ratio) / max(1e-3, hi - lo), 0.0, 1.0)          # 1 = person
    a = a * a * (3 - 2 * a)                                           # smoothstep: a cleaner edge than a straight line
    m = Image.fromarray((a * 255 + 0.5).astype(np.uint8), "L")
    m = m.filter(ImageFilter.MedianFilter(3))                         # lone noisy pixels on the cloth / in the face
    return m.filter(ImageFilter.GaussianBlur(max(0.6, rgb.width / 1200)))


def despill(img: Image.Image, p: Params, matte: Image.Image | None = None) -> Image.Image:
    """Take the cloth's colour cast off the person (the green glow on hair, ears and shoulders)."""
    if p.spill <= 0:
        return img.convert("RGB")
    arr = np.asarray(img.convert("RGB"), dtype=np.float32)
    ch = channel(p.color)
    others = [c for c in range(3) if c != ch]
    cap = np.maximum(arr[..., others[0]], arr[..., others[1]])
    extra = np.maximum(0.0, arr[..., ch] - cap)
    k = p.spill / 100.0
    if matte is not None:                                             # strongest at the edge, lighter inside the person
        a = np.asarray(matte, dtype=np.float32) / 255.0
        edge = 1.0 - np.abs(2 * a - 1)                                # 1 on the soft edge, 0 deep inside / outside
        edge = np.clip(edge * 2.0, 0.0, 1.0)
        k = k * 0.7 + (1.0 - k * 0.7) * edge
    out = arr.copy()
    out[..., ch] = arr[..., ch] - k * extra
    return Image.fromarray(np.clip(out + 0.5, 0, 255).astype(np.uint8), "RGB")


def cut(img: Image.Image, p: Params) -> tuple[Image.Image, Image.Image]:
    """(despilled picture, alpha) ready for segment.composite()."""
    m = alpha(img, p)
    return despill(img, p, m), m


class CalibrationError(ValueError):
    """Message is safe to show in the admin screen."""


def calibrate(img: Image.Image) -> dict:
    """Measure the EMPTY cloth: its colour and a tolerance that removes all of it (shadows included)."""
    rgb = img.convert("RGB")
    rgb.thumbnail((480, 480))
    arr = np.asarray(rgb, dtype=np.float32)
    h, w = arr.shape[:2]
    mid = arr[int(h * .1):int(h * .9), int(w * .1):int(w * .9)].reshape(-1, 3)
    med = np.median(mid, axis=0)
    ch = channel(med)
    if ch == 0:
        raise CalibrationError("This does not look like a green or blue cloth. Point the camera at the empty cloth.")
    s = strength(mid[None], ch)[0]
    cloth = mid[s > MIN_STRENGTH * 0.5]
    share = len(cloth) / max(1, len(mid))
    if share < 0.6:
        raise CalibrationError("Most of the picture is not the cloth. Step out of the view so the camera sees only the "
                               "empty cloth, then try again.")
    color = tuple(int(round(v)) for v in np.median(cloth, axis=0))
    if key_strength(color) < MIN_STRENGTH:
        raise CalibrationError("The cloth color is too weak (too dark or too pale). Add light on the cloth and try again.")
    ratio = strength(cloth[None], ch)[0] / key_strength(color)
    p2 = float(np.percentile(ratio, 2))                               # the darkest folds and shadows of the cloth
    hi = max(0.1, min(0.9, p2 * 0.85))
    tol = int(round((1.0 - hi) * 100))
    return {"color": list(color), "tolerance": max(10, min(90, tol)), "cloth_share": round(share, 3),
            "even": round(float(np.percentile(ratio, 50) - p2), 3)}


def checker(size: tuple[int, int], cell: int = 16) -> Image.Image:
    """Grey checkerboard, the usual 'see-through' picture for the admin preview."""
    w, h = size
    y, x = np.mgrid[0:h, 0:w]
    v = np.where(((x // cell) + (y // cell)) % 2 == 0, 205, 160).astype(np.uint8)
    return Image.fromarray(np.dstack([v, v, v]), "RGB")
