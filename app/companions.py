"""Stickers and companions the customer drags onto the photo: the owner's own pictures only.

There are no built-in drawings any more (the owner adds real art in the admin screen, by Browse or with the Art
maker in the hidden super-admin screen). A picture on a plain background gets its background removed. Ids:
"o:<name>". Old ids ("b:..." built-in companions, "a:..." accessories) are ignored quietly.
"""
from __future__ import annotations

import io
import random
import re
from collections import Counter, deque
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter, ImageOps

W, H = 240, 360
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 .'!-]{0,23}$")
MAX_CUSTOM = 60
MAX_BYTES = 1_500_000
BUILTIN: dict = {}             # kept empty so old callers and saved settings keep working


def has_real_alpha(img: Image.Image) -> bool:
    a = np.asarray(img.convert("RGBA").getchannel("A"))
    return float((a < 250).mean()) > 0.02


def ring_mask(h: int, w: int, t: int = 3) -> np.ndarray:
    m = np.zeros((h, w), bool)
    m[:t] = m[-t:] = True
    m[:, :t] = m[:, -t:] = True
    return m


def strip_background(img: Image.Image, tol: int = 60) -> Image.Image:
    """Many AI tools "export transparent" pictures with a checkerboard (or a flat colour) baked in as
    real pixels. Find the background colours along the picture's edge and clear everything of those
    colours that is connected to the edge. A picture that already has real transparency is untouched."""
    img = img.convert("RGBA")
    if has_real_alpha(img):
        return img
    a = np.asarray(img.convert("RGB"), dtype=np.int16)
    h, w, _ = a.shape
    ring = np.concatenate([a[:3].reshape(-1, 3), a[-3:].reshape(-1, 3), a[:, :3].reshape(-1, 3), a[:, -3:].reshape(-1, 3)])
    cnt = Counter(map(tuple, (ring // 24 * 24 + 12).tolist()))
    total = sum(cnt.values())
    keys = [np.array(k) for k, n in cnt.most_common(4) if n / total >= 0.06]
    if not keys:
        return img
    match = np.zeros((h, w), bool)
    for k in keys:
        match |= np.abs(a - k).sum(axis=2) <= tol
    # grey, not-white pixels too: dark checker squares come in many shades after compression.
    # The sticker's white outline is not grey-dark, so the flood stops there.
    grey = (a.max(axis=2) - a.min(axis=2) <= 28) & (a.max(axis=2) < 205)
    edge_grey = float(grey[ring_mask(h, w)].mean())
    if edge_grey > 0.5:
        match |= grey
    seen = np.zeros((h, w), bool)
    q = deque()
    for x in range(w):
        for y in (0, h - 1):
            if match[y, x] and not seen[y, x]:
                seen[y, x] = True; q.append((y, x))
    for y in range(h):
        for x in (0, w - 1):
            if match[y, x] and not seen[y, x]:
                seen[y, x] = True; q.append((y, x))
    while q:
        y, x = q.popleft()
        for ny, nx in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
            if 0 <= ny < h and 0 <= nx < w and match[ny, nx] and not seen[ny, nx]:
                seen[ny, nx] = True; q.append((ny, nx))
    if seen.mean() > 0.92 or seen.mean() < 0.02:        # not a real background: leave the picture alone
        return img
    alpha = np.where(seen, 0, 255).astype(np.uint8)
    out = img.copy()
    out.putalpha(Image.fromarray(alpha).filter(ImageFilter.MinFilter(3)))    # shave the fringe
    return out


class Store:
    """The owner's own companion pictures (data/companions/<name>.png)."""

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
        if len(raw) > MAX_BYTES:
            raise ValueError("picture is too big (max 1.5 MB)")
        if name not in self.names() and len(self.names()) >= MAX_CUSTOM:
            raise ValueError(f"only {MAX_CUSTOM} own stickers, remove one first")
        try:
            img = Image.open(io.BytesIO(raw))
            img.load()
        except Exception:                               # noqa: BLE001
            raise ValueError("that file is not a picture") from None
        if img.width * img.height > 25_000_000:
            raise ValueError("picture is too large")
        img = ImageOps.exif_transpose(img).convert("RGBA")
        img.thumbnail((W * 2, H * 2), Image.LANCZOS)
        self.dir.mkdir(parents=True, exist_ok=True)
        buf = io.BytesIO()
        img.save(buf, "PNG")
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

    _cache: dict = {}

    def load(self, name: str) -> Image.Image:
        path = self.dir / (name + ".png")
        key = (str(path), path.stat().st_mtime_ns)
        hit = Store._cache.get(key)
        if hit is None:
            img = Image.open(path)
            img.load()
            hit = strip_background(img.convert("RGBA"))
            Store._cache = {key: hit}                   # keep only the latest few
        return hit.copy()


def enabled_items(store: Store | None, builtin: bool = True, off=(), accessories_on: bool = False) -> list[tuple[str, str]]:
    """[(id, name)] of the owner's stickers the customer may get ("o:<name>"). `builtin` and `accessories_on` are old
    settings with nothing left to switch: kept so saved settings still load."""
    off = set(off)
    if store is None:
        return []
    return [("o:" + n, n) for n in store.names() if n not in off]


def default_h(item_id: str) -> float:
    return 0.36


def art_for(item_id: str, store: Store | None) -> Image.Image:
    kind, _, name = item_id.partition(":")
    if kind == "o" and store is not None and name in store.names():
        return store.load(name)
    raise LookupError("no such sticker")


def composite(photo: Image.Image, comp: Image.Image, rng: random.Random) -> Image.Image:
    """Stick `comp` (RGBA) at a side of the photo with a white sticker outline. Returns a new RGB photo."""
    base = photo.convert("RGB").copy()
    h = int(base.height * 0.62)
    c = comp.copy()
    c = c.resize((max(1, int(c.width * h / c.height)), h), Image.LANCZOS)
    alpha = c.getchannel("A")
    grow = alpha.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(1))
    sticker = Image.new("RGBA", c.size, (255, 255, 255, 0))
    sticker.paste((255, 255, 255, 255), mask=grow)
    sticker.alpha_composite(c)
    side_right = rng.random() < 0.5
    x = base.width - sticker.width - int(base.width * 0.02) if side_right else int(base.width * 0.02)
    y = base.height - sticker.height - int(base.height * 0.02)
    base.paste(sticker.convert("RGB"), (x, y), sticker.getchannel("A"))
    return base


def _stick(base: Image.Image, comp: Image.Image, cx: float, cy: float, h_frac: float, rot: float = 0.0, look=None) -> None:
    """Paste one sticker centred at (cx, cy) fractions of the photo, height h_frac, turned `rot` degrees clockwise
    (like the preview on screen). look = blend.Look: "outline" = white sticker outline, "blend" = no outline, with the
    photo's light and colour; both get a soft contact shadow. None = the old flat paste with the white outline."""
    h = max(8, int(base.height * h_frac))
    c = comp.resize((max(1, int(comp.width * h / comp.height)), h), Image.LANCZOS)
    if look is not None and look.sticker == "blend":
        st = c.copy()
    else:
        grow = c.getchannel("A").filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(1))
        st = Image.new("RGBA", c.size, (255, 255, 255, 0))
        st.paste((255, 255, 255, 255), mask=grow)
        st.alpha_composite(c)
    if rot % 360:
        st = st.rotate(-rot, resample=Image.BICUBIC, expand=True)      # PIL turns counter-clockwise
    x = int(cx * base.width - st.width / 2)
    y = int(cy * base.height - st.height / 2)
    if look is None:
        base.paste(st.convert("RGB"), (x, y), st.getchannel("A"))
        return
    import blend
    blend.lay_art(base, st, x, y, look)


def composite_many(photo: Image.Image, placed, look=None) -> Image.Image:
    """placed = [(art RGBA, cx, cy, h_frac[, rot_degrees])] -> new RGB photo with every sticker where the customer put it.
    look = blend.Look (how the stickers sit on the photo); None = flat paste with a white outline."""
    base = photo.convert("RGB").copy()
    for art, cx, cy, hf, *rest in placed:
        _stick(base, art, cx, cy, hf, rest[0] if rest else 0.0, look)
    return base
