"""The offline face finder (BlazeFace short-range weights, run with numpy). No photo of a real person is used:
the faces here are famous public-domain paintings from the booth's own Masterpiece Me set."""
import os
import sys
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
import facefind  # noqa: E402

PAINTINGS = Path(__file__).resolve().parent.parent / "content" / "masterpieces"


def test_model_loads_and_gives_896_anchors():
    f = facefind.default()
    assert f.available()
    reg, cls = f.raw(np.full((128, 128, 3), 128, np.uint8))
    assert reg.shape == (896, 16) and cls.shape == (896,)
    assert np.isfinite(reg).all() and np.isfinite(cls).all()


def test_no_face_in_a_plain_or_noisy_picture():
    f = facefind.default()
    assert f.find(Image.new("RGB", (640, 480), (20, 30, 40))) == []
    noise = np.random.default_rng(1).integers(0, 256, (480, 640, 3), dtype=np.uint8)
    assert f.biggest(Image.fromarray(noise)) is None


def test_finds_the_face_in_a_painting_with_eyes_above_the_mouth():
    f = facefind.default()
    img = Image.open(PAINTINGS / "rembrandt-self-portrait.jpg").convert("RGB")
    face = f.biggest(img)
    assert face is not None and face.score > 0.5
    x0, y0, x1, y1 = face.box
    assert 0 <= x0 < x1 <= img.width and 0 <= y0 < y1 <= img.height
    assert face.eye_l[0] < face.eye_r[0]
    assert face.mouth[1] > max(face.eye_l[1], face.eye_r[1])
    assert face.eye_gap > 20
    # the same face is found in a small copy of the picture
    small = img.resize((img.width // 3, img.height // 3))
    face2 = f.biggest(small)
    assert face2 is not None and abs(face2.box[0] * 3 - x0) < 40


def test_a_missing_model_file_means_not_available(tmp_path):
    f = facefind.FaceFinder(tmp_path / "nope.npz")
    assert not f.available()
    assert f.biggest(Image.new("RGB", (64, 64))) is None
