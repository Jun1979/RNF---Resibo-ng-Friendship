"""Find faces in a photo, offline: where each face is and where its eyes, nose and mouth are.

Runs MediaPipe's small "short range" face detector (BlazeFace, Apache-2.0, see THIRD_PARTY.md) in plain numpy.
The weights were taken out of the model file once (tools/convert_face_detect.py) into app/models/face_detect.npz,
so the booth needs no OpenCV, TensorFlow or MediaPipe for this, and no internet.

What it gives back for each face (all in pixels of the picture that was passed in):
    box          (left, top, right, bottom)
    score        0..1, how sure the model is
    eye_l, eye_r the eye on the LEFT and on the RIGHT side of the picture (as you look at it)
    nose, mouth  the tip of the nose and the middle of the mouth
    ear_l, ear_r the ears, left and right side of the picture

The model sees a 128 x 128 square, so a face must be at least about a tenth of the picture's longer side. When
nothing is found on the whole picture, the middle square is tried once more (a face that is further away).
Speed: about 40 to 80 ms on a small PC (two looks at most).
"""
from __future__ import annotations

import dataclasses
import threading
from pathlib import Path

import numpy as np
from PIL import Image

MODEL = Path(__file__).resolve().parent / "models" / "face_detect.npz"
SIDE = 128
MIN_SCORE = 0.6            # faces below this are not used
NMS_IOU = 0.3

# Layer plan of the short range model: (depthwise layer, 1x1 layer, stride). After each block: skip + relu.
_BLOCKS = [("depthwise_conv2d", "conv2d_1", 1), ("depthwise_conv2d_1", "conv2d_2", 1),
           ("depthwise_conv2d_2", "conv2d_3", 2), ("depthwise_conv2d_3", "conv2d_4", 1),
           ("depthwise_conv2d_4", "conv2d_5", 1), ("depthwise_conv2d_5", "conv2d_6", 2),
           ("depthwise_conv2d_6", "conv2d_7", 1), ("depthwise_conv2d_7", "conv2d_8", 1),
           ("depthwise_conv2d_8", "conv2d_9", 1), ("depthwise_conv2d_9", "conv2d_10", 1),
           ("depthwise_conv2d_10", "conv2d_11", 1), ("depthwise_conv2d_11", "conv2d_12", 2),
           ("depthwise_conv2d_12", "conv2d_13", 1), ("depthwise_conv2d_13", "conv2d_14", 1),
           ("depthwise_conv2d_14", "conv2d_15", 1), ("depthwise_conv2d_15", "conv2d_16", 1)]
_HEAD_AT = 10              # the 16 x 16 head reads the output of block 10 (88 channels); the 8 x 8 head the last block


@dataclasses.dataclass
class Face:
    box: tuple
    score: float
    eye_l: tuple
    eye_r: tuple
    nose: tuple
    mouth: tuple
    ear_l: tuple
    ear_r: tuple

    @property
    def size(self) -> float:
        """Width of the face box in pixels (the biggest face is the one nearest the camera)."""
        return float(self.box[2] - self.box[0])

    @property
    def eye_gap(self) -> float:
        return float(np.hypot(self.eye_r[0] - self.eye_l[0], self.eye_r[1] - self.eye_l[1]))


def _anchors() -> np.ndarray:
    """896 anchor centres (x, y) in 0..1: 16 x 16 cells with 2 anchors, then 8 x 8 cells with 6."""
    out = []
    for grid, per in ((16, 2), (8, 6)):
        for y in range(grid):
            for x in range(grid):
                for _ in range(per):
                    out.append(((x + 0.5) / grid, (y + 0.5) / grid))
    return np.array(out, dtype=np.float32)


_ANCHORS = _anchors()


