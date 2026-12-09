"""Preset colour filters for the customer's digital copy (applied on the booth, nothing is sent anywhere).

Each filter takes and returns an RGB picture. They are plain numpy colour maths, so they run in a fraction of a second
on a small mini PC and give the same result on Windows and Linux.
"""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageFilter

FILTERS = [   # id, label shown on the phone
    ("original", "Original"),
    ("warm", "Warm"),
    ("cool", "Cool"),
    ("bw", "Black & white"),
    ("sepia", "Sepia"),
    ("fade", "Matte fade"),
    ("vivid", "Vivid"),
    ("dreamy", "Dreamy"),
    ("film", "Film"),
    ("rose", "Rose"),
]
IDS = tuple(f for f, _ in FILTERS)
LABELS = dict(FILTERS)


def _f(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("RGB"), dtype=np.float32) / 255.0


def _out(a: np.ndarray) -> Image.Image:
    return Image.fromarray((np.clip(a, 0, 1) * 255 + 0.5).astype(np.uint8), "RGB")


def _sat(a: np.ndarray, k: float) -> np.ndarray:
    g = (a @ np.array([0.299, 0.587, 0.114], dtype=np.float32))[..., None]
    return g + (a - g) * k


def _contrast(a: np.ndarray, k: float) -> np.ndarray:
    return (a - 0.5) * k + 0.5


def _scurve(a: np.ndarray, amount: float) -> np.ndarray:
    s = a * a * (3 - 2 * a)                          # smoothstep
    return a + (s - a) * amount


def apply(img: Image.Image, fid: str, seed: int = 7) -> Image.Image:
    """The picture with filter `fid`. Unknown id or 'original' returns the picture unchanged."""
    if fid not in IDS or fid == "original":
        return img.convert("RGB")
    a = _f(img)
    if fid == "warm":
        a = a * np.array([1.10, 1.02, 0.84], dtype=np.float32)
        a = _sat(a, 1.08) + 0.02
    elif fid == "cool":
        a = a * np.array([0.92, 1.0, 1.1], dtype=np.float32)
        a = _contrast(a, 1.04)
    elif fid == "bw":
        g = (a @ np.array([0.299, 0.587, 0.114], dtype=np.float32))[..., None]
        a = np.repeat(_scurve(_contrast(g, 1.08), 0.5), 3, axis=2)
    elif fid == "sepia":
        m = np.array([[0.393, 0.769, 0.189], [0.349, 0.686, 0.168], [0.272, 0.534, 0.131]], dtype=np.float32)
        a = a @ m.T
    elif fid == "fade":
        a = 0.10 + a * 0.84
        a = _sat(a, 0.85) * np.array([1.02, 1.0, 0.97], dtype=np.float32)
    elif fid == "vivid":
        a = _contrast(_sat(a, 1.4), 1.08)
    elif fid == "dreamy":
        blur = _f(img.convert("RGB").filter(ImageFilter.GaussianBlur(max(2, min(img.size) // 90))))
        a = a * 0.55 + blur * 0.45
        a = _sat(a, 0.9) + 0.05
        a = a * np.array([1.02, 0.99, 1.03], dtype=np.float32)
    elif fid == "film":
        a = _scurve(a, 0.7)
        lum = (a @ np.array([0.299, 0.587, 0.114], dtype=np.float32))[..., None]
        a = a + (1 - lum) * np.array([-0.02, 0.02, 0.05], dtype=np.float32) + lum * np.array([0.05, 0.02, -0.04], dtype=np.float32) * 0.6
        a = _sat(a, 0.92)
        rng = np.random.default_rng(seed)                     # fixed seed: the preview and the download match
        a = a + rng.normal(0, 0.018, a.shape[:2])[..., None].astype(np.float32)
    elif fid == "rose":
        a = a * np.array([1.09, 0.93, 1.03], dtype=np.float32) + np.array([0.03, 0.0, 0.04], dtype=np.float32)
        a = _sat(a, 1.05)
    return _out(a)
