"""Event type: a photo strip with several frames (V2.0).

The customer picks a template (how many frames and which style); the booth takes one picture per frame
(each with its own countdown) and prints them on one strip with the event name, date, optional logo and QR.

All templates here are generic designs drawn by code (no copyrighted characters or logos). A template is only data:
how many frames, how many columns, the frame shape and a drawing style, so adding one needs no new drawing code
unless it is a brand new style.
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parent))
import calendar_art  # noqa: E402
import decor  # noqa: E402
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
    # aesthetic set (drawn decorations, script titles)
    {"id": "bunting4", "name": "Party bunting 2x2", "frames": 4, "cols": 2, "ratio": 1.0, "style": "bunting"},
    {"id": "ribbon2", "name": "Ribbon duo", "frames": 2, "cols": 1, "ratio": 0.8, "style": "ribbon"},
    {"id": "elegant3", "name": "Elegant strip 3", "frames": 3, "cols": 1, "ratio": 0.72, "style": "elegant"},
    {"id": "scrap3", "name": "Scrapbook 3", "frames": 3, "cols": 1, "ratio": 0.8, "style": "scrap"},
    {"id": "arch1", "name": "Arch window", "frames": 1, "cols": 1, "ratio": 1.25, "style": "arch"},
    # one picture, printed 6 times as round stickers with a dotted cut line (use sticker paper in the printer)
    {"id": "sticker6", "name": "Sticker sheet (6 round)", "frames": 1, "cols": 2, "ratio": 1.0, "style": "sticker",
     "shape": "circle", "rows": 3},
    {"id": "stickersq", "name": "Sticker sheet (6 square)", "frames": 1, "cols": 2, "ratio": 1.0, "style": "sticker",
     "shape": "square", "rows": 3},
    {"id": "stickerrect", "name": "Sticker sheet (4 portrait)", "frames": 1, "cols": 2, "ratio": 1.3, "style": "sticker",
     "shape": "rect", "rows": 2},
    # one portrait photo under a magazine cover the owner made with the Art maker (or imported): the cover's masthead
    # and cover lines are a see-through overlay laid on the photo (booth.covers). Shown only while a cover is on.
    {"id": "magazine", "name": "Magazine cover", "frames": 1, "cols": 1, "ratio": 4 / 3, "style": "magazine"},
]
MAGAZINE = "magazine"

# Calendar booth types (not in TEMPLATES: the customer never picks them in the layout list, the booth sets them).
# One photo frame is 1.43 : 1 (landscape) on every calendar page, so the colour pages and the receipt agree.
CAL_RATIO = 0.7
CAL_TEMPLATES = {
    "month": {"id": "cal_month", "name": "Calendar (1 month)", "frames": 1, "cols": 1, "ratio": CAL_RATIO,
              "style": "calendar", "cal_kind": "month"},
    "twelve": {"id": "cal_twelve", "name": "Calendar (12 months)", "frames": 12, "cols": 1, "ratio": CAL_RATIO,
               "style": "calendar", "cal_kind": "twelve"},
    "year": {"id": "cal_year", "name": "Calendar (whole year)", "frames": 1, "cols": 1, "ratio": CAL_RATIO,
             "style": "calendar", "cal_kind": "year"},
}


def calendar_template(kind: str, year: int, month: int = 1) -> dict:
    """The template of a calendar booth type for this year (and month, for the one-month type)."""
    if kind not in CAL_TEMPLATES:
        raise KeyError(kind)
    calendar_art.check_period(year, month)
    return {**CAL_TEMPLATES[kind], "cal_year": year, "cal_month": month}


# Masterpiece Me (not in TEMPLATES either): one picture, the painting with the customer's face in it, in a drawn
# gallery frame with a small plaque (the painting's title and "after <painter>, <year>"). The frame takes the
# painting's own shape, so `ratio` is set for each painting.
def masterpiece_template(ratio: float, title: str = "", line: str = "") -> dict:
    ratio = min(max(float(ratio), 0.5), 1.8)
    return {"id": "masterpiece", "name": "Masterpiece Me", "frames": 1, "cols": 1, "ratio": ratio,
            "style": "masterpiece", "mp_title": str(title)[:60], "mp_line": str(line)[:90]}


BY_ID = {t["id"]: t for t in TEMPLATES}
GAP = 12
DECOR_STYLES = ("bunting", "ribbon", "elegant", "scrap", "arch")
DECOR_GAP = 30           # room for the double frame lines between pictures


def _gap(tpl: dict) -> int:
    return DECOR_GAP if tpl["style"] in DECOR_STYLES else GAP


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
    if tpl["style"] in DECOR_STYLES:
        room = p.avail - 2 * 14
        fw = (int(room * (0.72 if tpl["style"] in ("scrap", "arch") else 0.9)) // 8) * 8 if cols == 1 \
            else ((room - DECOR_GAP * (cols - 1)) // cols // 8) * 8
    elif tpl["style"] == "magazine":                 # the cover uses the whole paper width
        fw = (p.avail // 8) * 8
    elif tpl["style"] == "masterpiece":              # room on both sides for the drawn gallery frame
        fw = (int(p.avail * 0.8) // 8) * 8
        if fw * tpl["ratio"] > p.avail * 1.25:      # a very tall painting: keep the print a sensible length
            fw = (int(p.avail * 1.25 / tpl["ratio"]) // 8) * 8
    elif cols == 1:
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
    gap = _gap(tpl)
    for row_start in range(0, n, cols):
        row = list(range(row_start, min(n, row_start + cols)))
        total = len(row) * fw + (len(row) - 1) * gap
        x0 = (p.w - total) // 2 + x_shift
        for k, i in enumerate(row):
            x = x0 + k * (fw + gap)
            p.img.paste(_tile(photos[i] if i < len(photos) else None, fw, fh, p.look.tune), (x, p.y))
            p.slots.append((x, p.y, fw, fh, i, "fit"))
            if frame_outline:
                p.d.rectangle([x - 2, p.y - 2, x + fw + 1, p.y + fh + 1], outline=0, width=2)
        p.y += fh + gap


def _big(p: "R._Page", text: str, scale: float):
    return ImageFont.truetype(R._find_fonts(p.look.face)[1], int(p._size * scale))


def _name_line(p: "R._Page", text: str, scale: float = 1.0) -> None:
    """The event name big, in the chosen script font (or the receipt font when none is chosen)."""
    if p.look.title_font != "mono":
        p.title(text, p.fh, scale)
    else:
        p.center(text.upper(), p.fh)


def _script_or_none(p: "R._Page", text: str, scale: float = 2.4):
    """Script picture of `text`; falls back to the receipt's own script font (Pacifico) so the style never looks bare."""
    fid = p.look.title_font if p.look.title_font != "mono" else "pacifico"
    return decor.script(text, fid, p.avail - 40, int(p._size * scale))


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
            _name_line(p, name)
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
    elif style in ("bunting", "ribbon", "elegant"):
        title = (name or {"bunting": "Happy Day", "ribbon": "Good Times", "elegant": "Our Moments"}[style]).strip()
        img = _script_or_none(p, title)
        if style == "bunting":
            p.y += decor.bunting(p.d, p.w, p.pad, p.y)
            if img is not None:
                p.img.paste(img, ((p.w - img.width) // 2, p.y))
                p.y += img.height
        elif style == "ribbon":
            p.y += 4
            p.y += decor.ribbon(p.img, p.d, p.w, p.y, img)
        else:
            decor.heart(p.d, p.w / 2, p.y + 10, 8)
            p.y += 26
            if img is not None:
                p.img.paste(img, ((p.w - img.width) // 2, p.y))
                p.y += img.height
        if tagline:
            p.center(tagline, p.fi)
        p.y += decor.sparkle_rule(p.d, p.w, p.pad, p.y + 2, "heart" if style == "elegant" else "star") + 12
        start = len(p.slots)
        _place(p, tpl, photos, fw, fh, frame_outline=False)
        for x, y, w, h, *_ in p.slots[start:]:
            decor.double_frame(p.d, x, y, w, h, radius=12 if style == "bunting" else 0)
        _footer(p, when, name, footer, brand)
    elif style == "scrap":
        title = (name or "Scrapbook").strip()
        img = _script_or_none(p, title)
        if img is not None:
            p.img.paste(img, ((p.w - img.width) // 2, p.y))
            p.y += img.height
        if tagline:
            p.center(tagline, p.fi)
        p.gap(16)
        for i in range(tpl["frames"]):
            card_w, card_h = fw + 24, fh + 24 + 34
            shift = (-1) ** i * 18
            x0 = (p.w - card_w) // 2 + shift
            p.d.rectangle([x0, p.y, x0 + card_w, p.y + card_h], outline=0, width=3)
            px, py = x0 + 12, p.y + 12
            p.img.paste(_tile(photos[i] if i < len(photos) else None, fw, fh, p.look.tune), (px, py))
            p.slots.append((px, py, fw, fh, i, "fit"))
            p.d.rectangle([px - 2, py - 2, px + fw + 1, py + fh + 1], outline=0, width=1)
            decor.tape(p.img, x0 + card_w // 2, p.y + 2, -7 if i % 2 == 0 else 7)
            decor.star(p.d, x0 + card_w - 22, p.y + fh + 36, 8 if i % 2 == 0 else 6)
            decor.heart(p.d, x0 + 22, p.y + fh + 38, 7)
            p.y += card_h + 18
        _footer(p, when, name, footer, brand)
    elif style == "sticker":
        line = bool(p.look.cut_line)                 # dotted cut line (owner switch); off = stickers sit close together
        gap_x = 30 if line else 8
        gap_y = 26 if line else 8
        w_ = (min(fw, (p.avail - gap_x - 12) // 2) // 8) * 8
        h_ = int(w_ * tpl["ratio"]) if tpl.get("shape") == "rect" else w_
        shape = tpl.get("shape", "circle")
        radius = {"circle": w_ // 2, "square": w_ // 8, "rect": w_ // 10}[shape]
        if name:
            _name_line(p, name)
        p.gap(10)
        tile = _tile(photos[0] if photos else None, w_, h_, p.look.tune)
        mask = decor.circle_mask(w_) if shape == "circle" else decor.rounded_mask(w_, h_, radius)
        x0 = (p.w - (2 * w_ + gap_x)) // 2
        for _row in range(tpl.get("rows", 3)):
            for col in range(2):
                x = x0 + col * (w_ + gap_x)
                p.img.paste(tile, (x, p.y), mask)
                if line:
                    if shape == "circle":
                        decor.dotted_circle(p.d, x, p.y, w_, 6)
                    else:
                        decor.dotted_rrect(p.d, x, p.y, w_, h_, radius, 6)
                p.slots.append((x, p.y, w_, h_, 0, "fit", mask))
            p.y += h_ + gap_y
        if line:
            p.center("CUT ALONG THE DOTS", p.f)
            p.gap(4)
        _footer(p, when, name, footer, brand)
    elif style == "arch":
        title = (name or "Memories").strip()
        img = _script_or_none(p, title)
        if img is not None:
            p.img.paste(img, ((p.w - img.width) // 2, p.y))
            p.y += img.height
        if tagline:
            p.center(tagline, p.fi)
        p.gap(14)
        x, y = (p.w - fw) // 2, p.y + 12
        mask = decor.arch_mask(fw, fh)
        p.img.paste(_tile(photos[0] if photos else None, fw, fh, p.look.tune), (x, y), mask)
        decor.arch_outline(p.d, x, y, fw, fh, 3, 3)
        decor.arch_outline(p.d, x, y, fw, fh, 11, 1)
        p.slots.append((x, y, fw, fh, 0, "fit", mask))
        for sx, sy, r in ((x - 24, y + fh // 3, 9), (x + fw + 24, y + fh // 2, 7), (x + fw + 20, y + fh // 4, 5)):
            decor.star(p.d, sx, sy, r)
        p.y = y + fh + 26
        p.y += decor.sparkle_rule(p.d, p.w, p.pad, p.y, "heart") + 6
        _footer(p, when, name, footer, brand)
    elif style == "calendar":                                      # one month page: the photo, then the month's grid
        if name:
            _name_line(p, name)
        if tagline:
            p.center(tagline, p.fi)
        p.gap(6)
        _place(p, tpl, photos, fw, fh)
        calendar_art.draw_month_1bit(p, tpl["cal_year"], tpl["cal_month"])
        _footer(p, when, name, footer, brand)
    elif style == "masterpiece":                                   # the painting in a gallery frame, with its plaque
        if name:
            _name_line(p, name)
        p.gap(10)
        x = (p.w - fw) // 2
        y = p.y + 18
        for k, wd in ((18, 3), (11, 1), (5, 2)):               # outer moulding, inner line, slip next to the picture
            p.d.rectangle([x - k, y - k, x + fw + k - 1, y + fh + k - 1], outline=0, width=wd)
        for cx, cy in ((x - 18, y - 18), (x + fw + 17, y - 18), (x - 18, y + fh + 17), (x + fw + 17, y + fh + 17)):
            p.d.rectangle([cx - 4, cy - 4, cx + 4, cy + 4], fill=0)        # corner blocks
        # an old painting is dark on purpose: no automatic brightening and only half the local contrast, so the
        # dark background stays dark and the face stands out (the owner's brightness and contrast still apply)
        tune = dataclasses.replace(p.look.tune, lift=False, local=p.look.tune.local // 2)
        p.img.paste(_tile(photos[0] if photos else None, fw, fh, tune), (x, y))
        p.slots.append((x, y, fw, fh, 0, "fit"))
        p.y = y + fh + 18 + 14
        title, line = tpl.get("mp_title", ""), tpl.get("mp_line", "")
        if title or line:                                          # the museum plaque
            top = p.y
            p.gap(8)
            if title:
                p.center(title, p.fb)
            if line:
                p.center(line, p.fi)
            p.gap(6)
            widest = max((p.d.textlength(t, font=f) for t, f in ((title, p.fb), (line, p.fi)) if t), default=0)
            pw = min(p.avail, max(int(fw * 0.6), int(widest) + 28))      # the plaque always holds both lines
            p.d.rectangle([(p.w - pw) // 2, top, (p.w + pw) // 2, p.y], outline=0, width=2)
            p.gap(8)
        if tagline:
            p.center(tagline, p.fi)
        _footer(p, when, name, footer, brand)
    elif style == "magazine":                                      # the cover carries its own title
        x = (p.w - fw) // 2
        p.img.paste(_tile(photos[0] if photos else None, fw, fh, p.look.tune), (x, p.y))
        p.slots.append((x, p.y, fw, fh, 0, "fit"))
        p.y += fh + 14
        if name:
            _name_line(p, name)
        if tagline:
            p.center(tagline, p.fi)
        _footer(p, when, name, footer, brand)
    else:                                                          # classic
        if name:
            _name_line(p, name)
        if tagline:
            p.center(tagline, p.fi)
        p.rule()
        p.gap(6)
        _place(p, tpl, photos, fw, fh)
        _footer(p, when, name, footer, brand)
    if slots is not None:
        slots.extend(p.slots)
    return p.finish()


def thumbnail(tpl: dict, width: int = 240, photo: Image.Image | None = None) -> Image.Image:
    """Small picture of the template for the selector screen (hatched empty frames, or `photo` in the first one,
    e.g. a sample person inside a magazine cover)."""
    img = render_strip(tpl, [photo] if photo is not None else [], dt.datetime(2026, 1, 1, 12, 0), name="Your event",
                       width=384 if width <= 384 else 576, look=R.Look(margin=24))
    return img.convert("L")
