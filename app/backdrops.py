"""Backgrounds the customer can pick in the Event booth (the person is cut out and put on top).

Built-in ones are only plain colours and soft two-colour washes (no drawn scenes or patterns: the owner adds real
pictures of their own in the admin screen, one by one or a whole folder). There are no picture files to ship, so
nothing is copyrighted. Ids: "none" (keep the real background), "blur", "g:<name>" built-in, "o:<name>" owner's.
"""
from __future__ import annotations

import io
import re
import threading
from collections import OrderedDict
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageOps

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 .'!-]{0,23}$")
MAX_OWN = 40
MAX_BYTES = 2_400_000
SPECIAL = [("none", "My own background"), ("blur", "Blurred")]


def _solid(rgb):
    return lambda size: Image.new("RGB", size, rgb)


def _grad(top, bottom):
    def f(size):
        w, h = size
        t = np.linspace(0, 1, h, dtype=np.float32)[:, None, None]
        a = np.array(top, np.float32)[None, None, :] * (1 - t) + np.array(bottom, np.float32)[None, None, :] * t
        return Image.fromarray(np.repeat(a, w, axis=1).astype(np.uint8), "RGB")
    return f


COLORS = {
    "White": _solid((255, 255, 255)), "Light Grey": _solid((222, 224, 228)), "Cream": _solid((246, 238, 222)),
    "Black": _solid((18, 18, 20)), "Sky Blue": _solid((150, 205, 245)), "Bubblegum": _solid((255, 170, 205)),
    "Mint": _solid((165, 230, 205)), "Sunshine": _solid((255, 220, 90)), "Midnight": _solid((28, 34, 70)),
    "Sunset": _grad((255, 170, 70), (170, 60, 140)), "Ocean": _grad((120, 210, 240), (20, 80, 160)),
    "Candy": _grad((255, 190, 225), (150, 190, 255)),
}

# group name shown on the customer's tabs -> backgrounds in it (the owner's own pictures get their own tab)
GROUPS = {"Plain": COLORS}
BUILTIN = {n: f for g in GROUPS.values() for n, f in g.items()}
GROUP_OF = {n: g for g, items_ in GROUPS.items() for n in items_}
OWN_GROUP = "Pictures"       # the owner's own backgrounds (the customer sees this tab first)

_cache: "OrderedDict[tuple, Image.Image]" = OrderedDict()
_cache_lock = threading.Lock()
CACHE_MAX = 24             # the live preview needs the same background 10x a second


def _cached(key, make):
    with _cache_lock:
        img = _cache.get(key)
        if img is not None:
            _cache.move_to_end(key)
            return img.copy()
    img = make()
    with _cache_lock:
        _cache[key] = img
        while len(_cache) > CACHE_MAX:
            _cache.popitem(last=False)
    return img.copy()


def name_from_file(filename: str) -> str:
    """A tidy background / frame name from a file name ("my_beach-2.png" -> "my beach-2"), or "" if nothing is left."""
    stem = str(filename).replace("\\", "/").rsplit("/", 1)[-1].rsplit(".", 1)[0]
    stem = re.sub(r"[_]+", " ", stem)
    stem = re.sub(r"[^A-Za-z0-9 .'!-]", "", stem)
    stem = " ".join(stem.split()).strip(" .'!-")
    return stem[:24].strip(" .'!-")


class Store:
    """The owner's own backgrounds (data/backgrounds/<name>.jpg)."""

    def __init__(self, folder: Path):
        self.dir = Path(folder)

    def names(self) -> list[str]:
        if not self.dir.is_dir():
            return []
        return sorted(p.stem for p in self.dir.glob("*.jpg") if NAME_RE.match(p.stem))

    def add(self, name: str, raw: bytes) -> None:
        name = " ".join(str(name).split())
        if not NAME_RE.match(name):
            raise ValueError("name: letters, numbers and spaces only (max 24)")
        if name.casefold() in {n.casefold() for n in BUILTIN} or name.casefold() in {n.casefold() for _, n in SPECIAL}:
            raise ValueError("that name is already used by a built-in background")
        if len(raw) > MAX_BYTES:
            raise ValueError("picture is too big (max 2.4 MB)")
        if name not in self.names() and len(self.names()) >= MAX_OWN:
            raise ValueError(f"only {MAX_OWN} own backgrounds, remove one first")
        try:
            img = Image.open(io.BytesIO(raw))
            img.load()
        except Exception:                               # noqa: BLE001
            raise ValueError("that file is not a picture") from None
        if img.width * img.height > 25_000_000:
            raise ValueError("picture is too large")
        img = ImageOps.exif_transpose(img).convert("RGB")
        img.thumbnail((1280, 960), Image.LANCZOS)
        self.dir.mkdir(parents=True, exist_ok=True)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=88)
        tmp = self.dir / (name + ".tmp")
        tmp.write_bytes(buf.getvalue())
        tmp.replace(self.dir / (name + ".jpg"))

    def remove(self, name: str) -> None:
        if not NAME_RE.match(str(name)):
            raise ValueError("bad name")
        try:
            (self.dir / (name + ".jpg")).unlink()
        except FileNotFoundError:
            pass

    def load(self, name: str) -> Image.Image:
        img = Image.open(self.dir / (name + ".jpg"))
        img.load()
        return img.convert("RGB")


def items(store: Store | None, off=()) -> list[tuple[str, str]]:
    """[(id, name)] the customer may pick, "my own background" first."""
    off = set(off)
    out = [(i, n) for i, n in SPECIAL if n not in off or i == "none"]
    out += [("g:" + n, n) for n in BUILTIN if n not in off]
    if store is not None:
        out += [("o:" + n, n) for n in store.names() if n not in off]
    return out


def group_of(bg_id: str) -> str:
    """Which tab the customer finds a background on."""
    kind, _, name = bg_id.partition(":")
    if kind == "o":
        return OWN_GROUP
    return GROUP_OF.get(name, "Plain")


def render(bg_id: str, size: tuple[int, int], store: Store | None = None) -> Image.Image:
    """The backdrop picture at `size` (cover-fitted for the owner's pictures)."""
    kind, _, name = bg_id.partition(":")
    size = (int(size[0]), int(size[1]))
    if kind == "g" and name in BUILTIN:
        return _cached(("g", name, size), lambda: BUILTIN[name](size))
    if kind == "o" and store is not None and name in store.names():
        try:
            stamp = (store.dir / (name + ".jpg")).stat().st_mtime_ns
        except OSError:
            stamp = 0
        return _cached(("o", str(store.dir), name, stamp, size), lambda: ImageOps.fit(store.load(name), size, Image.LANCZOS))
    raise LookupError("no such background")


def thumb(bg_id: str, store: Store | None = None, size=(160, 120)) -> Image.Image:
    if bg_id in ("none", "blur"):
        img = Image.new("RGB", size, (200, 205, 215))
        d = ImageDraw.Draw(img)
        d.ellipse([size[0] * .36, size[1] * .12, size[0] * .64, size[1] * .46], fill=(120, 128, 150))
        d.rounded_rectangle([size[0] * .22, size[1] * .5, size[0] * .78, size[1] * 1.1], radius=30, fill=(120, 128, 150))
        return img.filter(ImageFilter.GaussianBlur(3)) if bg_id == "blur" else img
    return render(bg_id, size, store)