def _same_pad(x: np.ndarray, k: int, stride: int) -> np.ndarray:
    """TensorFlow "SAME" padding for a C x H x W map (more padding at the bottom / right when it is odd)."""
    _, h, w = x.shape
    def tot(n):
        out = -(-n // stride)
        return max((out - 1) * stride + k - n, 0)
    th, tw = tot(h), tot(w)
    return np.pad(x, ((0, 0), (th // 2, th - th // 2), (tw // 2, tw - tw // 2)))


def _conv_full(x, w, b, stride):
    """Plain convolution. x: C x H x W, w: O x C x k x k."""
    k = w.shape[2]
    xp = _same_pad(x, k, stride)
    c, hp, wp = xp.shape
    ho, wo = (hp - k) // stride + 1, (wp - k) // stride + 1
    cols = np.empty((c, k, k, ho, wo), dtype=np.float32)
    for i in range(k):
        for j in range(k):
            cols[:, i, j] = xp[:, i:i + stride * ho:stride, j:j + stride * wo:stride]
    return np.einsum("ocij,cijhw->ohw", w, cols, optimize=True) + b[:, None, None]


def _conv_dw(x, w, b, stride):
    """Depthwise 3 x 3 convolution. w: C x 1 x 3 x 3."""
    k = w.shape[2]
    xp = _same_pad(x, k, stride)
    _, hp, wp = xp.shape
    ho, wo = (hp - k) // stride + 1, (wp - k) // stride + 1
    out = np.zeros((x.shape[0], ho, wo), dtype=np.float32)
    for i in range(k):
        for j in range(k):
            out += xp[:, i:i + stride * ho:stride, j:j + stride * wo:stride] * w[:, 0, i, j][:, None, None]
    return out + b[:, None, None]


def _conv_1x1(x, w, b):
    return np.einsum("oc,chw->ohw", w[:, :, 0, 0], x, optimize=True) + b[:, None, None]


def _maxpool2(x):
    c, h, w = x.shape
    return x[:, :h // 2 * 2, :w // 2 * 2].reshape(c, h // 2, 2, w // 2, 2).max(axis=(2, 4))


class FaceFinder:
    def __init__(self, path: Path = MODEL):
        self.path = Path(path)
        self._w = None
        self._lock = threading.Lock()

    def available(self) -> bool:
        return self.path.is_file()

    def _weights(self):
        if self._w is None:
            with np.load(self.path) as z:
                self._w = {k: z[k].astype(np.float32) for k in z.files}
        return self._w

    def raw(self, square: np.ndarray):
        """Model outputs for one 128 x 128 RGB uint8 picture: (regressors 896 x 16, scores 896)."""
        W = self._weights()
        x = square.astype(np.float32).transpose(2, 0, 1) / 127.5 - 1.0
        x = np.maximum(_conv_full(x, W["conv2d.w"], W["conv2d.b"], 2), 0)
        head8 = None
        for n, (dw, pw, stride) in enumerate(_BLOCKS):
            y = _conv_dw(x, W[dw + ".w"], W[dw + ".b"], stride)
            y = _conv_1x1(y, W[pw + ".w"], W[pw + ".b"])
            skip = _maxpool2(x) if stride == 2 else x
            if y.shape[0] > skip.shape[0]:
                skip = np.pad(skip, ((0, y.shape[0] - skip.shape[0]), (0, 0), (0, 0)))
            x = np.maximum(y + skip, 0)
            if n == _HEAD_AT:
                head8 = x
        def flat(t, per):
            return t.transpose(1, 2, 0).reshape(-1, per)
        cls = np.concatenate([flat(_conv_1x1(head8, W["classificator_8.w"], W["classificator_8.b"]), 1),
                              flat(_conv_1x1(x, W["classificator_16.w"], W["classificator_16.b"]), 1)])[:, 0]
        reg = np.concatenate([flat(_conv_1x1(head8, W["regressor_8.w"], W["regressor_8.b"]), 16),
                              flat(_conv_1x1(x, W["regressor_16.w"], W["regressor_16.b"]), 16)])
        return reg, cls

    def _look(self, rgb: Image.Image, box) -> list:
        """Faces inside `box` (left, top, side) of the picture: the square is padded, shrunk to 128 and searched."""
        left, top, side = box
        sq = Image.new("RGB", (side, side), (0, 0, 0))
        sq.paste(rgb.crop((left, top, left + side, top + side)), (0, 0))
        small = np.asarray(sq.resize((SIDE, SIDE), Image.BILINEAR))
        with self._lock:
            reg, cls = self.raw(small)
        scores = 1.0 / (1.0 + np.exp(-np.clip(cls.astype(np.float64), -100, 100)))
        keep = np.where(scores >= MIN_SCORE)[0]
        if keep.size == 0:
            return []
        a = _ANCHORS[keep]
        r = reg[keep] / SIDE
        cx, cy = r[:, 0] + a[:, 0], r[:, 1] + a[:, 1]
        w, h = r[:, 2], r[:, 3]
        boxes = np.stack([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2], axis=1)
        pts = r[:, 4:16].reshape(-1, 6, 2) + a[:, None, :]
        faces = []
        for idx in _weighted_nms(boxes, scores[keep]):
            group, wts = idx
            bx = (boxes[group] * wts[:, None]).sum(0) / wts.sum()
            kp = (pts[group] * wts[:, None, None]).sum(0) / wts.sum()
            to_px = lambda p: (float(left + p[0] * side), float(top + p[1] * side))
            b = (left + bx[0] * side, top + bx[1] * side, left + bx[2] * side, top + bx[3] * side)
            k = [to_px(p) for p in kp]
            # model order: two eyes, nose, mouth, two ears; sort each pair by the side of the picture
            e1, e2 = sorted((k[0], k[1]))
            a1, a2 = sorted((k[4], k[5]))
            faces.append(Face(box=tuple(float(v) for v in b), score=float(scores[keep][group].max()),
                              eye_l=e1, eye_r=e2, nose=k[2], mouth=k[3], ear_l=a1, ear_r=a2))
        return faces

    def find(self, img: Image.Image) -> list:
        """All faces, biggest first. Empty list when there is none (or the model file is missing)."""
        if not self.available():
            return []
        rgb = img.convert("RGB")
        w, h = rgb.size
        side = max(w, h)
        faces = self._look(rgb, ((w - side) // 2, (h - side) // 2, side))
        if not faces and w != h:                            # further away: look again at the middle square only
            side = min(w, h)
            faces = self._look(rgb, ((w - side) // 2, (h - side) // 2, side))
        faces = [f for f in faces if f.size > 8 and f.eye_gap > 2]
        return sorted(faces, key=lambda f: f.size, reverse=True)

    def biggest(self, img: Image.Image):
        faces = self.find(img)
        return faces[0] if faces else None


def _iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def _weighted_nms(boxes: np.ndarray, scores: np.ndarray):
    """MediaPipe's weighted merge: overlapping boxes of one face are averaged, weighted by score."""
    order = list(np.argsort(-scores))
    while order:
        top = order[0]
        group = [i for i in order if _iou(boxes[top], boxes[i]) >= NMS_IOU]
        order = [i for i in order if i not in group]
        g = np.array(group)
        yield g, scores[g]


_default = None


def default() -> FaceFinder:
    global _default
    if _default is None:
        _default = FaceFinder()
    return _default
