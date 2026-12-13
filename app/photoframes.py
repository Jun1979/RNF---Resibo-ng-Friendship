"""Frames laid over each photo of the Event strip.

A frame is a see-through picture (RGBA) laid on top of one photo after the customer's zoom. The frames are the
owner's own PNG pictures with a see-through middle (admin screen: one, many, or a whole folder), stretched to each
photo. The only built-in one is "Words Only": the owner's own words (Admin > Event frames) written at the foot of
each photo, with no drawing. There are no drawn frames and no picture files to ship.

Ids: "none", "g:Words Only", "o:<name>" the owner's.

Magazine covers (the "Magazine cover" layout) use the same see-through overlay idea, kept in their own folder
(data/covers, a second Store): portrait PNGs with the masthead and cover lines around a see-through middle, made with
the Art maker or imported. Their ids are "m:<name>" so they never mix with event frames.
"""
from __future__ import annotations

import io
import re
import threading
from collections import OrderedDict
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

import decor

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 .'!-]{0,23}$")
MAX_OWN = 40
MAX_BYTES = 2_400_000
MAX_TEXT = 32
NONE = ("none", "No frame")
WORDS = "Words Only"


# ---------------------------------------------------------------- drawing helpers
def _font(fid: str, size: int):
    path = decor.title_font_path(fid)
    if path:
        return ImageFont.truetype(path, max(8, int(size)))
    for d in decor.FONT_DIRS:
        p = Path(d) / "DejaVuSansMono-Bold.ttf"
        if p.is_file():
            return ImageFont.truetype(str(p), max(8, int(size)))
    return ImageFont.load_default()


def _text(img: Image.Image, text: str, fid: str, box, fill, stroke=None, sw: float = 0.07) -> None:
    """Text centred in box (x0, y0, x1, y1), as big as fits."""
    text = (text or "").strip()
    if not text:
        return
    x0, y0, x1, y1 = box
    bw, bh = x1 - x0, y1 - y0
    size = bh * 0.78
    while True:
        f = _font(fid, size)
        st = max(1, int(size * sw)) if stroke else 0
        l, t, r, b = f.getbbox(text, stroke_width=st)
        if (r - l <= bw * 0.92 and b - t <= bh * 0.98) or size < 10:
            break
        size *= 0.92
    d = ImageDraw.Draw(img)
    d.text((x0 + (bw - (r - l)) / 2 - l, y0 + (bh - (b - t)) / 2 - t), text, font=f, fill=fill,
           stroke_width=st, stroke_fill=stroke)


# ---------------------------------------------------------------- "Words Only": the owner's words, nothing drawn
def _words(img, d, w, h, m, cap):
    """The owner's words at the foot of the photo: white script letters on a soft dark fade, so they read on any photo."""
    if not cap:
        return
    fade = np.zeros((h, w), np.float32)
    y0 = int(h * .70)
    fade[y0:] = np.linspace(0, 1, h - y0, dtype=np.float32)[:, None] ** 1.4 * 120
    img.alpha_composite(Image.merge("RGBA", (Image.new("L", (w, h), 0),) * 3 + (Image.fromarray(fade.astype(np.uint8)),)))
    box = (w * .05, h * .79, w * .95, h * .975)
    shadow = Image.new("RGBA", img.size, (0, 0, 0, 0))
    _text(shadow, cap, "courgette", (box[0] + m * .006, box[1] + m * .008, box[2] + m * .006, box[3] + m * .008), (0, 0, 0, 150))
    img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(max(1, m * .006))))
    _text(img, cap, "courgette", box, (255, 255, 255, 255))


# name -> (draw function, words used when the owner has typed none, group)
BUILTIN = {WORDS: (_words, "", "Plain")}
OWN_GROUP = "Frames"         # the owner's own frames
COVER_GROUP = "Magazine covers"


def caption_for(name: str, text: str = "") -> str:
    """The words on a built-in frame: the owner's text (there are no default words)."""
    text = " ".join(str(text or "").split())[:MAX_TEXT]
    spec = BUILTIN.get(name)
    if spec is None:
        return ""
    return text or spec[1]


