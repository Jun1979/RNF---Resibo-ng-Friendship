"""The webcam photo fix (enhance.webcam): brighter, truer colour, less grain, crisper edges, same size, never raises."""
import os
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, os.path.dirname(__file__))
import enhance  # noqa: E402


def webcam_like(seed=1):
    """A soft, dim, grainy, blue-tinted picture of a face and a shirt, like a cheap webcam gives."""
    rng = np.random.default_rng(seed)
    base = Image.new("RGB", (960, 540), (120, 110, 100))
    d = ImageDraw.Draw(base)
    d.ellipse([380, 110, 580, 370], fill=(200, 160, 130))
    d.rectangle([340, 370, 620, 540], fill=(40, 60, 140))
    for x in range(0, 960, 40):
        d.line([(x, 0), (x, 100)], fill=(230, 230, 230), width=3)
    a = np.asarray(base.filter(ImageFilter.GaussianBlur(2.5)), dtype=np.float32) * 0.55 + [0, 5, 25]
    a += rng.normal(0, 8, a.shape)
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


def edge_strength(im):
    g = np.asarray(im.convert("L"), dtype=np.float32)
    return float(np.abs(np.diff(g[20:90, :], axis=1)).max(axis=1).mean())


def test_dim_soft_grainy_photo_gets_better():
    src = webcam_like()
    out = enhance.webcam(src)
    assert out.size == src.size and out.mode == "RGB"
    s, o = np.asarray(src, dtype=float), np.asarray(out, dtype=float)
    assert o.mean() > s.mean() * 1.25, "brighter"
    cast_before = (s[..., 2].mean() - s[..., 0].mean()) / s.mean()
    cast_after = (o[..., 2].mean() - o[..., 0].mean()) / o.mean()
    assert cast_after < cast_before * 0.7, "less blue tint"
    flat_s, flat_o = s[460:530, 30:280], o[460:530, 30:280]
    assert flat_o.std() / flat_o.mean() < flat_s.std() / flat_s.mean(), "less grain in flat areas"
    assert edge_strength(out) > edge_strength(src) * 1.3, "crisper edges"


def test_good_photo_is_not_wrecked():
    good = Image.new("RGB", (640, 480), (128, 128, 128))
    ImageDraw.Draw(good).ellipse([200, 100, 440, 380], fill=(210, 170, 140))
    out = enhance.webcam(good)
    diff = np.abs(np.asarray(out, dtype=float) - np.asarray(good, dtype=float)).mean()
    assert diff < 30


def test_strength_zero_and_odd_inputs_never_raise():
    src = webcam_like(2)
    assert np.array_equal(np.asarray(enhance.webcam(src, 0)), np.asarray(src))
    assert enhance.webcam(Image.new("RGB", (640, 480))).getextrema() == ((0, 0), (0, 0), (0, 0))   # black stays black
    assert enhance.webcam(Image.new("L", (64, 48), 90)).mode == "RGB"
    assert enhance.webcam(Image.new("RGB", (4, 4), 50)).size == (4, 4)
    assert enhance.webcam(webcam_like(3), "bad").size == (960, 540)
