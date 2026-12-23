"""Masterpiece Me: the customer's face is put into a famous old painting.

The paintings are old public-domain works by painters who died long ago (see content/masterpieces/CREDITS.md), plus
any the owner adds in Admin. No living or modern person's likeness is used.

How a face goes in (all offline, numpy and Pillow only):
  1. facefind finds the customer's eyes and mouth in the camera photo.
  2. The photo is bent (an affine warp) so those three points land on the painting's eyes and mouth. A warp that
     would squash the face too much falls back to a plain turn + resize.
  3. Only the inner face (eyebrows to chin) is used, with a soft edge, so the painting keeps its hair, hat and ears.
  4. Two looks:
       "blend"   the face takes the painting's colours (colour transfer + the painting's own light and shade),
                 gets the painting's brush and crack texture, and fades in at the edge. It looks painted.
       "cutout"  the funny "cut-out" look: a sharp band over the eyes and a box over the nose and mouth, pasted
                 almost as photographed.

A painting is a record:
    {"id", "title", "artist", "year", "museum", "source", "license", "file",
     "eye_l": [x, y], "eye_r": [x, y], "mouth": [x, y]}       points are fractions (0..1) of the picture size,
                                                                eye_l is the eye on the LEFT side of the picture.
Built-in paintings live in content/masterpieces/paintings.json; the owner's own in data/masterpieces/.
"""
from __future__ import annotations

import dataclasses
import io
import json
import re
import threading
from collections import OrderedDict
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageOps

BUILTIN_DIR = Path(__file__).resolve().parent.parent / "content" / "masterpieces"
STYLES = ("blend", "cutout")
MAX_OWN = 30
MAX_BYTES = 8_000_000            # an uploaded painting file
MAX_PIXELS = 30_000_000
LONG_SIDE = 1400                 # paintings are kept at most this big (enough for a 4x6 photo print and the phone copy)
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
TEXT_MAX = {"title": 60, "artist": 60, "year": 24, "museum": 80, "source": 300, "license": 80}
CACHE_MAX = 4


class NoFace(Exception):
    """No face was found in the customer's photo."""


# ----------------------------------------------------------------------------- small numpy helpers
def _box_blur(a: np.ndarray, r: int) -> np.ndarray:
    """Box blur of radius r over the first two axes (edges repeat), via running sums."""
    if r < 1:
        return a
    pad = [(r + 1, r), (r + 1, r)] + [(0, 0)] * (a.ndim - 2)
    p = np.pad(a, pad, mode="edge").astype(np.float64)
    c = np.cumsum(p, axis=0)
    p = (c[2 * r + 1:] - c[:-2 * r - 1]) / (2 * r + 1)
    c = np.cumsum(p, axis=1)
    return ((c[:, 2 * r + 1:] - c[:, :-2 * r - 1]) / (2 * r + 1)).astype(np.float32)


def blur(a: np.ndarray, sigma: float) -> np.ndarray:
    """Close to a Gaussian blur: three box blurs."""
    if sigma < 0.5:
        return a.astype(np.float32)
    r = max(1, int(round((np.sqrt(4 * sigma * sigma + 1) - 1) / 2)))
    out = a.astype(np.float32)
    for _ in range(3):
        out = _box_blur(out, r)
    return out


_M = np.array([[0.4124, 0.3576, 0.1805], [0.2126, 0.7152, 0.0722], [0.0193, 0.1192, 0.9505]], np.float32)
_MI = np.linalg.inv(_M).astype(np.float32)
_WHITE = np.array([0.95047, 1.0, 1.08883], np.float32)


def to_lab(rgb: np.ndarray) -> np.ndarray:
    c = rgb.astype(np.float32) / 255.0
    lin = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    xyz = lin @ _M.T / _WHITE
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], -1)


def from_lab(lab: np.ndarray) -> np.ndarray:
    fy = (lab[..., 0] + 16) / 116
    f = np.stack([fy + lab[..., 1] / 500, fy, fy - lab[..., 2] / 200], -1)
    xyz = np.where(f > 0.206893, f ** 3, (f - 16 / 116) / 7.787) * _WHITE
    lin = np.clip(xyz @ _MI.T, 0, 1)
    c = np.where(lin <= 0.0031308, lin * 12.92, 1.055 * np.power(lin, 1 / 2.4) - 0.055)
    return np.clip(c * 255 + 0.5, 0, 255).astype(np.uint8)