def draw_builtin(name: str, size: tuple[int, int], text: str = "") -> Image.Image:
    fn = BUILTIN[name][0]
    w, h = int(size[0]), int(size[1])
    k = 2 if max(w, h) <= 900 else 1                 # draw small sizes at 2x and shrink: smooth letters
    W, H = w * k, h * k
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    fn(img, ImageDraw.Draw(img), W, H, min(W, H), caption_for(name, text))
    return img.resize((w, h), Image.LANCZOS) if k != 1 else img


# ---------------------------------------------------------------- the owner's frames
def check_png(raw: bytes) -> Image.Image:
    """The owner's frame as RGBA, or ValueError with a message the admin screen can show."""
    if len(raw) > MAX_BYTES:
        raise ValueError("picture is too big (max 2.4 MB)")
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except Exception:                               # noqa: BLE001
        raise ValueError("that file is not a picture") from None
    if img.width * img.height > 25_000_000 or min(img.size) < 64:
        raise ValueError("picture size is not usable (64 px to 25 megapixels)")
    img = img.convert("RGBA")
    a = np.asarray(img.getchannel("A"))
    h, w = a.shape
    middle = a[int(h * .3):int(h * .7), int(w * .3):int(w * .7)]
    if middle.mean() > 128:
        raise ValueError("this picture has no see-through middle, so it would cover the photo. Use a PNG frame "
                         "with a transparent centre")
    if (a > 200).mean() < 0.02:
        raise ValueError("this picture is almost all see-through: there is no frame to show")
    img.thumbnail((1600, 1600), Image.LANCZOS)
    return img


class Store:
    """The owner's own frames (data/photoframes/<name>.png)."""

    def __init__(self, folder: Path):
        self.dir = Path(folder)

    def names(self) -> list[str]:
        if not self.dir.is_dir():
            return []
        return sorted(p.stem for p in self.dir.glob("*.png") if NAME_RE.match(p.stem))

    def add(self, name: str, raw: bytes) -> None:
        name = " ".join(str(name).split())
        if not NAME_RE.match(name):
            raise ValueError("name: letters, numbers and spaces only (max 24)")
        if name.casefold() in {n.casefold() for n in BUILTIN} or name.casefold() == NONE[1].casefold():
            raise ValueError("that name is already used by a built-in frame")
        if name not in self.names() and len(self.names()) >= MAX_OWN:
            raise ValueError(f"only {MAX_OWN} own frames, remove one first")
        img = check_png(raw)
        self.dir.mkdir(parents=True, exist_ok=True)
        buf = io.BytesIO()
        img.save(buf, "PNG", optimize=True)
        tmp = self.dir / (name + ".tmp")
        tmp.write_bytes(buf.getvalue())
        tmp.replace(self.dir / (name + ".png"))

    def remove(self, name: str) -> None:
        if not NAME_RE.match(str(name)):
            raise ValueError("bad name")
        try:
            (self.dir / (name + ".png")).unlink()
        except FileNotFoundError:
            pass

    def load(self, name: str) -> Image.Image:
        img = Image.open(self.dir / (name + ".png"))
        img.load()
        return img.convert("RGBA")


# ---------------------------------------------------------------- ids, rendering, cache
_cache: "OrderedDict[tuple, Image.Image]" = OrderedDict()
_cache_lock = threading.Lock()
CACHE_MAX = 32


def items(store: Store | None, off=(), text: str = "") -> list[tuple[str, str]]:
    """[(id, name)]: "No frame" first, "Words Only" when the owner typed words, then the owner's frames."""
    off = set(off)
    out = [NONE]
    out += [("g:" + n, n) for n in BUILTIN if n not in off and caption_for(n, text)]
    if store is not None:
        out += [("o:" + n, n) for n in store.names() if n not in off]
    return out


