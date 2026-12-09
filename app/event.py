"""Event type: a photo strip with several frames (V2.0).

The customer picks a template (how many frames and which style); the booth takes one picture per frame
(each with its own countdown) and prints them on one strip with the event name, date, optional logo and QR.

All templates here are generic designs drawn by code (no copyrighted characters or logos). A template is only data:
how many frames, how many columns, the frame shape and a drawing style, so adding one needs no new drawing code
unless it is a brand new style.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parent))
import receipt as R  # noqa: E402

# id, name shown to the customer, frames, columns, frame height/width, style
TEMPLATES: list[dict] = [
    {"id": "single", "name": "Souvenir", "frames": 1, "cols": 1, "ratio": 1.0, "style": "polaroid"},
    {"id": "strip2", "name": "Film strip 2", "frames": 2, "cols": 1, "ratio": 0.75, "style": "film"},
    {"id": "strip3", "name": "Photo strip 3", "frames": 3, "cols": 1, "ratio": 0.75, "style": "classic"},
    {"id": "strip4", "name": "Photo strip 4", "frames": 4, "cols": 1, "ratio": 0.62, "style": "classic"},
    {"id": "grid4", "name": "Grid 2x2", "frames": 4, "cols": 2, "ratio": 1.0, "style": "classic"},
    # free layouts: "rects" are (x, y, w, h) in units of the printable width (like the mixed-size frames of photo-booth sheets)
    {"id": "mosaic3", "name": "Big and two", "frames": 3, "style": "classic", "area": 1.12,
     "rects": [(0.0, 0.0, 1.0, 0.62), (0.0, 0.64, 0.49, 0.48), (0.51, 0.64, 0.49, 0.48)]},
    {"id": "stagger2", "name": "Stagger 2", "frames": 2, "style": "classic", "area": 1.34,
     "rects": [(0.0, 0.0, 0.62, 0.62), (0.38, 0.72, 0.62, 0.62)]},
    {"id": "mosaic4", "name": "Big and three", "frames": 4, "style": "classic", "area": 1.18,
     "rects": [(0.0, 0.0, 1.0, 0.74), (0.0, 0.78, 0.32, 0.40), (0.34, 0.78, 0.32, 0.40), (0.68, 0.78, 0.32, 0.40)]},
    {"id": "tall3", "name": "Tall and two", "frames": 3, "style": "classic", "area": 1.0,
     "rects": [(0.0, 0.0, 0.6, 1.0), (0.62, 0.0, 0.38, 0.49), (0.62, 0.51, 0.38, 0.49)]},
    {"id": "gazette", "name": "Gazette", "frames": 1, "cols": 1, "ratio": 0.75, "style": "gazette"},
    {"id": "wanted", "name": "Wanted", "frames": 1, "cols": 1, "ratio": 1.0, "style": "wanted"},
]
BY_ID = {t["id"]: t for t in TEMPLATES}
GAP = 12


def available(off=()) -> list[dict]:
    """Templates the owner left on (at least one is always returned)."""
    on = [t for t in TEMPLATES if t["id"] not in set(off)]
    return on or [TEMPLATES[2]]


def get(tid: str) -> dict:
    if tid not in BY_ID:
        raise KeyError(tid)
    return BY_ID[tid]


def frame_aspect(tpl: dict, i: int = 0) -> float:
    """Width / height of frame i, so the camera preview can show what the frame will keep."""
    if "rects" in tpl:
        rx, ry, rw, rh = tpl["rects"][min(max(i, 0), len(tpl["rects"]) - 1)]
        return rw / rh
    return 1.0 / tpl["ratio"]


FIT_CENTER_Y = 0.4          # how _fit places the crop window vertically (a little high, faces stay in)


def _fit(photo: Image.Image, w: int, h: int) -> Image.Image:
    """Fill the frame (centered crop, a little higher so faces stay in)."""
    return ImageOps.fit(photo.convert("RGB"), (w, h), Image.LANCZOS, centering=(0.5, FIT_CENTER_Y))


def _placeholder(w: int, h: int) -> Image.Image:
    im = Image.new("1", (w, h), 1)
    d = ImageDraw.Draw(im)
    for x in range(-h, w, 10):                       # light diagonal hatching: "your photo goes here"
        d.line([(x, h), (x + h, 0)], fill=0, width=1)
    return im


def _frame_size(tpl: dict, p: "R._Page") -> tuple[int, int]:
    if "rects" in tpl:
        return p.avail, int(p.avail * tpl["area"])
    cols = tpl["cols"]
    if cols == 1:
        fw = (int(p.avail * (0.82 if tpl["style"] in ("film", "polaroid") else 0.9)) // 8) * 8
    else:
        fw = ((p.avail - GAP * (cols - 1)) // cols // 8) * 8
    return fw, int(fw * tpl["ratio"])


def _tile(photo, fw: int, fh: int, tune) -> Image.Image:
    if photo is None:
        return _placeholder(fw, fh)
    return R.prepare_photo(_fit(photo, fw, fh), fw, fh, tune)


def _place(p: "R._Page", tpl: dict, photos: list, fw: int, fh: int, *, frame_outline: bool = True, x_shift: int = 0) -> None:
    """Draw all frames (rows of `cols`) starting at p.y."""
    if "rects" in tpl:                                   # free layout: fw x fh is the whole area
        x0 = (p.w - fw) // 2
        for i, (rx, ry, rw, rh) in enumerate(tpl["rects"]):
            w, h = max(8, int(fw * rw) // 8 * 8), max(8, int(fw * rh))
            x, y = x0 + int(fw * rx), p.y + int(fw * ry)
            p.img.paste(_tile(photos[i] if i < len(photos) else None, w, h, p.look.tune), (x, y))
            p.slots.append((x, y, w, h, i, "fit"))
            if frame_outline:
                p.d.rectangle([x - 2, y - 2, x + w + 1, y + h + 1], outline=0, width=2)
        p.y += fh + GAP
        return
    cols, n = tpl["cols"], tpl["frames"]
    for row_start in range(0, n, cols):
        row = list(range(row_start, min(n, row_start + cols)))
        total = len(row) * fw + (len(row) - 1) * GAP
        x0 = (p.w - total) // 2 + x_shift
        for k, i in enumerate(row):
            x = x0 + k * (fw + GAP)
            p.img.paste(_tile(photos[i] if i < len(photos) else None, fw, fh, p.look.tune), (x, p.y))
            p.slots.append((x, p.y, fw, fh, i, "fit"))
            if frame_outline:
                p.d.rectangle([x - 2, p.y - 2, x + fw + 1, p.y + fh + 1], outline=0, width=2)
        p.y += fh + GAP


def _big(p: "R._Page", text: str, scale: float):
    return ImageFont.truetype(R._find_fonts(p.look.face)[1], int(p._size * scale))


def _when_text(when: dt.datetime) -> str:
    return f"{R._date_text(when)}  {when:%H:%M}"


def _footer(p: "R._Page", when, name, footer, brand) -> None:
    p.rule()
    p.center(_when_text(when), p.f)
    if footer:
        p.gap(4)
        p.center(footer, p.fb)
    if brand and (brand.promo_url or brand.promo_text):
        p.gap(8)
        p.promo(brand.promo_text, brand.promo_url)


def render_strip(tpl: dict, photos: list, when: dt.datetime, *, name: str = "", tagline: str = "", footer: str = "",
                 width: int = 576, look: "R.Look | None" = None, brand: "R.Brand | None" = None,
                 slots: list | None = None) -> Image.Image:
    """The printable strip, 1-bit, `width` dots wide. photos[i] may be None (a hatched empty frame, used for previews)."""
    p = R._Page(width, look)
    style = tpl["style"]
    fw, fh = _frame_size(tpl, p)
    name = (name or "").strip()

    if brand and brand.logo is not None:
        p.logo(brand.logo)

    if style == "gazette":
        title = f"THE {name.upper()} GAZETTE" if name else "THE DAILY GAZETTE"
        p.d.rectangle([p.pad, p.y, p.w - p.pad, p.y + 3], fill=0)
        p.gap(10)
        p.center(title, p.fh)
        p.gap(4)
        p.d.rectangle([p.pad, p.y, p.w - p.pad, p.y + 1], fill=0)
        p.gap(4)
        p.left_right("SPECIAL EDITION", R._date_text(when), p.f)
        p.d.rectangle([p.pad, p.y, p.w - p.pad, p.y + 3], fill=0)
        p.gap(12)
        p.center((tagline or "EXTRA! EXTRA! A GREAT TIME HAD BY ALL").upper(), p.fb)
        p.gap(10)
        _place(p, tpl, photos, fw, fh)
        _footer(p, when, name, footer, brand)
    elif style == "wanted":
        p.center("WANTED", _big(p, "WANTED", 3.0))
        p.gap(2)
        p.rule()
        p.gap(6)
        _place(p, tpl, photos, fw, fh)
        p.center((tagline or "FOR HAVING TOO MUCH FUN").upper(), p.fb)
        p.center("REWARD: ONE GOOD MEMORY", p.f)
        if name:
            p.center(f"LAST SEEN AT {name.upper()}", p.f)
        _footer(p, when, name, footer, brand)
    elif style == "film":
        if name:
            p.center(name.upper(), p.fh)
        if tagline:
            p.center(tagline, p.fi)
        p.gap(8)
        band_w = fw + 2 * 34
        top = p.y
        total_h = tpl["frames"] * (fh + GAP) + GAP
        x0 = (p.w - band_w) // 2
        p.d.rectangle([x0, top, x0 + band_w, top + total_h], fill=0)
        for yy in range(top + 8, top + total_h - 14, 26):          # sprocket holes
            for xx in (x0 + 9, x0 + band_w - 25):
                p.d.rectangle([xx, yy, xx + 16, yy + 12], fill=1)
        p.y = top + GAP
        for i in range(tpl["frames"]):
            p.img.paste(_tile(photos[i] if i < len(photos) else None, fw, fh, p.look.tune), (x0 + 34, p.y))
            p.slots.append((x0 + 34, p.y, fw, fh, i, "fit"))
            p.y += fh + GAP
        p.y = top + total_h + 10
        _footer(p, when, name, footer, brand)
    elif style == "polaroid":
        bw = fw + 30
        bh = fh + 30 + 62
        x0 = (p.w - bw) // 2
        p.d.rectangle([x0, p.y, x0 + bw, p.y + bh], outline=0, width=3)
        p.img.paste(_tile(photos[0] if photos else None, fw, fh, p.look.tune), (x0 + 15, p.y + 15))
        p.slots.append((x0 + 15, p.y + 15, fw, fh, 0, "fit"))
        p.d.rectangle([x0 + 13, p.y + 13, x0 + 15 + fw + 1, p.y + 15 + fh + 1], outline=0, width=2)
        cap = (name or tagline or "Memories").upper()
        font = p.fh if p.fh.getlength(cap) < bw - 20 else p.fb
        p.d.text((p.w / 2 - font.getlength(cap) / 2, p.y + 15 + fh + 16), cap, font=font, fill=0)
        p.y += bh + 14
        if tagline and name:
            p.center(tagline, p.fi)
        _footer(p, when, name, footer, brand)
    else:                                                          # classic
        if name:
            p.center(name.upper(), p.fh)
        if tagline:
            p.center(tagline, p.fi)
        p.rule()
        p.gap(6)
        _place(p, tpl, photos, fw, fh)
        _footer(p, when, name, footer, brand)
    if slots is not None:
        slots.extend(p.slots)
    return p.finish()


def thumbnail(tpl: dict, width: int = 240) -> Image.Image:
    """Small picture of the template for the selector screen (hatched empty frames)."""
    img = render_strip(tpl, [], dt.datetime(2026, 1, 1, 12, 0), name="Your event", width=384 if width <= 384 else 576,
                       look=R.Look(margin=24))
    return img.convert("L")
