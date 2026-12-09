"""Solo "kasama": when one person is in the photo, a made-up companion is stuck next to them
so the receipt can joke that they are not alone.

Built-in companions are ORIGINAL drawings made in code (no real person, no existing cartoon
character, nothing downloaded). The owner can add pictures of their own (their own mascot or
artwork, or pictures they have the right to use) from the admin screen.
"""
from __future__ import annotations

import io
import random
import re
from collections import Counter, deque
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

import accessories

S = 2                      # drawing scale (drawn big, shrunk for smooth edges)
W, H = 240, 360
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 .'!-]{0,23}$")
MAX_CUSTOM = 60
MAX_BYTES = 1_500_000
INK = (20, 16, 10, 255)


def _canvas():
    img = Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0))
    return img, ImageDraw.Draw(img)


def _el(d, box, fill, w=5):
    d.ellipse([c * S for c in box], fill=fill, outline=INK, width=w * S)


def _rect(d, box, fill, r=18, w=5):
    d.rounded_rectangle([c * S for c in box], radius=r * S, fill=fill, outline=INK, width=w * S)


def _eyes(d, y, dx=28, cx=120, r=9):
    for x in (cx - dx, cx + dx):
        _el(d, (x - r, y - r, x + r, y + r), (255, 255, 255, 255), 3)
        _el(d, (x - 3, y - 3, x + 3, y + 3), INK, 1)


