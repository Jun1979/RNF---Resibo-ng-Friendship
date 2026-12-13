"""Natural blending: makes a cut-out person, a sticker or a companion look like part of the picture.

Used everywhere the booth puts something on top of something else: the background changer, the magazine cover
"studio" look, the green screen, and the stickers / companions the customer drags onto the photo.

What it does (all offline, numpy only; OpenCV is used for speed when it is installed):
  * edge clean-up ("halo" removal): the colour of the old wall that is mixed into the soft edge pixels (hair,
    shoulders) is estimated and taken out, so no light rim of the old background shows on the new one
  * colour and light match: the person (or sticker) is moved a little toward the brightness and colour cast of the
    new background, like the light of the room would do
  * light wrap: a little of the new background's light spills over the edges, the way a real lens shows it
  * soft shadow: on a plain background (studio colour, plain wall) a soft drop shadow sits behind the person;
    stickers get a small contact shadow so they lie on the photo instead of floating

Every step has a strength 0..1 (admin settings blend_colour, blend_wrap, blend_shadow; 0 = off). With Look.off()
the result is the plain cut-and-paste the booth made before.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageFilter

try:                                     # OpenCV makes the blurs ~10x faster; everything also works without it
    import cv2                           # noqa: F401
except Exception:                        # noqa: BLE001
    cv2 = None

STICKER_LOOKS = ("blend", "outline")


@dataclass(frozen=True)
class Look:
    colour: float = 0.5        # colour and light match, 0..1
    wrap: float = 0.5          # light wrap at the edges, 0..1
    shadow: float = 0.4        # soft shadow, 0..1
    clean: bool = True         # take the old wall colour out of the edge pixels (not needed for the green screen)
    sticker: str = "blend"     # stickers: "blend" (no white outline, matched light) or "outline" (white sticker outline)

    @classmethod
    def off(cls) -> "Look":
        return cls(0.0, 0.0, 0.0, False, "outline")

    @classmethod
    def from_settings(cls, s: dict) -> "Look":
        def pct(k, d):
            try:
                return min(1.0, max(0.0, float(s.get(k, d)) / 100.0))
            except (TypeError, ValueError):
                return d / 100.0
        look = s.get("sticker_look", "blend")
        return cls(pct("blend_colour", 50), pct("blend_wrap", 50), pct("blend_shadow", 40),
                   s.get("event_cut", "ai") != "green", look if look in STICKER_LOOKS else "blend")

    @property
    def any(self) -> bool:
        return self.colour > 0 or self.wrap > 0 or self.shadow > 0 or self.clean


# ---------------------------------------------------------------- small helpers
def _f(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("RGB"), dtype=np.float32) / 255.0


def _a(alpha: Image.Image, size) -> np.ndarray:
    a = alpha.convert("L")
    if a.size != tuple(size):
        a = a.resize(size, Image.BILINEAR)
    return np.asarray(a, dtype=np.float32) / 255.0


def _img(arr: np.ndarray) -> Image.Image:
    return Image.fromarray(np.clip(arr * 255.0 + 0.5, 0, 255).astype(np.uint8), "RGB")


def blur(arr: np.ndarray, sigma: float) -> np.ndarray:
    """Gaussian blur of a float picture (H x W or H x W x C)."""
    sigma = float(sigma)
    if sigma <= 0.3:
        return arr
    if cv2 is not None:
        src = np.ascontiguousarray(arr, dtype=np.float32)
        h, w = src.shape[:2]
        k = int(sigma // 3)                  # a wide blur is done on a smaller copy (same look, several times faster)
        if k >= 2 and min(h, w) // k >= 8:
            small = cv2.resize(src, (max(1, w // k), max(1, h // k)), interpolation=cv2.INTER_AREA)
            small = cv2.GaussianBlur(small, (0, 0), sigma / k, borderType=cv2.BORDER_REPLICATE)
            out = cv2.resize(small, (w, h), interpolation=cv2.INTER_LINEAR)
        else:
            out = cv2.GaussianBlur(src, (0, 0), sigma, borderType=cv2.BORDER_REPLICATE)
        return out.reshape(arr.shape)
    # Without OpenCV: blur a smaller copy with Pillow (8-bit per channel is enough for masks and colour washes),
    # then scale it back up.
    h, w = arr.shape[:2]
    k = max(1, int(sigma // 3))
    chans = arr[..., None] if arr.ndim == 2 else arr
    lo, hi = float(chans.min()), float(chans.max())
    span = (hi - lo) or 1.0
    res = []
    for c in range(chans.shape[2]):
        im = Image.fromarray(((chans[..., c] - lo) / span * 255 + 0.5).astype(np.uint8), "L")
        if k > 1:
            im = im.resize((max(1, w // k), max(1, h // k)), Image.BILINEAR)
        im = im.filter(ImageFilter.GaussianBlur(sigma / k))
        if k > 1:
            im = im.resize((w, h), Image.BILINEAR)
        res.append(np.asarray(im, dtype=np.float32) / 255 * span + lo)
    out = np.stack(res, axis=-1)
    return out[..., 0] if arr.ndim == 2 else out


def _norm_blur(img: np.ndarray, weight: np.ndarray, sigma: float) -> np.ndarray:
    """Weighted average colour around every pixel (only pixels with weight count)."""
    num = blur(img * weight[..., None], sigma)
    den = blur(weight, sigma)
    return num / np.maximum(den, 1e-4)[..., None]


def _luma(x: np.ndarray) -> np.ndarray:
    return x[..., 0] * 0.299 + x[..., 1] * 0.587 + x[..., 2] * 0.114


# ---------------------------------------------------------------- the steps
def clean_edges(img: np.ndarray, a: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """(person colours, alpha) at the soft edge with the old background taken out (no light rim / halo).

    In a soft edge pixel the camera saw  I = a*F + (1-a)*B  (F = person, B = old wall). B is estimated from the wall
    nearby, F from the person nearby. Two fixes follow:
      * where the cut-out says "part person" but the pixel has the wall's own colour, the alpha is lowered (the cut-out
        from the small model is often a few pixels too wide, and that strip of wall is the light rim)
      * F is solved where the pixel is mostly person and taken from the nearby person colour where it is mostly wall.
    Where person and wall have nearly the same colour (white shirt, white wall) the alpha is left as it was."""
    h, w = a.shape
    sigma = max(3.0, max(h, w) / 90.0)                 # reaches across the soft edge of the cut-out
    wall = _norm_blur(img, (1.0 - a) ** 8, sigma)      # only pixels that are surely wall ...
    near = _norm_blur(img, a ** 8, sigma)              # ... or surely person count
    d = near - wall
    dd = (d * d).sum(-1)
    seen = ((img - wall) * d).sum(-1) / np.maximum(dd, 1e-4)        # how far the pixel is from wall toward person
    trust = np.clip((np.sqrt(dd) - 0.08) / 0.12, 0.0, 1.0)            # only where person and wall really differ
    rim = np.clip(blur((a < 0.5).astype(np.float32), sigma) * 20.0, 0.0, 1.0)   # only near the outline (about two
    # sigma from the wall), never a light patch well inside
    trust = trust * rim * np.clip((0.92 - a) / 0.3, 0.0, 1.0)          # the face or a shirt that looks like the wall
    # keeps its alpha: only the soft, unsure part of the edge is lowered, never a pixel the cut-out is sure of
    band = (a > 0.01) & (a < 0.97)
    a2 = a.copy()
    lowered = np.minimum(a, np.clip(seen * 1.1 - 0.02, 0.0, 1.0))  # wall-coloured pixels -> (almost) no alpha
    a2[band] = (a * (1.0 - trust) + lowered * trust)[band]
    a3 = a2[..., None]
    solved = np.clip((img - (1.0 - a3) * wall) / np.maximum(a3, 1e-3), 0.0, 1.0)
    t = np.clip((a3 - 0.15) / 0.5, 0.0, 1.0)                          # mostly wall -> trust the nearby person colour
    f = near * (1.0 - t) + solved * t
    inner = np.clip((a3 - 0.85) / 0.14, 0.0, 1.0)                     # well inside the person: the real pixel, untouched
    return f * (1.0 - inner) + img * inner, a2


def _stats(x: np.ndarray, mask: np.ndarray | None):
    step = max(1, int(np.sqrt(x.shape[0] * x.shape[1] / 60000)))   # a thinned-out sample is plenty for an average
    x = x[::step, ::step]
    mask = mask[::step, ::step] if mask is not None else None
    if mask is not None:
        sel = x[mask]
        if len(sel) < 50:
            sel = x.reshape(-1, 3)
    else:
        sel = x.reshape(-1, 3)
    y = _luma(sel)
    return float(y.mean()), (sel - y[:, None]).mean(axis=0)


def match_light(fg: np.ndarray, a: np.ndarray, back: np.ndarray, strength: float) -> np.ndarray:
    """Move the person's brightness and colour cast a little toward the new background (strength 0..1).
    Small, capped moves: a red studio gives a warm touch, never a red face."""
    if strength <= 0:
        return fg
    yp, cp = _stats(fg, a > 0.9)
    yb, cb = _stats(back, a < 0.1)
    dy = float(np.clip((yb - yp) * 0.30 * strength, -0.09 * strength, 0.09 * strength))
    dc = (cb - cp) * 0.22 * strength
    n = float(np.linalg.norm(dc))
    cap = 0.05 * strength
    if n > cap:
        dc = dc * (cap / n)
    return np.clip(fg + (dc + dy).astype(np.float32)[None, None, :], 0.0, 1.0)


def wall_shadow(back: np.ndarray, a: np.ndarray, strength: float) -> np.ndarray:
    """A soft drop shadow of the person on the background, only where the background is plain (a studio colour,
    a plain wall); on a busy scene a shadow would look wrong, so it fades away there."""
    if strength <= 0:
        return back
    h, w = a.shape
    small = back[:: max(1, h // 96), :: max(1, w // 96)]
    busy = float(blur(_luma(small), 2.0).std() + np.abs(np.diff(_luma(small), axis=1)).mean() * 4)
    flat = float(np.clip((0.16 - busy) / 0.10, 0.0, 1.0))
    if flat <= 0:
        return back
    dx, dy = int(round(w * 0.018)), int(round(h * 0.022))
    sh = np.zeros_like(a)
    sh[dy:, dx:] = a[: h - dy, : w - dx]
    sh = blur(sh, max(2.0, w / 55.0))
    return back * (1.0 - 0.55 * strength * flat * sh)[..., None]


def light_wrap(comp: np.ndarray, a: np.ndarray, back: np.ndarray, strength: float) -> np.ndarray:
    """A little of the background's light over the person's edge (inside only, fading inward)."""
    if strength <= 0:
        return comp
    h, w = a.shape
    sigma = max(1.5, max(h, w) / 140.0)
    edge = np.clip(a * (1.0 - blur(a, sigma)) * 2.2, 0.0, 1.0) * (0.55 * strength)
    glow = blur(back, sigma * 1.5)
    e = edge[..., None]
    return comp * (1.0 - e) + glow * e


# ---------------------------------------------------------------- whole jobs
def place(photo: Image.Image, alpha: Image.Image, backdrop: Image.Image, look: Look | None = None) -> Image.Image:
    """The person from `photo` (alpha 255 = person) on `backdrop`, blended by `look` (None = plain paste)."""
    img = _f(photo)
    h, w = img.shape[:2]
    back = backdrop.convert("RGB")
    if back.size != (w, h):
        back = back.resize((w, h), Image.BILINEAR)
    b = _f(back)
    a = _a(alpha, (w, h))
    if look is None or not look.any:
        return _img(img * a[..., None] + b * (1.0 - a[..., None]))
    fg = img
    if look.clean:
        fg, a = clean_edges(img, a)
    fg = match_light(fg, a, b, look.colour)
    b = wall_shadow(b, a, look.shadow)
    comp = fg * a[..., None] + b * (1.0 - a[..., None])
    comp = light_wrap(comp, a, b, look.wrap)
    return _img(comp)


def lay_art(base: Image.Image, art: Image.Image, x: int, y: int, look: Look | None = None) -> None:
    """Paste an RGBA sticker / companion `art` onto `base` (RGB, changed in place) with its top-left at (x, y),
    with a small contact shadow and the photo's light and colour (look.sticker == "blend")."""
    look = look or Look.off()
    W, H = base.size
    pad = max(4, int(max(art.size) * 0.08))
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(W, x + art.width + pad), min(H, y + art.height + pad)
    if x1 <= x0 or y1 <= y0:
        return
    region = _f(base.crop((x0, y0, x1, y1)))
    rh, rw = region.shape[:2]
    layer = Image.new("RGBA", (rw, rh), (0, 0, 0, 0))
    layer.paste(art, (x - x0, y - y0))
    arr = np.asarray(layer, dtype=np.float32) / 255.0
    fg, a = arr[..., :3], arr[..., 3]
    if look.shadow > 0:                              # contact shadow: a little down and to the right, soft
        sh = np.zeros_like(a)
        d = max(1, int(round(max(art.size) * 0.025)))
        sh[d:, d:] = a[:-d, :-d]
        sh = blur(sh, max(1.2, max(art.size) / 45.0))
        region = region * (1.0 - 0.45 * look.shadow * sh * (1.0 - a))[..., None]
    if look.sticker == "blend":
        fg = match_light(fg, a, region, look.colour * 0.7)
        # a hair of softness so the crisp drawn edge does not look cut with scissors next to a camera photo
        a = blur(a, 0.6)
    comp = fg * a[..., None] + region * (1.0 - a[..., None])
    if look.sticker == "blend":
        comp = light_wrap(comp, a, region, look.wrap * 0.6)
    base.paste(_img(comp), (x0, y0))