def cover_items(store: Store | None, off=()) -> list[tuple[str, str]]:
    """[(id, name)] of the magazine covers customers may pick (no "No frame": a cover layout always has a cover)."""
    off = set(off)
    return [("m:" + n, n) for n in (store.names() if store is not None else []) if n not in off]


def group_of(fid: str) -> str:
    kind, _, name = fid.partition(":")
    if kind == "o":
        return OWN_GROUP
    if kind == "m":
        return COVER_GROUP
    return BUILTIN[name][2] if name in BUILTIN else "Plain"


def render(fid: str, size: tuple[int, int], store: Store | None = None, text: str = "") -> Image.Image | None:
    """The frame as an RGBA picture of `size`, or None for "none"."""
    if fid == "none":
        return None
    kind, _, name = fid.partition(":")
    size = (max(8, int(size[0])), max(8, int(size[1])))
    if kind == "g" and name in BUILTIN:
        key = ("g", name, size, caption_for(name, text))
        make = lambda: draw_builtin(name, size, text)          # noqa: E731
    elif kind in ("o", "m") and store is not None and name in store.names():
        try:
            stamp = (store.dir / (name + ".png")).stat().st_mtime_ns
        except OSError:
            stamp = 0
        key = (kind, str(store.dir), name, stamp, size)
        make = lambda: store.load(name).resize(size, Image.LANCZOS)   # noqa: E731
    else:
        raise LookupError("no such frame")
    with _cache_lock:
        img = _cache.get(key)
        if img is not None:
            _cache.move_to_end(key)
            return img
    img = make()
    with _cache_lock:
        _cache[key] = img
        while len(_cache) > CACHE_MAX:
            _cache.popitem(last=False)
    return img


def apply(photo: Image.Image, fid: str, store: Store | None = None, text: str = "") -> Image.Image:
    """The photo with the frame on top (RGB, same size). "none" or a missing frame returns the photo as it is."""
    try:
        over = render(fid, photo.size, store, text)
    except (LookupError, OSError, ValueError):
        return photo
    if over is None:
        return photo
    base = photo.convert("RGBA")
    base.alpha_composite(over)
    return base.convert("RGB")


# ---------------------------------------------------------------- the magazine "studio" look
# Real covers shoot the person on one plain studio colour, and the head stands in front of the magazine name.
# The booth copies that when it can cut the person out: a backdrop colour chosen to suit each cover, then the
# person again over the top band of the cover.
STUDIO_COLOURS = (                 # plain studio backdrops seen on real covers
    (24, 38, 78),      # navy
    (18, 18, 20),      # black
    (176, 28, 38),     # red
    (16, 84, 58),      # deep green
    (232, 186, 36),    # mustard yellow
    (238, 232, 220),   # cream
    (236, 196, 202),   # blush pink
    (150, 192, 228),   # sky blue
)
MASTHEAD_BAND = 0.22               # the top part of a cover where the magazine name sits
_studio_cache: "OrderedDict[tuple, tuple]" = OrderedDict()


def _lum(c) -> float:
    return (0.299 * c[0] + 0.587 * c[1] + 0.114 * c[2]) / 255.0