# ----------------------------------------------------------------------------- geometry
def fit_warp(src: np.ndarray, dst: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(L, t) with dst ~ L @ src + t for 3 point pairs. An exact affine when it keeps the face's shape (no mirror,
    squash at most 1.25), else the best turn + resize (a similarity)."""
    src = np.asarray(src, np.float64)
    dst = np.asarray(dst, np.float64)
    S = np.hstack([src, np.ones((3, 1))])
    try:
        A = np.linalg.solve(S, dst)                 # rows: x, y, 1 -> columns: x', y'
        L, t = A[:2].T, A[2]
        sv = np.linalg.svd(L, compute_uv=False)
        if np.linalg.det(L) > 0 and sv[1] > 1e-9 and sv[0] / sv[1] <= 1.25:
            return L, t
    except np.linalg.LinAlgError:
        pass
    ms, md = src.mean(0), dst.mean(0)
    a, b = src - ms, dst - md
    var = (a * a).sum()
    if var < 1e-9:
        raise ValueError("points are on top of each other")
    cov = b.T @ a / len(src)
    U, D, Vt = np.linalg.svd(cov)
    sign = np.diag([1.0, 1.0 if np.linalg.det(U @ Vt) > 0 else -1.0])
    R = U @ sign @ Vt
    scale = (D * np.diag(sign)).sum() / (var / len(src))
    L = scale * R
    return L, md - L @ ms


def _frame(pts: dict) -> tuple:
    """Face axes in a picture: (eye middle, unit across, unit down, eye gap, eye-to-mouth distance)."""
    el, er, m = (np.asarray(pts[k], np.float64) for k in ("eye_l", "eye_r", "mouth"))
    ce = (el + er) / 2
    across = er - el
    d = float(np.hypot(*across))
    u = across / max(d, 1e-6)
    v = np.array([-u[1], u[0]])
    if np.dot(m - ce, v) < 0:
        v = -v
    em = float(max(np.dot(m - ce, v), 0.4 * d))
    return ce, u, v, d, em


def _grid(w, h, x0, y0, ce, u, v):
    ys, xs = np.mgrid[0:h, 0:w].astype(np.float32)
    px, py = xs + x0 - ce[0], ys + y0 - ce[1]
    return px * u[0] + py * u[1], px * v[0] + py * v[1]


def face_mask(size, origin, pts) -> np.ndarray:
    """Soft inner-face mask (eyebrows to chin, cheek to cheek), 0..1, for an area `size` at `origin` of the painting."""
    ce, u, v, d, em = _frame(pts)
    pu, pv = _grid(size[0], size[1], origin[0], origin[1], ce, u, v)
    top, bottom = -0.55 * d, em + 0.42 * d
    a, b = 1.02 * d, (bottom - top) / 2
    r = np.sqrt((pu / a) ** 2 + ((pv - (top + bottom) / 2) / b) ** 2)
    t = np.clip((1.0 - r) / 0.26, 0, 1)
    return (t * t * (3 - 2 * t)).astype(np.float32)


def cutout_mask(size, origin, pts, sharp: float = 1.0) -> np.ndarray:
    """The "cut-out" look: a band over both eyes and a box over the nose and mouth, crisp edges (0..1)."""
    ce, u, v, d, em = _frame(pts)
    k = 3                                                  # drawn 3x bigger, then shrunk: smooth but sharp edges
    w, h = size
    img = Image.new("L", (w * k, h * k), 0)
    dr = ImageDraw.Draw(img)

    def poly(au, bu, av, bv):
        out = []
        for cu, cv in ((au, av), (bu, av), (bu, bv), (au, bv)):
            p = ce + cu * u + cv * v
            out.append(((p[0] - origin[0]) * k, (p[1] - origin[1]) * k))
        dr.polygon(out, fill=255)

    poly(-0.98 * d, 0.98 * d, -0.36 * d, 0.3 * d)                       # eye band
    poly(-0.52 * d, 0.52 * d, 0.42 * em, em + 0.34 * d)                 # nose and mouth
    m = np.asarray(img.resize((w, h), Image.BOX), np.float32) / 255.0
    return m if sharp >= 1 else blur(m, (1 - sharp) * d * 0.05)


# ----------------------------------------------------------------------------- the compositing
def compose(painting: Image.Image, paint_pts: dict, photo: Image.Image, face_pts: dict, style: str = "blend") -> Image.Image:
    """The painting with the customer's face in it. paint_pts in painting pixels, face_pts in photo pixels."""
    if style not in STYLES:
        style = "blend"
    painting = painting.convert("RGB")
    photo = photo.convert("RGB")
    W, H = painting.size
    ce, u, v, d, em = _frame(paint_pts)
    if d < 8:
        raise ValueError("the painting's face is too small")
    # work only around the face (fast on a small PC)
    reach = max(1.6 * d, em + 0.9 * d)
    x0, y0 = max(0, int(ce[0] - reach)), max(0, int(ce[1] - reach * 0.9))
    x1, y1 = min(W, int(ce[0] + reach) + 1), min(H, int(ce[1] + reach * 1.35) + 1)
    rw, rh = x1 - x0, y1 - y0
    if rw < 8 or rh < 8:
        raise ValueError("the painting's face is outside the picture")
    keys = ("eye_l", "eye_r", "mouth")
    L, t = fit_warp([face_pts[k] for k in keys], [paint_pts[k] for k in keys])
    t = t - np.array([x0, y0])
    Li = np.linalg.inv(L)
    coef = (Li[0, 0], Li[0, 1], -Li[0] @ t, Li[1, 0], Li[1, 1], -Li[1] @ t)
    warped = photo.transform((rw, rh), Image.AFFINE, coef, resample=Image.BICUBIC)
    valid = Image.new("L", photo.size, 255).transform((rw, rh), Image.AFFINE, coef, resample=Image.BILINEAR)
    valid = np.asarray(valid, np.float32) / 255.0
    valid = np.clip((blur(valid, d * 0.03) - 0.5) * 2.2, 0, 1)        # a little in from the photo's own edge

    region = np.asarray(painting.crop((x0, y0, x1, y1)), np.uint8)
    face = np.asarray(warped, np.uint8)
    if style == "cutout":
        mask = cutout_mask((rw, rh), (x0, y0), paint_pts) * valid
        # full colour match plus the painting's own light, so the eye band and mouth box take the painted
        # skin tone (like the internet meme) instead of looking like pale photo patches
        out = _paint_in(region, face, mask, d, colour=1.0, texture=0.6, shade=0.6)
    else:
        # the face area is drawn on the PHOTO's face and bent with it, so on a turned head it follows the turn
        # and always covers the painting's own eyes and mouth (no second mouth or ghost eye left behind)
        fm = face_mask(photo.size, (0, 0), face_pts)
        fm = Image.fromarray((fm * 255).astype(np.uint8)).transform((rw, rh), Image.AFFINE, coef,
                                                                    resample=Image.BILINEAR)
        mask = np.maximum(np.asarray(fm, np.float32) / 255.0 * valid, 0)
        out = _blend_in(region, face, mask, d)
    result = painting.copy()
    result.paste(Image.fromarray(out), (x0, y0))
    return result


