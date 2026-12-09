"""Drawn decorations and handwriting titles for the receipt and the event templates.

Everything here is drawn by code (no copyrighted characters or logos). The thermal head only prints black or white,
so script text is rendered large with anti-aliasing, shrunk, then thresholded: the curves stay smooth and the thin
strokes do not break up into dots.
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
FONT_DIRS = [str(HERE / "fonts"), "/usr/share/fonts/truetype/dejavu", "/usr/share/fonts/TTF"]

# id -> (label shown in the admin, font file, extra stroke in dots at 3x, so thin letters survive the thermal head)
TITLE_FONTS = {
    "mono": ("Receipt font (default)", None, 0),
    "pacifico": ("Pacifico (bold brush script)", "Pacifico-Regular.ttf", 0),
    "greatvibes": ("Great Vibes (elegant calligraphy)", "GreatVibes-Regular.ttf", 2),
    "cookie": ("Cookie (sweet, soft script)", "Cookie-Regular.ttf", 1),
    "courgette": ("Courgette (friendly script)", "Courgette-Regular.ttf", 0),
    "kalam": ("Kalam (handwritten notes)", "Kalam-Regular.ttf", 1),
    "handlee": ("Handlee (journal handwriting)", "Handlee-Regular.ttf", 1),
    "patrickhand": ("Patrick Hand (marker, casual)", "PatrickHand-Regular.ttf", 1),
}
DEFAULT_TITLE_FONT = "mono"
SCALE = 3


def title_font_path(fid: str) -> str | None:
    """Path of a script font, or None for 'mono', an unknown id or a missing file (the caller then uses the receipt font)."""
    spec = TITLE_FONTS.get(fid)
    if not spec or not spec[1]:
        return None
    for d in FONT_DIRS:
        p = Path(d) / spec[1]
        if p.is_file():
            return str(p)
    return None


def script(text: str, fid: str, max_w: int, size: int, *, invert: bool = False) -> Image.Image | None:
    """1-bit picture of `text` in the script font, at most max_w wide (shrinks to fit). None if the font is unavailable."""
    path = title_font_path(fid)
    text = (text or "").strip()
    if not path or not text:
        return None
    stroke = TITLE_FONTS[fid][2]
    big = max(10, size) * SCALE
    while True:
        font = ImageFont.truetype(path, big)
        l, t, r, b = font.getbbox(text, stroke_width=stroke)
        if (r - l) <= max_w * SCALE or big <= 14 * SCALE:
            break
        big = int(big * 0.92)
    pad = 4 * SCALE
    canvas = Image.new("L", (r - l + 2 * pad, b - t + 2 * pad), 255)
    ImageDraw.Draw(canvas).text((pad - l, pad - t), text, font=font, fill=0, stroke_width=stroke, stroke_fill=0)
    small = canvas.resize((max(1, canvas.width // SCALE), max(1, canvas.height // SCALE)), Image.LANCZOS)
    out = small.point(lambda v: 0 if v < 150 else 255).convert("1")
    if invert:
        out = out.point(lambda v: 255 - v).convert("1")
    return out


# ---------------------------------------------------------------- small shapes
def star(d: ImageDraw.ImageDraw, cx: float, cy: float, r: float, fill=0) -> None:
    """Four-point sparkle."""
    k = r * 0.28
    d.polygon([(cx, cy - r), (cx + k, cy - k), (cx + r, cy), (cx + k, cy + k),
               (cx, cy + r), (cx - k, cy + k), (cx - r, cy), (cx - k, cy - k)], fill=fill)


def heart(d: ImageDraw.ImageDraw, cx: float, cy: float, r: float, fill=0) -> None:
    d.ellipse([cx - r, cy - r * 0.9, cx, cy + r * 0.1], fill=fill)
    d.ellipse([cx, cy - r * 0.9, cx + r, cy + r * 0.1], fill=fill)
    d.polygon([(cx - r * 0.97, cy - r * 0.2), (cx + r * 0.97, cy - r * 0.2), (cx, cy + r * 1.05)], fill=fill)


def sparkle_rule(d: ImageDraw.ImageDraw, w: int, pad: int, y: int, kind: str = "star") -> int:
    """A thin line with a sparkle (or heart) in the middle and dots near it. Returns the height used."""
    cx, h = w / 2, 22
    cy = y + h // 2
    gap = 24
    d.line([(pad, cy), (cx - gap, cy)], fill=0, width=1)
    d.line([(cx + gap, cy), (w - pad, cy)], fill=0, width=1)
    for dx in (-15, 15):
        d.ellipse([cx + dx - 2, cy - 2, cx + dx + 2, cy + 2], fill=0)
    (heart if kind == "heart" else star)(d, cx, cy, 8 if kind == "star" else 7)
    return h


def bunting(d: ImageDraw.ImageDraw, w: int, pad: int, y: int, flag: int = 38) -> int:
    """A string of party flags (solid, outline, dotted) hanging in a curve. Returns the height used."""
    x0, x1 = pad, w - pad
    span = x1 - x0
    sag = 16
    n = max(4, span // flag)
    step = span / n

    def string_y(x: float) -> float:
        u = (x - x0) / span * 2 - 1
        return y + 4 + sag * (1 - u * u)

    prev = (x0, string_y(x0))
    for k in range(1, 41):
        x = x0 + span * k / 40
        d.line([prev, (x, string_y(x))], fill=0, width=2)
        prev = (x, string_y(x))
    for i in range(n):
        xa, xb = x0 + i * step + 3, x0 + (i + 1) * step - 3
        ya, yb = string_y(xa), string_y(xb)
        tip = ((xa + xb) / 2, max(ya, yb) + flag * 1.1)
        tri = [(xa, ya), (xb, yb), tip]
        kind = i % 3
        if kind == 0:
            d.polygon(tri, fill=0)
        elif kind == 1:
            d.polygon(tri, outline=0, width=2)
        else:
            d.polygon(tri, outline=0, width=2)
            for dot in range(1, 4):
                t = dot / 4
                px = xa + (tip[0] - xa) * t * 0.5 + (xb - xa) * (1 - t) * 0.5
                d.ellipse([px - 2, ya + (tip[1] - ya) * t * 0.55 - 2, px + 2, ya + (tip[1] - ya) * t * 0.55 + 2], fill=0)
    return int(sag + flag * 1.1 + 12)


def ribbon(img: Image.Image, d: ImageDraw.ImageDraw, w: int, y: int, text_img: Image.Image | None,
           min_w: int = 260) -> int:
    """A black banner with swallow-tail ends; the (script) title is knocked out of it in white. Returns the height."""
    th = text_img.height if text_img is not None else 30
    tw = text_img.width if text_img is not None else 100
    h = max(54, th + 22)
    bw = min(w - 70, max(min_w, tw + 90))
    x0 = (w - bw) // 2
    d.polygon([(x0 - 26, y + 10), (x0 + 10, y + 10), (x0 + 10, y + h + 10), (x0 - 26, y + h + 10), (x0 - 4, y + h // 2 + 10)],
              outline=0, fill=0)
    d.polygon([(x0 + bw + 26, y + 10), (x0 + bw - 10, y + 10), (x0 + bw - 10, y + h + 10), (x0 + bw + 26, y + h + 10),
               (x0 + bw + 4, y + h // 2 + 10)], outline=0, fill=0)
    d.rectangle([x0, y, x0 + bw, y + h], fill=0)
    d.rectangle([x0 + 6, y + 6, x0 + bw - 6, y + h - 6], outline=1, width=1)
    if text_img is not None:
        inv = text_img.point(lambda v: 255 - v).convert("1")
        img.paste(inv, (x0 + (bw - tw) // 2, y + (h - th) // 2))
    return h + 18


def arch_mask(w: int, h: int) -> Image.Image:
    """Photo window with a round top (an arch), as an 'L' mask."""
    m = Image.new("L", (w * 2, h * 2), 0)
    md = ImageDraw.Draw(m)
    md.rounded_rectangle([0, 0, w * 2 - 1, h * 2 - 1], radius=w - 1, fill=255, corners=(True, True, False, False))
    return m.resize((w, h), Image.LANCZOS).point(lambda v: 255 if v >= 128 else 0)


def arch_outline(d: ImageDraw.ImageDraw, x: int, y: int, w: int, h: int, grow: int, width: int = 2) -> None:
    r = w / 2 + grow
    cx, top = x + w / 2, y - grow
    left, right, bottom = x - grow, x + w - 1 + grow, y + h - 1 + grow
    d.arc([cx - r, top, cx + r, top + 2 * r], 180, 360, fill=0, width=width)
    d.line([(left, top + r), (left, bottom)], fill=0, width=width)
    d.line([(right, top + r), (right, bottom)], fill=0, width=width)
    d.line([(left, bottom), (right, bottom)], fill=0, width=width)


def double_frame(d: ImageDraw.ImageDraw, x: int, y: int, w: int, h: int, radius: int = 0) -> None:
    """A thick line close to the photo and a thin line outside it."""
    if radius:
        d.rounded_rectangle([x - 3, y - 3, x + w + 2, y + h + 2], radius=radius, outline=0, width=3)
        d.rounded_rectangle([x - 10, y - 10, x + w + 9, y + h + 9], radius=radius + 6, outline=0, width=1)
    else:
        d.rectangle([x - 3, y - 3, x + w + 2, y + h + 2], outline=0, width=3)
        d.rectangle([x - 10, y - 10, x + w + 9, y + h + 9], outline=0, width=1)


def tape(img: Image.Image, cx: int, cy: int, angle: float = -8, size: tuple[int, int] = (78, 24)) -> None:
    """A strip of washi tape (diagonal hatching) stuck over the top edge of a card."""
    w, h = size
    t = Image.new("L", (w + 20, h + 20), 255)
    td = ImageDraw.Draw(t)
    td.rectangle([10, 10, 10 + w, 10 + h], fill=255, outline=0, width=1)
    for x in range(-h, w, 8):
        td.line([(10 + x, 10 + h), (10 + x + h, 10)], fill=0, width=1)
    m = Image.new("L", t.size, 0)
    ImageDraw.Draw(m).rectangle([10, 10, 10 + w, 10 + h], fill=255)
    t, m = t.rotate(angle, resample=Image.BICUBIC, expand=True, fillcolor=255), m.rotate(angle, resample=Image.BICUBIC, expand=True)
    img.paste(t.point(lambda v: 0 if v < 140 else 255).convert("1"), (cx - t.width // 2, cy - t.height // 2),
              m.point(lambda v: 255 if v > 100 else 0))


def circle_mask(d: int) -> Image.Image:
    """Round window as an 'L' mask (smooth edge, then hard threshold so no grey fringe prints)."""
    m = Image.new("L", (d * 3, d * 3), 0)
    ImageDraw.Draw(m).ellipse([0, 0, d * 3 - 1, d * 3 - 1], fill=255)
    return m.resize((d, d), Image.LANCZOS).point(lambda v: 255 if v >= 128 else 0)


def dotted_circle(dr: ImageDraw.ImageDraw, x: int, y: int, d: int, grow: int = 6) -> None:
    """A dotted ring around a round picture: the line to cut along."""
    box = [x - grow, y - grow, x + d - 1 + grow, y + d - 1 + grow]
    for a in range(0, 360, 10):
        dr.arc(box, a, a + 5, fill=0, width=2)


def rounded_mask(w: int, h: int, radius: int) -> Image.Image:
    m = Image.new("L", (w * 3, h * 3), 0)
    ImageDraw.Draw(m).rounded_rectangle([0, 0, w * 3 - 1, h * 3 - 1], radius=radius * 3, fill=255)
    return m.resize((w, h), Image.LANCZOS).point(lambda v: 255 if v >= 128 else 0)


def dotted_rrect(dr: ImageDraw.ImageDraw, x: int, y: int, w: int, h: int, radius: int, grow: int = 6,
                 on: int = 9, off: int = 6) -> None:
    """A dashed line around a rounded rectangle (the line to cut along)."""
    import math
    x0, y0, x1, y1 = x - grow, y - grow, x + w - 1 + grow, y + h - 1 + grow
    r = radius + grow
    pts = []
    corners = [(x1 - r, y0 + r, -90), (x1 - r, y1 - r, 0), (x0 + r, y1 - r, 90), (x0 + r, y0 + r, 180)]
    for cx, cy, start in corners:
        for k in range(0, 91, 6):
            a = math.radians(start + k)
            pts.append((cx + r * math.cos(a), cy + r * math.sin(a)))
    pts.append(pts[0])
    run, draw_on = 0.0, True
    for p, q in zip(pts, pts[1:]):
        seg = math.dist(p, q)
        if draw_on:
            dr.line([p, q], fill=0, width=2)
        run += seg
        if run >= (on if draw_on else off):
            run, draw_on = 0.0, not draw_on