def studio_colour(cover: Image.Image) -> tuple[int, int, int]:
    """The plain backdrop colour that suits this cover: far in brightness from its magazine name (so the name stays
    readable behind the person's head) and close to the cover's own accent colour (so it looks designed)."""
    small = cover.convert("RGBA").resize((96, 128), Image.BILINEAR)
    a = np.asarray(small, dtype=np.float32)
    rgb, op = a[..., :3], a[..., 3] > 160
    band = op[: int(128 * MASTHEAD_BAND)]
    top = rgb[: int(128 * MASTHEAD_BAND)][band]
    name = top.mean(axis=0) if len(top) else np.array((255.0, 255.0, 255.0))
    px = rgb[op]
    accent = None
    if len(px):
        mx, mn = px.max(axis=1), px.min(axis=1)
        sat = (mx - mn) / np.maximum(mx, 1)
        vivid = px[(sat > 0.35) & (mx > 60)]
        if len(vivid) >= max(12, len(px) * 0.03):
            q = (vivid // 32).astype(np.int32)                       # the most common vivid colour
            keys = q[:, 0] * 64 + q[:, 1] * 8 + q[:, 2]
            top_key = np.bincount(keys).argmax()
            accent = vivid[keys == top_key].mean(axis=0)
    best, best_score = STUDIO_COLOURS[0], -1e9
    for c in STUDIO_COLOURS:
        apart = abs(_lum(c) - _lum(name))
        score = apart * 1.2 - (0.0 if apart >= 0.35 else 2.0)
        if accent is not None:
            score += 1.0 - min(1.0, float(np.linalg.norm(np.array(c, np.float32) - accent)) / 300.0)
        if score > best_score:
            best, best_score = c, score
    return tuple(int(v) for v in best)


def studio_colour_for(fid: str, store: Store | None) -> tuple[int, int, int]:
    """studio_colour of a cover id ("m:<name>"), cached until the cover file changes. Raises LookupError if missing."""
    kind, _, name = fid.partition(":")
    if kind != "m" or store is None or name not in store.names():
        raise LookupError("no cover")
    try:
        stamp = (store.dir / (name + ".png")).stat().st_mtime_ns
    except OSError:
        stamp = 0
    key = (str(store.dir), name, stamp)
    with _cache_lock:
        if key in _studio_cache:
            return _studio_cache[key]
    col = studio_colour(store.load(name))
    with _cache_lock:
        _studio_cache[key] = col
        while len(_studio_cache) > CACHE_MAX:
            _studio_cache.popitem(last=False)
    return col


def head_over(framed: Image.Image, person: Image.Image, alpha: Image.Image, band: float = MASTHEAD_BAND,
              fade: float = 0.07) -> Image.Image:
    """The person laid back over the top band of a framed cover, so the head stands in front of the magazine name
    (cover lines lower down stay in front of the person). All three pictures are the same view of the photo."""
    w, h = framed.size
    p = np.asarray(person.convert("RGB").resize((w, h), Image.BILINEAR), dtype=np.float32)
    f = np.asarray(framed.convert("RGB"), dtype=np.float32)
    a = np.asarray(alpha.convert("L").resize((w, h), Image.BILINEAR), dtype=np.float32) / 255.0
    y = np.arange(h, dtype=np.float32) / max(1, h)
    keep = np.clip((band + fade - y) / max(fade, 1e-6), 0.0, 1.0)[:, None]   # 1 in the band, fading out below it
    m = (a * keep)[..., None]
    return Image.fromarray(np.clip(p * m + f * (1 - m) + 0.5, 0, 255).astype(np.uint8), "RGB")


def thumb(fid: str, store: Store | None = None, size=(240, 180), text: str = "") -> Image.Image:
    """A sample photo (soft grey person on a light wall) inside the frame, for the pickers."""
    w, h = size
    t = np.linspace(0, 1, h, dtype=np.float32)[:, None, None]
    wall = np.array((236, 240, 246), np.float32) * (1 - t) + np.array((196, 204, 218), np.float32) * t
    img = Image.fromarray(np.repeat(wall, w, axis=1).astype(np.uint8), "RGB")
    d = ImageDraw.Draw(img)
    if h > w:                                     # portrait (magazine cover): a round head, shoulders lower down
        r = w * .17
        d.ellipse([w / 2 - r, h * .36 - r * 1.2, w / 2 + r, h * .36 + r * 1.2], fill=(150, 160, 180))
        d.rounded_rectangle([w * .18, h * .55, w * .82, h * 1.15], radius=int(w * .14), fill=(150, 160, 180))
    else:
        d.ellipse([w * .4, h * .24, w * .6, h * .56], fill=(150, 160, 180))
        d.rounded_rectangle([w * .26, h * .58, w * .74, h * 1.15], radius=int(w * .1), fill=(150, 160, 180))
    if fid == "none":
        return img
    return apply(img, fid, store, text)