def _blend_in(region: np.ndarray, face: np.ndarray, mask: np.ndarray, d: float) -> np.ndarray:
    """"Painted in": the painting gives the skin colour and the light (its soft, blurred layer), the photo gives
    only the features (eyes, nose, mouth, smile lines) on top, then the painting's own brush strokes and cracks."""
    P, F = to_lab(region), to_lab(face)
    core = mask > 0.6
    if core.sum() < 30:
        return region
    # Keep the face on the painted skin: where the guest's (often wider, front-on) face spills over dark background
    # or hair, fade it out, or it shows as a grey patch beside a turned head.
    med = float(np.median(P[..., 0][core]))
    t = np.clip((P[..., 0] - med * 0.4) / max(1.0, med * 0.2), 0.0, 1.0)
    on_skin = blur(t * t * (3 - 2 * t), max(1.0, d * 0.12))
    mask = mask * on_skin
    core = mask > 0.6
    if core.sum() < 30:
        return region
    s = max(2.0, d * 0.3)
    w = blur(mask, s)[..., None] + 1e-4
    Pl = blur(P * mask[..., None], s) / w              # the painting's skin colour and light, features blurred away
    Fl = blur(F * mask[..., None], s) / w
    det = F - Fl                                       # the guest's features, without their own light and skin tone
    pd = (P[..., 0] - Pl[..., 0])[core].std()
    fd = det[..., 0][core].std() + 1e-3
    gain = float(np.clip(pd / fd, 0.6, 1.15))          # as much contrast in the features as the painter used
    G = Pl.copy()
    G[..., 0] += det[..., 0] * gain
    G[..., 1:] += det[..., 1:] * 0.35                  # lips and cheeks keep a little of their own colour
    soft = blur(G, max(0.6, d / 90))                   # a touch softer than a camera, like paint
    G = G + (soft - G) * 0.5
    fine = P[..., 0] - blur(P[..., 0], max(1.0, d / 28))
    G[..., 0] += 3.5 * np.tanh(fine / 3.5) * 0.85     # the painting's strokes and cracks across the face
    G[..., 0] = np.clip(G[..., 0], 0, 100)
    m = mask[..., None]
    return from_lab(P * (1 - m) + G * m)


