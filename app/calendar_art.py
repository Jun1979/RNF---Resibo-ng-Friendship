"""Calendar pages for the photo booth (Calendar types).

Three booth types use this module:
  month   one page: the customer's photo and the month's grid. Printed 1-bit on the POS printer (draw_month_1bit,
          used by event.render_strip) and kept as a colour backup copy (render_month_page).
  twelve  twelve pages, one pose each, January to December: twelve prints, one colour contact sheet as the copy.
  year    one pose and all twelve months on one big page (11 x 17 inch tabloid shape). Colour only, no print.

Everything is drawn by code with the fonts shipped in app/fonts. Weeks start on Sunday. Philippine holidays are
NOT marked: the dates change by proclamation and a wrong red day on a calendar someone prints would be worse than none.
"""
from __future__ import annotations

import calendar
import io
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

FONTS = Path(__file__).resolve().parent / "fonts"
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
WEEKDAYS = ("SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT")
INITIALS = ("S", "M", "T", "W", "T", "F", "S")
KINDS = ("month", "twelve", "year")
MIN_YEAR, MAX_YEAR = 2000, 2100
FIT_CENTER_Y = 0.4                 # same crop bias as the strips: faces stay in
PAGE_SIZE = (1800, 2400)           # one month page (3:4)
YEAR_SIZE = (2400, 3708)           # tabloid / ledger 11 x 17 inch shape, ~218 dpi
INK = (38, 42, 58)
MUTED = (120, 126, 142)
# one accent colour per month (any month page looks like its own)
ACCENTS = ((47, 111, 237), (224, 69, 123), (38, 166, 91), (242, 158, 31), (228, 87, 46), (0, 150, 170),
           (120, 84, 214), (232, 107, 40), (30, 140, 120), (200, 72, 52), (150, 98, 60), (190, 40, 70))


def check_period(year, month=1) -> tuple[int, int]:
    """(year, month) as ints, or ValueError. bool is not accepted."""
    for v in (year, month):
        if isinstance(v, bool) or not isinstance(v, int):
            raise ValueError("year and month must be whole numbers")
    if not MIN_YEAR <= year <= MAX_YEAR:
        raise ValueError(f"year must be {MIN_YEAR}-{MAX_YEAR}")
    if not 1 <= month <= 12:
        raise ValueError("month must be 1-12")
    return year, month


def weeks(year: int, month: int) -> list[list[int]]:
    """Rows of 7 day numbers, Sunday first, 0 = no day."""
    check_period(year, month)
    return calendar.Calendar(firstweekday=6).monthdayscalendar(year, month)


# Colour designs for the phone copy and the whole-year page. `accent` None = each month keeps its own colour.
# The printed month on the receipt printer is black and white, so a design only changes the colour pages.
DESIGNS = {
    "classic": {"name": "Classic", "bg": (255, 255, 255), "bgmix": .9, "accent": None, "ink": INK, "muted": MUTED,
                "cell": (255, 255, 255), "cell_ink": None, "pattern": "none", "title": "Pacifico-Regular.ttf"},
    "sunset": {"name": "Sunset", "bg": (255, 236, 214), "accent": (232, 84, 60), "ink": (92, 38, 30), "muted": (160, 104, 84),
               "cell": (255, 250, 244), "pattern": "stripes", "pat": (255, 214, 176), "title": "Pacifico-Regular.ttf"},
    "ocean": {"name": "Ocean", "bg": (222, 242, 248), "accent": (0, 132, 166), "ink": (16, 56, 78), "muted": (96, 140, 160),
              "cell": (250, 254, 255), "pattern": "dots", "pat": (178, 224, 238), "title": "Pacifico-Regular.ttf"},
    "garden": {"name": "Garden", "bg": (231, 244, 226), "accent": (46, 133, 64), "ink": (28, 66, 38), "muted": (104, 140, 110),
               "cell": (252, 255, 250), "pattern": "dots", "pat": (196, 226, 188), "title": "PatrickHand-Regular.ttf"},
    "candy": {"name": "Candy", "bg": (253, 232, 244), "accent": (214, 62, 150), "ink": (84, 28, 66), "muted": (170, 110, 148),
              "cell": (255, 250, 253), "pattern": "confetti", "pat": (214, 62, 150), "title": "Pacifico-Regular.ttf"},
    "night": {"name": "Night", "bg": (22, 28, 52), "accent": (255, 196, 64), "ink": (240, 244, 255), "muted": (150, 162, 196),
              "cell": (40, 48, 82), "cell_ink": (240, 244, 255), "pattern": "confetti", "pat": (70, 82, 128), "title": "Pacifico-Regular.ttf"},
    "paper": {"name": "Paper", "bg": (247, 241, 228), "accent": (92, 70, 52), "ink": (60, 46, 36), "muted": (140, 124, 108),
              "cell": (255, 252, 244), "pattern": "stripes", "pat": (236, 226, 206), "title": "PatrickHand-Regular.ttf"},
}
DESIGN_IDS = tuple(DESIGNS)
DEFAULT_DESIGN = "classic"