def _smile(d, cx, y, w=44, h=22):
    d.arc([(cx - w // 2) * S, (y - h // 2) * S, (cx + w // 2) * S, (y + h // 2) * S], 15, 165, fill=INK, width=4 * S)


def _ghost():
    img, d = _canvas()
    d.polygon([(c[0] * S, c[1] * S) for c in
               [(40, 330), (40, 150), (60, 70), (120, 40), (180, 70), (200, 150), (200, 330),
                (175, 305), (150, 335), (120, 305), (90, 335), (65, 305)]],
              fill=(250, 250, 250, 255), outline=INK, width=5 * S)
    _eyes(d, 140); _el(d, (108, 168, 132, 200), INK, 1)
    return img


def _dog():
    img, d = _canvas()
    _rect(d, (60, 190, 180, 335), (196, 140, 80, 255), 40)
    _el(d, (55, 70, 185, 200), (205, 150, 90, 255))
    _el(d, (30, 85, 75, 185), (130, 85, 45, 255)); _el(d, (165, 85, 210, 185), (130, 85, 45, 255))
    _eyes(d, 125, 26); _el(d, (104, 145, 136, 168), INK, 1)
    d.arc([95 * S, 150 * S, 145 * S, 190 * S], 10, 170, fill=INK, width=4 * S)
    _rect(d, (95, 300, 115, 345), (205, 150, 90, 255), 8); _rect(d, (125, 300, 145, 345), (205, 150, 90, 255), 8)
    return img


def _cat():
    img, d = _canvas()
    _rect(d, (65, 195, 175, 335), (110, 110, 120, 255), 38)
    for y in (225, 255, 285):
        d.line([85 * S, y * S, 155 * S, y * S], fill=INK, width=4 * S)
    d.polygon([(58 * S, 110 * S), (70 * S, 40 * S), (112 * S, 82 * S)], fill=(120, 120, 130, 255), outline=INK, width=5 * S)
    d.polygon([(182 * S, 110 * S), (170 * S, 40 * S), (128 * S, 82 * S)], fill=(120, 120, 130, 255), outline=INK, width=5 * S)
    _el(d, (52, 70, 188, 205), (130, 130, 140, 255))
    _eyes(d, 130, 28); _el(d, (112, 150, 128, 162), (230, 120, 130, 255), 2)
    for s in (-1, 1):
        d.line([(120 + s * 20) * S, 160 * S, (120 + s * 62) * S, 150 * S], fill=INK, width=3 * S)
        d.line([(120 + s * 20) * S, 166 * S, (120 + s * 62) * S, 172 * S], fill=INK, width=3 * S)
    return img


def _robot():
    img, d = _canvas()
    d.line([120 * S, 40 * S, 120 * S, 70 * S], fill=INK, width=5 * S); _el(d, (108, 24, 132, 48), (230, 80, 70, 255), 4)
    _rect(d, (55, 70, 185, 185), (170, 190, 205, 255), 22)
    _rect(d, (70, 195, 170, 320), (150, 170, 190, 255), 18)
    for x in (92, 148):
        _rect(d, (x - 16, 105, x + 16, 135), (255, 245, 140, 255), 6, 4)
    d.line([88 * S, 160 * S, 152 * S, 160 * S], fill=INK, width=5 * S)
    _rect(d, (95, 225, 145, 265), (255, 200, 90, 255), 8, 4)
    _rect(d, (88, 320, 112, 350), (110, 125, 140, 255), 6); _rect(d, (128, 320, 152, 350), (110, 125, 140, 255), 6)
    return img


def _cardboard():
    img, d = _canvas()
    brown = (196, 154, 108, 255)
    _el(d, (80, 40, 160, 130), brown)
    _rect(d, (55, 135, 185, 335), brown, 24)
    _eyes(d, 82, 18, r=7); _smile(d, 120, 108, 36, 16)
    d.line([75 * S, 175 * S, 165 * S, 175 * S], fill=(150, 112, 74, 255), width=3 * S)
    _rect(d, (95, 20, 145, 44), (245, 240, 200, 235), 3, 3)       # tape
    _rect(d, (95, 325, 145, 349), (245, 240, 200, 235), 3, 3)
    return img


def _angel():
    img, d = _canvas()
    for s in (-1, 1):
        d.polygon([((120 + s * 20) * S, 180 * S), ((120 + s * 105) * S, 140 * S), ((120 + s * 95) * S, 240 * S),
                   ((120 + s * 20) * S, 250 * S)], fill=(255, 255, 255, 255), outline=INK, width=5 * S)
    _rect(d, (70, 180, 170, 330), (255, 238, 170, 255), 40)
    _el(d, (75, 70, 165, 175), (255, 224, 190, 255))
    d.ellipse([85 * S, 38 * S, 155 * S, 62 * S], outline=(240, 190, 30, 255), width=7 * S)
    _eyes(d, 120, 20, r=7); _smile(d, 120, 148, 34, 18)
    return img


def _blob():
    img, d = _canvas()
    for x in (88, 152):
        d.line([x * S, 100 * S, (x - 8 if x < 120 else x + 8) * S, 50 * S], fill=INK, width=4 * S)
        _el(d, (x - 20 - (8 if x < 120 else -8), 20, x + 20 - (8 if x < 120 else -8), 62), (255, 255, 255, 255), 4)
        _el(d, (x - 6 - (8 if x < 120 else -8), 36, x + 6 - (8 if x < 120 else -8), 50), INK, 1)
    _el(d, (40, 95, 200, 335), (120, 200, 170, 255), 5)
    _smile(d, 120, 220, 70, 36)
    for x, y in ((75, 270), (160, 285), (105, 300)):
        _el(d, (x - 6, y - 6, x + 6, y + 6), (90, 170, 140, 255), 2)
    return img


def _chicken():
    img, d = _canvas()
    _el(d, (45, 150, 195, 330), (255, 250, 240, 255))
    _el(d, (70, 70, 170, 175), (255, 250, 240, 255))
    for x in (95, 120, 145):
        _el(d, (x - 14, 42, x + 14, 82), (225, 60, 55, 255), 4)
    d.polygon([(105 * S, 120 * S), (135 * S, 120 * S), (120 * S, 146 * S)], fill=(250, 170, 40, 255), outline=INK, width=4 * S)
    _eyes(d, 105, 22, r=7)
    _el(d, (150, 215, 215, 285), (240, 235, 220, 255), 4)
    for x in (95, 135):
        d.line([x * S, 328 * S, x * S, 352 * S], fill=(250, 170, 40, 255), width=6 * S)
    return img


BUILTIN = {
    "Ghost Buddy": _ghost, "Street Pup": _dog, "Alley Cat": _cat, "Robot Pal": _robot,
    "Cardboard Crush": _cardboard, "Your Angel": _angel, "Imaginary Friend": _blob, "Hero Chicken": _chicken,
}
# Older names, so a sticker the owner switched off before the English rename stays off.
RENAMED = {"Multo ng Barkada": "Ghost Buddy", "Tuta ni Kuya": "Street Pup", "Pusang Kalye": "Alley Cat",
           "Robot Tropa": "Robot Pal", "Anghel Mo": "Your Angel", "Manok na Bida": "Hero Chicken"}


def draw_builtin(name: str) -> Image.Image:
    return BUILTIN[name]().resize((W, H), Image.LANCZOS)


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
        if name in BUILTIN or name in accessories.BUILTIN:
            raise ValueError("that name is already used by a built-in companion")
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
    """[(id, name)] of stickers the customer may get. id = "b:<name>" (built-in companion), "a:<name>" (accessory:
    hat, mustache ...) or "o:<name>" (owner's)."""
    off = {RENAMED.get(n, n) for n in off}
    items = [("b:" + n, n) for n in BUILTIN if builtin and n not in off]
    if store is not None:
        items += [("o:" + n, n) for n in store.names() if n not in off]
    if not items and builtin is False and store is not None and not store.names():
        items = [("b:" + n, n) for n in BUILTIN if n not in off]      # nothing of the owner's yet: do not show an empty tray
    if accessories_on:
        items += [("a:" + n, n) for n in accessories.BUILTIN if n not in off]
    return items


def default_h(item_id: str) -> float:
    kind, _, name = item_id.partition(":")
    return accessories.DEFAULT_H.get(name, 0.36) if kind == "a" else 0.36


def art_for(item_id: str, store: Store | None) -> Image.Image:
    kind, _, name = item_id.partition(":")
    if kind == "b" and name in BUILTIN:
        return draw_builtin(name)
    if kind == "a" and name in accessories.BUILTIN:
        return accessories.draw(name)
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


def _stick(base: Image.Image, comp: Image.Image, cx: float, cy: float, h_frac: float, rot: float = 0.0) -> None:
    """Paste one sticker (white outline) centred at (cx, cy) fractions of the photo, height h_frac,
    turned `rot` degrees clockwise (like the preview on screen)."""
    h = max(8, int(base.height * h_frac))
    c = comp.resize((max(1, int(comp.width * h / comp.height)), h), Image.LANCZOS)
    grow = c.getchannel("A").filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(1))
    st = Image.new("RGBA", c.size, (255, 255, 255, 0))
    st.paste((255, 255, 255, 255), mask=grow)
    st.alpha_composite(c)
    if rot % 360:
        st = st.rotate(-rot, resample=Image.BICUBIC, expand=True)      # PIL turns counter-clockwise
    x = int(cx * base.width - st.width / 2)
    y = int(cy * base.height - st.height / 2)
    base.paste(st.convert("RGB"), (x, y), st.getchannel("A"))


def composite_many(photo: Image.Image, placed) -> Image.Image:
    """placed = [(art RGBA, cx, cy, h_frac[, rot_degrees])] -> new RGB photo with every sticker where the customer put it."""
    base = photo.convert("RGB").copy()
    for art, cx, cy, hf, *rest in placed:
        _stick(base, art, cx, cy, hf, rest[0] if rest else 0.0)
    return base