def _paint_in(region: np.ndarray, face: np.ndarray, mask: np.ndarray, d: float, *, colour: float, texture: float,
              shade: float) -> np.ndarray:
    """Make the warped face look like part of the painting, then lay it in with the mask."""
    P, F = to_lab(region), to_lab(face)
    core = mask > 0.6
    if core.sum() < 30:
        return region
    # 1. colours: the face takes the painting's colour and brightness spread in the same place
    mf, sf = F[core].mean(0), F[core].std(0) + 1e-3
    mp, sp = P[core].mean(0), P[core].std(0) + 1e-3
    ratio = np.clip(sp / sf, [0.45, 0.3, 0.3], [1.6, 1.4, 1.4])
    moved = (F - mf) * ratio + mp
    G = F + (moved - F) * colour
    # 2. light and shade: the painting's own soft shading (from inside the face area only)
    if shade > 0:
        s = max(2.0, d * 0.45)
        w = blur(mask, s) + 1e-4
        lp = blur(P * mask[..., None], s) / w[..., None]
        lg = blur(G * mask[..., None], s) / w[..., None]
        G = G + (lp - lg) * shade
    # 3. painted look: a touch softer than a camera, plus the painting's brush strokes and cracks
    if texture > 0:
        soft = blur(G, max(0.6, d / 110))
        G = G + (soft - G) * 0.6
        fine = P[..., 0] - blur(P[..., 0], max(1.0, d / 28))
        fine = 3.5 * np.tanh(fine / 3.5)            # keep small strokes and cracks, not the painted eyes and lips
        G[..., 0] += fine * texture
    m = mask[..., None]
    return from_lab(P * (1 - m) + G * m)


# ----------------------------------------------------------------------------- the paintings
@dataclasses.dataclass
class Painting:
    id: str
    title: str
    artist: str
    year: str
    museum: str
    source: str
    license: str
    path: Path
    points: dict | None          # fractions, or None when the face points are not set yet
    own: bool

    def public(self) -> dict:
        return {"id": self.id, "title": self.title, "artist": self.artist, "year": self.year, "own": self.own,
                "museum": self.museum, "license": self.license, "ready": self.points is not None,
                "points": self.points}

    def plaque(self) -> tuple[str, str]:
        """Two lines under the picture: the title, and "after <artist>, <year>"."""
        second = ("after " + self.artist).strip() if self.artist else ""
        if self.year:
            second = f"{second}, {self.year}" if second else self.year
        return self.title, second


