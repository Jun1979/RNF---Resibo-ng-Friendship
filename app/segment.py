"""Person cut-out for the Event photo booth (background remover / changer, magazine cover studio look).

Runs MediaPipe's small selfie-segmentation model (Apache-2.0, see THIRD_PARTY.md), converted to ONNX
(tools/convert_selfie_seg.py), with OpenCV's cv2.dnn: no extra package, no internet. Where OpenCV or the model file
is missing, available() is False and the booth simply does not offer the background feature.

The model only sees a 256 x 256 picture, so on its own its edge is soft and blobby, and a light rim of the old wall
shows around the head when the person is put on a new colour. The "clean" cut (the default, admin setting
cut_quality) fixes most of that offline:
  1. a second look: the model runs again on a close crop around the person, so the person fills its 256 x 256 view
     (about 2 to 3 times finer detail on the head and shoulders)
  2. edge snapping: a guided filter lines the soft mask up with the real edges of the camera picture (hair, ears,
     shoulders), at full resolution
  3. stray bits of the background that the model took for a person (a poster, a chair) are dropped, and the edge is
     pulled in a little so no wall is left at the rim
The "quick" cut is the old single look (used for the live preview, where speed matters more).
blend.py then takes the wall colour out of the edge pixels and matches the light.
"""
from __future__ import annotations

import threading
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

MODEL = Path(__file__).resolve().parent / "models" / "selfie_seg.onnx"
LO, HI = 0.30, 0.75          # model confidence mapped to alpha 0..1 (a soft edge, not a hard cut)
SIDE = 256                   # the model's picture size
QUALITIES = ("clean", "quick")


def _soft(m: np.ndarray) -> np.ndarray:
    a = np.clip((m - LO) / (HI - LO), 0.0, 1.0)
    return a * a * (3 - 2 * a)                          # smoothstep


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

    def _look(self, rgb: np.ndarray) -> np.ndarray:
        """Model confidence (SIDE x SIDE, 0..1) for an RGB uint8 picture. Caller holds the lock."""
        net = self._load()
        small = self._cv2.resize(rgb, (SIDE, SIDE), interpolation=self._cv2.INTER_AREA)
        net.setInput(small.astype(np.float32)[None] / 255.0)
        return net.forward()[0, 0]

    def alpha(self, img: Image.Image, quality: str = "clean") -> Image.Image:
        """"L" picture, same size as img: 255 = person, 0 = background, soft in between.
        quality "clean" = sharper, cleaner edge (about a tenth of a second more); "quick" = the old fast cut."""
        rgb = img.convert("RGB")
        if quality != "clean":
            return self._quick(rgb)
        arr = np.asarray(rgb)
        with self._lock:
            self._load()
            cv2 = self._cv2
            h, w = arr.shape[:2]
            first = cv2.resize(_soft(self._look(arr)), (w, h), interpolation=cv2.INTER_LINEAR)
            box = _person_box(first)
            if box is None:                                 # nobody in the picture: nothing to cut
                return Image.fromarray((first * 255).astype(np.uint8))
            x0, y0, x1, y1 = box
            second = _soft(self._look(arr[y0:y1, x0:x1]))
        a = np.zeros((h, w), np.float32)
        a[y0:y1, x0:x1] = cv2.resize(second, (x1 - x0, y1 - y0), interpolation=cv2.INTER_LINEAR)
        if (a > 0.5).sum() < 0.6 * (first > 0.5).sum():
            a = first                                       # the close look lost the person (odd pose, very close): keep the first
        a = np.maximum(a, first * _outside(box, h, w))      # people partly outside the crop keep their first look
        a = _keep_people(a, cv2)
        a = snap_edges(arr.astype(np.float32) / 255.0, a, cv2)
        a = _keep_people(a, cv2)
        return Image.fromarray((a * 255 + 0.5).astype(np.uint8))

    def _quick(self, rgb: Image.Image) -> Image.Image:
        with self._lock:
            self._load()
            m = self._look(np.asarray(rgb))
        a = _soft(m)
        big = Image.fromarray((a * 255).astype(np.uint8)).resize(rgb.size, Image.BILINEAR)
        return big.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.GaussianBlur(max(1.0, rgb.width / 400)))


