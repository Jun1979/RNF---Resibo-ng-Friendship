"""Person cut-out for the Event photo booth (background remover / changer).

Runs MediaPipe's small selfie-segmentation model (Apache-2.0, see THIRD_PARTY.md), converted to ONNX
(tools/convert_selfie_seg.py), with OpenCV's cv2.dnn: no extra package, no internet, about 12 ms per
picture on a small 2-core PC. Where OpenCV or the model file is missing, available() is False and the
booth simply does not offer the background feature.
"""
from __future__ import annotations

import threading
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

MODEL = Path(__file__).resolve().parent / "models" / "selfie_seg.onnx"
LO, HI = 0.30, 0.75          # model confidence mapped to alpha 0..1 (a soft edge, not a hard cut)


class Segmenter:
    def __init__(self, path: Path = MODEL):
        self.path = Path(path)
        self._net = None
        self._cv2 = None
        self._lock = threading.Lock()
        self._ok = None

    def available(self) -> bool:
        if self._ok is None:
            try:
                import cv2                                  # noqa: F401
                self._ok = self.path.is_file()
            except Exception:                               # noqa: BLE001
                self._ok = False
        return bool(self._ok)

    def _load(self):
        if self._net is None:
            import cv2
            self._cv2 = cv2
            self._net = cv2.dnn.readNetFromONNX(str(self.path))
        return self._net

    def alpha(self, img: Image.Image) -> Image.Image:
        """"L" picture, same size as img: 255 = person, 0 = background, soft in between."""
        rgb = img.convert("RGB")
        with self._lock:
            net = self._load()
            cv2 = self._cv2
            small = np.asarray(rgb.resize((256, 256), Image.BILINEAR), dtype=np.float32)[None] / 255.0
            net.setInput(small)
            m = net.forward()[0, 0]
        a = np.clip((m - LO) / (HI - LO), 0.0, 1.0)
        a = a * a * (3 - 2 * a)                             # smoothstep
        big = Image.fromarray((a * 255).astype(np.uint8)).resize(rgb.size, Image.BILINEAR)
        return big.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.GaussianBlur(max(1.0, rgb.width / 400)))


def composite(photo: Image.Image, alpha: Image.Image, backdrop: Image.Image) -> Image.Image:
    """The person from photo on top of backdrop (same size, RGB)."""
    p = np.asarray(photo.convert("RGB"), dtype=np.float32)
    b = np.asarray(backdrop.convert("RGB").resize(photo.size, Image.BILINEAR), dtype=np.float32)
    a = (np.asarray(alpha, dtype=np.float32) / 255.0)[..., None]
    return Image.fromarray(np.clip(p * a + b * (1 - a) + 0.5, 0, 255).astype(np.uint8), "RGB")