def check_points(points) -> dict:
    """Face points as fractions: {"eye_l": [x, y], "eye_r": [x, y], "mouth": [x, y]} (eye_l left of eye_r)."""
    if not isinstance(points, dict):
        raise ValueError("face points are missing")
    out = {}
    for k in ("eye_l", "eye_r", "mouth"):
        p = points.get(k)
        if (not isinstance(p, (list, tuple)) or len(p) != 2
                or not all(isinstance(c, (int, float)) and not isinstance(c, bool) for c in p)
                or not all(0.0 <= float(c) <= 1.0 for c in p)):
            raise ValueError(f"face point {k}: two numbers from 0 to 1")
        out[k] = [round(float(p[0]), 5), round(float(p[1]), 5)]
    if out["eye_l"][0] >= out["eye_r"][0]:
        raise ValueError("the left eye must be left of the right eye")
    mid_y = (out["eye_l"][1] + out["eye_r"][1]) / 2
    if out["mouth"][1] <= mid_y:
        raise ValueError("the mouth must be below the eyes")
    gap = out["eye_r"][0] - out["eye_l"][0]
    if gap < 0.02:
        raise ValueError("the eyes are too close together")
    return out


def _text(v, k) -> str:
    s = " ".join(str(v if isinstance(v, str) else "").split())
    return "".join(ch for ch in s if ch.isprintable())[:TEXT_MAX[k]]