def design_of(design) -> dict:
    return DESIGNS.get(design) or DESIGNS[DEFAULT_DESIGN]


def design_list() -> list:
    """For the screen: id, name and three colours of each design (a little swatch)."""
    out = []
    for did, d in DESIGNS.items():
        ac = d["accent"] or ACCENTS[0]
        out.append({"id": did, "name": d["name"], "colors": ["#%02x%02x%02x" % c for c in (d["bg"], ac, d["cell"])]})
    return out


def _theme(design, month: int) -> dict:
    d = design_of(design)
    ac = d["accent"] or accent(month)
    bg = tint(ac, d.get("bgmix", .9)) if d["accent"] is None else d["bg"]
    return {"ac": ac, "bg": bg, "ink": d["ink"], "muted": d["muted"], "cell": d["cell"], "cell_ink": d.get("cell_ink") or d["ink"],
            "sun": ac, "pattern": d["pattern"], "pat": d.get("pat") or tint(ac, .75), "title": d["title"],
            "dark": sum(bg) < 300}


def _pattern(img: Image.Image, th: dict, seed: str) -> None:
    """A quiet background pattern behind everything (drawn first)."""
    kind = th["pattern"]
    if kind == "none":
        return
    import random
    d = ImageDraw.Draw(img)
    W, H = img.size
    u = W / 18
    if kind == "dots":
        r = max(3, int(u * .12))
        for gy in range(0, int(H / u) + 2):
            for gx in range(0, int(W / u) + 2):
                x, y = gx * u + (u / 2 if gy % 2 else 0), gy * u
                d.ellipse([x - r, y - r, x + r, y + r], fill=th["pat"])
    elif kind == "stripes":
        step = int(u * .9)
        for k in range(-H, W, step):
            d.line([k, 0, k + H, H], fill=th["pat"], width=max(2, int(u * .12)))
    elif kind == "confetti":
        rng = random.Random(seed)
        for _ in range(70):
            x, y, r = rng.randint(0, W), rng.randint(0, H), rng.randint(int(u * .08), int(u * .2))
            if rng.random() < .5:
                d.ellipse([x - r, y - r, x + r, y + r], fill=th["pat"])
            else:
                d.rectangle([x - r, y - r // 2, x + r, y + r // 2], fill=th["pat"])


def accent(month: int) -> tuple[int, int, int]:
    return ACCENTS[(month - 1) % 12]


def tint(c, t: float) -> tuple[int, int, int]:
    """c mixed with white: t = 0 is c, 1 is white."""
    return tuple(int(v + (255 - v) * t) for v in c)


def _font(name: str, size: int) -> ImageFont.FreeTypeFont:
    for n in (name, "PatrickHand-Regular.ttf", "DejaVuSansMono-Bold.ttf"):
        try:
            return ImageFont.truetype(str(FONTS / n), max(8, int(size)))
        except OSError:
            continue
    return ImageFont.load_default()


def _title_font(size):
    return _font("Pacifico-Regular.ttf", size)


def _body_font(size):
    return _font("PatrickHand-Regular.ttf", size)


def _fit(photo: Image.Image | None, w: int, h: int) -> Image.Image:
    if photo is None:                                   # nothing taken yet: a soft grey placeholder
        return Image.new("RGB", (w, h), (225, 228, 235))
    return ImageOps.fit(photo.convert("RGB"), (w, h), Image.LANCZOS, centering=(0.5, FIT_CENTER_Y))


def _rounded_photo(img: Image.Image, d: ImageDraw.ImageDraw, photo, x: int, y: int, w: int, h: int, radius: int,
                   border: int, color) -> None:
    """The photo with rounded corners, a white border and a soft shadow."""
    sh = Image.new("L", (w + 2 * border + 80, h + 2 * border + 80), 0)
    ImageDraw.Draw(sh).rounded_rectangle([40, 52, 40 + w + 2 * border, 52 + h + 2 * border], radius + border, fill=90)
    sh = sh.filter(ImageFilter.GaussianBlur(16))
    img.paste(Image.new("RGB", sh.size, (40, 44, 60)), (x - border - 40, y - border - 40), sh)
    d.rounded_rectangle([x - border, y - border, x + w + border, y + h + border], radius + border, fill=(255, 255, 255))
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, w - 1, h - 1], radius, fill=255)
    img.paste(_fit(photo, w, h), (x, y), mask)
    d.rounded_rectangle([x - border, y - border, x + w + border, y + h + border], radius + border,
                        outline=tint(color, .55), width=max(2, border // 6))


def _text_c(d, xy, text, font, fill, stroke=0):
    d.text(xy, text, font=font, fill=fill, anchor="mm", stroke_width=stroke, stroke_fill=fill)


# ---------------------------------------------------------------- colour pages
def render_month_page(photo, year: int, month: int, size=PAGE_SIZE, name: str = "", design: str = DEFAULT_DESIGN) -> Image.Image:
    """One colour month page: the photo on top, the month's grid below."""
    check_period(year, month)
    W, H = size
    s = W / PAGE_SIZE[0]
    th = _theme(design, month)
    ac = th["ac"]
    img = Image.new("RGB", (W, H), th["bg"])
    _pattern(img, th, f"{design}{month}")
    d = ImageDraw.Draw(img)
    m = int(80 * s)
    ph = int(1100 * s)
    _rounded_photo(img, d, photo, m, m, W - 2 * m, ph, int(56 * s), int(16 * s), ac)
    ty = m + ph + int(150 * s)
    d.text((m + int(10 * s), ty), MONTHS[month - 1], font=_font(th["title"], 200 * s), fill=ac, anchor="lm")
    d.text((W - m - int(10 * s), ty + int(20 * s)), str(year), font=_body_font(150 * s), fill=th["ink"], anchor="rm",
           stroke_width=max(1, int(3 * s)), stroke_fill=th["ink"])
    cw = (W - 2 * m) / 7
    wy = ty + int(140 * s)
    for i, wd in enumerate(WEEKDAYS):
        _text_c(d, (m + (i + .5) * cw, wy), wd, _body_font(52 * s), ac if i == 0 else th["muted"], stroke=max(1, int(1.5 * s)))
    rows = weeks(year, month)
    gy = wy + int(50 * s)
    foot = int(70 * s) if name else int(30 * s)
    rh = min(int(120 * s), (H - gy - m // 2 - foot) / 6)
    gap = int(8 * s)
    nf = _body_font(66 * s)
    for r, week in enumerate(rows):
        for c, day in enumerate(week):
            if not day:
                continue
            x0, y0 = m + c * cw + gap, gy + r * rh + gap
            d.rounded_rectangle([x0, y0, x0 + cw - 2 * gap, y0 + rh - 2 * gap], int(18 * s), fill=th["cell"])
            _text_c(d, (x0 + (cw - 2 * gap) / 2, y0 + (rh - 2 * gap) / 2), str(day), nf, ac if c == 0 else th["cell_ink"],
                    stroke=max(1, int(2 * s)))
    if name:
        _text_c(d, (W / 2, H - m // 2 - int(20 * s)), name, _body_font(54 * s), th["muted"])
    return img


def _mini_month(img, d, x, y, w, h, year, month, s, th=None):
    """A small month for the year page: coloured title bar, weekday letters, the days."""
    th = th or _theme(DEFAULT_DESIGN, month)
    ac = accent(month) if design_is_monthly(th) else th["ac"]
    d.rounded_rectangle([x, y, x + w, y + h], int(26 * s), fill=th["cell"], outline=tint(ac, .6), width=max(2, int(3 * s)))
    bh = int(70 * s)
    d.rounded_rectangle([x, y, x + w, y + bh], int(26 * s), fill=ac)
    d.rectangle([x, y + bh - int(26 * s), x + w, y + bh], fill=ac)           # square off the bar's lower corners
    _text_c(d, (x + w / 2, y + bh / 2), MONTHS[month - 1], _body_font(52 * s), (255, 255, 255), stroke=max(1, int(2 * s)))
    pad = int(14 * s)
    cw = (w - 2 * pad) / 7
    wy = y + bh + int(26 * s)
    for i, ch in enumerate(INITIALS):
        _text_c(d, (x + pad + (i + .5) * cw, wy), ch, _body_font(32 * s), ac if i == 0 else th["muted"], stroke=max(1, int(1 * s)))
    top = wy + int(24 * s)
    rh = (y + h - pad - top) / 6
    nf = _body_font(38 * s)
    for r, week in enumerate(weeks(year, month)):
        for c, day in enumerate(week):
            if day:
                _text_c(d, (x + pad + (c + .5) * cw, top + (r + .5) * rh), str(day), nf, ac if c == 0 else th["cell_ink"],
                        stroke=max(1, int(1 * s)))


def design_is_monthly(th) -> bool:
    """True for the Classic design, where every month keeps its own colour."""
    return th.get("monthly", False)


def render_year_page(photo, year: int, size=YEAR_SIZE, name: str = "", design: str = DEFAULT_DESIGN) -> Image.Image:
    """The whole year on one tabloid-shaped page: one big photo, 12 small months under it."""
    check_period(year)
    W, H = size
    s = W / YEAR_SIZE[0]
    th = _theme(design, 1)
    monthly = design_of(design)["accent"] is None
    ac = (47, 111, 237) if monthly else th["ac"]
    th["monthly"] = monthly
    img = Image.new("RGB", (W, H), (250, 247, 240) if monthly else th["bg"])
    _pattern(img, th, f"{design}year")
    d = ImageDraw.Draw(img)
    m = int(100 * s)
    d.text((W / 2, m + int(130 * s)), str(year), font=_font(th["title"], 330 * s), fill=ac, anchor="mm")
    pw = int(1760 * s)                                   # the photo keeps the camera's shape (same as the month page)
    ph = int(pw * 0.7)
    py = m + int(300 * s)
    _rounded_photo(img, d, photo, (W - pw) // 2, py, pw, ph, int(64 * s), int(20 * s), ac)
    top = py + ph + int(70 * s)
    foot = int(90 * s) if name else int(20 * s)
    gap = int(40 * s)
    cw = (W - 2 * m - 2 * gap) / 3
    rh = (H - top - m // 2 - foot - 3 * gap) / 4
    for i in range(12):
        r, c = divmod(i, 3)
        _mini_month(img, d, int(m + c * (cw + gap)), int(top + r * (rh + gap)), int(cw), int(rh), year, i + 1, s, th)
    if name:
        _text_c(d, (W / 2, H - m // 2 - int(30 * s)), name, _body_font(60 * s), th["muted"])
    return img


def render_sheet(photos: list, year: int, name: str = "", design: str = DEFAULT_DESIGN) -> Image.Image:
    """Colour contact sheet of the twelve month pages (4 across, 3 down): the backup copy of a 12-pose calendar."""
    check_period(year)
    pw, ph = 600, 800
    gap, m = 30, 40
    img = Image.new("RGB", (4 * pw + 3 * gap + 2 * m, 3 * ph + 2 * gap + 2 * m), (250, 247, 240))
    for i in range(12):
        page = render_month_page(photos[i] if i < len(photos) else None, year, i + 1, (pw, ph), name, design)
        r, c = divmod(i, 4)
        img.paste(page, (m + c * (pw + gap), m + r * (ph + gap)))
    return img


# ---------------------------------------------------------------- pictures for the screen and the phone
def jpeg_bytes(img: Image.Image, limit: int) -> bytes:
    """JPEG of img no bigger than `limit` bytes: lower quality first, then a smaller picture."""
    img = img.convert("RGB")
    for scale in (1.0, .85, .7, .55, .4):
        im = img if scale == 1.0 else img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.LANCZOS)
        for q in (90, 84, 78, 70, 62):
            b = io.BytesIO()
            im.save(b, "JPEG", quality=q, optimize=True)
            if b.tell() <= limit:
                return b.getvalue()
    raise ValueError("calendar picture too large")


def preview_jpeg(img: Image.Image, long_edge: int = 1100) -> bytes:
    im = img.convert("RGB")
    im.thumbnail((long_edge, long_edge), Image.LANCZOS)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=82)
    return b.getvalue()


# ---------------------------------------------------------------- the 1-bit month for the POS printer
def draw_month_1bit(p, year: int, month: int) -> None:
    """The month's grid on a receipt page `p` (receipt._Page), at p.y. Sundays are bold. Uses only black and white."""
    check_period(year, month)
    d = p.d
    p.center(f"{MONTHS[month - 1].upper()} {year}", p.fh)
    p.gap(4)
    x0 = p.pad
    cw = p.avail / 7
    head_h = p.lh(p.fb) + 6
    rh = p.lh(p.f) + 10
    rows = weeks(year, month)
    top = p.y
    bottom = top + head_h + rh * len(rows)
    d.rectangle([x0, top, x0 + p.avail, bottom], outline=0, width=2)
    for i, wd in enumerate(WEEKDAYS):
        d.text((x0 + (i + .5) * cw, top + 3), wd[:2] if cw < 44 else wd, font=p.fb, fill=0, anchor="mt")
    d.line([x0, top + head_h, x0 + p.avail, top + head_h], fill=0, width=2)
    for i in range(1, 7):
        d.line([x0 + i * cw, top, x0 + i * cw, bottom], fill=0, width=1)
    for r, week in enumerate(rows):
        y = top + head_h + r * rh
        if r:
            d.line([x0, y, x0 + p.avail, y], fill=0, width=1)
        for c, day in enumerate(week):
            if day:
                d.text((x0 + (c + .5) * cw, y + rh / 2), str(day), font=p.fb if c == 0 else p.f, fill=0, anchor="mm")
    p.y = bottom + 8