def _person_box(a: np.ndarray, pad: float = 0.12):
    """(x0, y0, x1, y1) around everything that looks like a person, with some room; None when nobody is there."""
    ys, xs = np.nonzero(a > 0.5)
    h, w = a.shape
    if len(ys) < max(50, a.size * 0.002):
        return None
    y0, y1, x0, x1 = int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1
    ph, pw = int((y1 - y0) * pad) + 8, int((x1 - x0) * pad) + 8
    return max(0, x0 - pw), max(0, y0 - ph), min(w, x1 + pw), min(h, y1 + ph)


def _outside(box, h, w) -> np.ndarray:
    m = np.ones((h, w), np.float32)
    x0, y0, x1, y1 = box
    m[y0:y1, x0:x1] = 0.0
    return m


def _keep_people(a: np.ndarray, cv2) -> np.ndarray:
    """Drop small stray bits (a poster, a lamp the model took for a person). Every big part is kept, so groups of
    people and a raised hand stay."""
    n, lab, st, _ = cv2.connectedComponentsWithStats((a > 0.5).astype(np.uint8), 8)
    if n <= 2:
        return a
    areas = st[1:, cv2.CC_STAT_AREA]
    keep = np.zeros(n, bool)
    keep[1:] = areas >= max(areas.max() * 0.06, a.size * 0.003)
    k = max(3, int(max(a.shape) / 60)) | 1
    m = cv2.dilate(keep[lab].astype(np.uint8), np.ones((k, k), np.uint8))
    return a * m


def guided_filter(guide: np.ndarray, p: np.ndarray, r: int, eps: float, cv2) -> np.ndarray:
    """He et al. guided filter with a colour guide: smooths p but keeps the edges of guide. Returns (A, b) per pixel
    so it can be applied to a bigger copy of the guide (fast guided filter)."""
    def mean(x):
        return cv2.boxFilter(x, -1, (2 * r + 1, 2 * r + 1), borderType=cv2.BORDER_REPLICATE)
    mI = mean(guide)
    mp = mean(p)
    cov = np.stack([mean(guide[..., i] * p) for i in range(3)], -1) - mI * mp[..., None]
    var = np.empty(guide.shape[:2] + (3, 3), np.float32)
    for i in range(3):
        for j in range(i, 3):
            var[..., i, j] = var[..., j, i] = mean(guide[..., i] * guide[..., j]) - mI[..., i] * mI[..., j]
    var += eps * np.eye(3, dtype=np.float32)
    A = np.linalg.solve(var, cov[..., None])[..., 0]
    b = mp - (A * mI).sum(-1)
    return np.dstack([mean(A[..., i]) for i in range(3)]), mean(b)


def snap_edges(img: np.ndarray, a: np.ndarray, cv2, work: int = 640) -> np.ndarray:
    """Line the soft mask up with the real edges of the picture (float RGB 0..1), at full resolution."""
    h, w = a.shape
    s = min(1.0, work / max(h, w))
    sw, sh = max(8, int(w * s)), max(8, int(h * s))
    gs = cv2.resize(img, (sw, sh), interpolation=cv2.INTER_AREA)
    ps = cv2.resize(a, (sw, sh), interpolation=cv2.INTER_AREA)
    r = max(3, int(max(sw, sh) / 64))
    A, b = guided_filter(gs, ps, r, 1e-3, cv2)
    A = cv2.resize(A, (w, h), interpolation=cv2.INTER_LINEAR)
    b = cv2.resize(b, (w, h), interpolation=cv2.INTER_LINEAR)
    q = np.clip((A * img).sum(-1) + b, 0.0, 1.0)
    k = max(3, int(max(h, w) / 60)) | 1               # stay near the model's own shape: no new far-away bits
    near = cv2.dilate((a > 0.02).astype(np.uint8), np.ones((k, k), np.uint8)).astype(np.float32)
    near = cv2.GaussianBlur(near, (0, 0), k / 4)
    q *= near
    q = np.clip((q - 0.08) / 0.84, 0.0, 1.0)           # pull the edge in a little: no wall left at the rim
    core = cv2.erode((a > 0.5).astype(np.uint8), np.ones((k, k), np.uint8)).astype(np.float32)
    core = cv2.GaussianBlur(core, (0, 0), k / 4)       # well inside the person: never a hole, even where a light
    return np.maximum(q, core)                          # face or shirt has nearly the wall's colour


def composite(photo: Image.Image, alpha: Image.Image, backdrop: Image.Image, look=None) -> Image.Image:
    """The person from photo on top of backdrop (same size, RGB). look = blend.Look for a natural blend
    (edge clean-up, light match, light wrap, shadow); None = plain paste."""
    import blend
    return blend.place(photo, alpha, backdrop, look)