def slug(title: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", str(title).casefold()).strip("-")[:40].strip("-")
    return s or "painting"


class Gallery:
    """Built-in paintings (read only) and the owner's own (data/masterpieces)."""

    def __init__(self, own_dir: Path, builtin_dir: Path = BUILTIN_DIR):
        self.own_dir = Path(own_dir)
        self.builtin_dir = Path(builtin_dir)
        self._lock = threading.Lock()
        self._cache: OrderedDict = OrderedDict()

    # -- reading
    def _read(self, folder: Path, own: bool) -> list[Painting]:
        try:
            rows = json.loads((folder / "paintings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        out = []
        for r in rows if isinstance(rows, list) else []:
            try:
                pid, file = str(r["id"]), str(r["file"])
                if not ID_RE.match(pid) or "/" in file or "\\" in file or file.startswith("."):
                    continue
                path = folder / file
                if not path.is_file():
                    continue
                pts = None
                if r.get("eye_l") is not None:
                    try:
                        pts = check_points({k: r.get(k) for k in ("eye_l", "eye_r", "mouth")})
                    except ValueError:
                        pts = None
                out.append(Painting(pid, _text(r.get("title"), "title") or pid, _text(r.get("artist"), "artist"),
                                    _text(r.get("year"), "year"), _text(r.get("museum"), "museum"),
                                    _text(r.get("source"), "source"), _text(r.get("license"), "license"),
                                    path, pts, own))
            except (KeyError, TypeError):
                continue
        return out

    def all(self) -> list[Painting]:
        seen, out = set(), []
        builtin = self._read(self.builtin_dir, False)
        over = self._overrides()
        for p in builtin:                                  # the owner's fix of a built-in painting's face points
            if p.id in over:
                try:
                    p.points = check_points(over[p.id])
                except ValueError:
                    pass
        for p in builtin + self._read(self.own_dir, True):
            if p.id not in seen:
                seen.add(p.id)
                out.append(p)
        return out

    def builtin_ids(self) -> list[str]:
        return [p.id for p in self._read(self.builtin_dir, False)]

    def ready(self, off=()) -> list[Painting]:
        """Paintings the customer can get: face points set and not switched off by the owner."""
        off = set(off)
        return [p for p in self.all() if p.points is not None and p.id not in off]

    def get(self, pid: str) -> Painting:
        for p in self.all():
            if p.id == pid:
                return p
        raise KeyError(pid)

    def load(self, pid: str) -> Image.Image:
        p = self.get(pid)
        key = (str(p.path), p.path.stat().st_mtime)
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key].copy()
        img = Image.open(p.path)
        img.load()
        img = img.convert("RGB")
        with self._lock:
            self._cache[key] = img
            while len(self._cache) > CACHE_MAX:
                self._cache.popitem(last=False)
        return img.copy()

    def points_px(self, pid: str, size) -> dict:
        p = self.get(pid)
        if p.points is None:
            raise ValueError("this painting has no face points yet")
        return {k: (v[0] * size[0], v[1] * size[1]) for k, v in p.points.items()}

    def thumb_jpeg(self, pid: str, width: int = 240) -> bytes:
        img = self.load(pid)
        img.thumbnail((width, width * 2), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=82)
        return buf.getvalue()

    # -- the owner's own paintings
    def _own_rows(self) -> list:
        try:
            rows = json.loads((self.own_dir / "paintings.json").read_text(encoding="utf-8"))
            return rows if isinstance(rows, list) else []
        except (OSError, ValueError):
            return []

    def _write_rows(self, rows: list) -> None:
        self.own_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.own_dir / "paintings.json.tmp"
        tmp.write_text(json.dumps(rows, indent=1, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.own_dir / "paintings.json")

    def add(self, raw: bytes, title: str, artist: str = "", year: str = "", finder=None) -> dict:
        """The owner adds a painting. Face points are found by themselves when the face finder can; otherwise the
        owner taps them in Admin before the painting is offered. Returns the painting's public record."""
        title = _text(title, "title")
        if not title:
            raise ValueError("give the painting a title")
        if not isinstance(raw, (bytes, bytearray)) or not raw:
            raise ValueError("that file is not a picture")
        if len(raw) > MAX_BYTES:
            raise ValueError("picture is too big (max 8 MB)")
        try:
            img = Image.open(io.BytesIO(raw))
            if img.width * img.height > MAX_PIXELS:
                raise ValueError("picture is too large")
            img.load()
        except ValueError:
            raise
        except Exception:                                  # noqa: BLE001
            raise ValueError("that file is not a picture") from None
        img = ImageOps.exif_transpose(img).convert("RGB")
        if min(img.size) < 200:
            raise ValueError("picture is too small (at least 200 pixels on each side)")
        img.thumbnail((LONG_SIDE, LONG_SIDE), Image.LANCZOS)
        with self._lock:
            rows = self._own_rows()
            if len(rows) >= MAX_OWN:
                raise ValueError(f"only {MAX_OWN} own paintings, remove one first")
            taken = {p.id for p in self.all()}
            base = slug(title)
            pid, n = base, 2
            while pid in taken:
                pid = f"{base[:36]}-{n}"
                n += 1
            pts = None
            if finder is not None:
                try:
                    f = finder.biggest(img)
                except Exception:                          # noqa: BLE001
                    f = None
                if f is not None:
                    try:
                        pts = check_points({k: [getattr(f, k)[0] / img.width, getattr(f, k)[1] / img.height]
                                            for k in ("eye_l", "eye_r", "mouth")})
                    except ValueError:
                        pts = None
            self.own_dir.mkdir(parents=True, exist_ok=True)
            buf = io.BytesIO()
            img.save(buf, "JPEG", quality=90)
            tmp = self.own_dir / (pid + ".tmp")
            tmp.write_bytes(buf.getvalue())
            tmp.replace(self.own_dir / (pid + ".jpg"))
            row = {"id": pid, "title": title, "artist": _text(artist, "artist"), "year": _text(year, "year"),
                   "museum": "", "source": "", "license": "Added by the booth owner", "file": pid + ".jpg"}
            if pts:
                row.update(pts)
            rows.append(row)
            self._write_rows(rows)
        return self.get(pid).public()

    def set_points(self, pid: str, points) -> dict:
        """The owner set (or fixed) where the eyes and mouth are. Built-in paintings can be fixed too: the fix is
        kept in the owner's folder as an override."""
        pts = check_points(points)
        with self._lock:
            rows = self._own_rows()
            for r in rows:
                if r.get("id") == pid:
                    r.update(pts)
                    break
            else:
                if pid not in self.builtin_ids():
                    raise KeyError(pid)
                over = self._overrides()
                over[pid] = pts
                self._write_overrides(over)
                return self.get(pid).public()
            self._write_rows(rows)
        return self.get(pid).public()

    def _overrides(self) -> dict:
        try:
            d = json.loads((self.own_dir / "points.json").read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_overrides(self, d: dict) -> None:
        self.own_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.own_dir / "points.json.tmp"
        tmp.write_text(json.dumps(d, indent=1), encoding="utf-8")
        tmp.replace(self.own_dir / "points.json")

    def remove(self, pid: str) -> None:
        with self._lock:
            rows = self._own_rows()
            keep = [r for r in rows if r.get("id") != pid]
            if len(keep) == len(rows):
                raise ValueError("only paintings you added can be removed (built-in ones can be switched off)")
            self._write_rows(keep)
            f = self.own_dir / (pid + ".jpg")
            if ID_RE.match(pid):
                try:
                    f.unlink()
                except FileNotFoundError:
                    pass
