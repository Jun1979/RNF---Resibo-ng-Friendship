"""Cute event frames laid over each photo of the Event strip (birthday, wedding, debut, Christmas, graduation ...).

A frame is a see-through picture (RGBA) drawn on top of one photo after the customer's zoom, so it always fits the
photo's own shape. Built-in frames are drawn in code at the exact size (no stretching, no picture files, nothing
copied). The owner can add frames of their own: PNG pictures with a see-through middle (admin screen), which are
stretched to each photo.

Ids: "none", "g:<name>" built-in, "o:<name>" the owner's.
"""
from __future__ import annotations

import io
import math
import random
import re
import threading
from collections import OrderedDict
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import decor
import scenery

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 .'!-]{0,23}$")
MAX_OWN = 40
MAX_BYTES = 2_400_000
MAX_TEXT = 32
NONE = ("none", "No frame")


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


def _mat(d, w, h, t, bottom, color, radius=0, top=None) -> tuple:
    """Solid border all round with a see-through window. Returns the window (x0, y0, x1, y1)."""
    top = t if top is None else top
    d.rectangle([0, 0, w, h], fill=color)
    win = (t, top, w - t, h - bottom)
    d.rounded_rectangle(win, radius=radius, fill=(0, 0, 0, 0))
    return win


def _star5(d, cx, cy, r, fill, outline=None, width=1):
    pts = []
    for i in range(10):
        a = -math.pi / 2 + math.pi * i / 5
        rr = r if i % 2 == 0 else r * 0.45
        pts.append((cx + math.cos(a) * rr, cy + math.sin(a) * rr))
    d.polygon(pts, fill=fill, outline=outline, width=width)


def _balloon(d, x, y, r, color, line=(80, 80, 90, 255)):
    d.line([(x, y + r * 1.25)] + [(x + r * 0.18 * math.sin(k), y + r * 1.25 + k * r * 0.25) for k in range(1, 8)],
           fill=line, width=max(1, int(r * 0.06)))
    d.ellipse([x - r, y - r * 1.2, x + r, y + r * 1.2], fill=color, outline=(60, 50, 60, 255), width=max(1, int(r * 0.06)))
    d.polygon([(x, y + r * 1.15), (x - r * .16, y + r * 1.38), (x + r * .16, y + r * 1.38)], fill=color)
    d.ellipse([x - r * .55, y - r * .85, x - r * .2, y - r * .35], fill=(255, 255, 255, 170))


def _rose(d, cx, cy, r, petal, dark, leaf=(70, 140, 80, 255)):
    for a in (0.6, 2.4):
        lx, ly = cx + math.cos(a) * r * 1.1, cy + math.sin(a) * r * 1.1
        d.ellipse([lx - r * .55, ly - r * .3, lx + r * .55, ly + r * .3], fill=leaf)
    d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=petal, outline=dark, width=max(1, int(r * 0.07)))
    for k, f in enumerate((0.72, 0.5, 0.3)):
        ox = r * 0.08 * (1 if k % 2 else -1)
        d.arc([cx - r * f + ox, cy - r * f, cx + r * f + ox, cy + r * f], 200 + k * 40, 520 + k * 40, fill=dark,
              width=max(1, int(r * 0.08)))


def _holly(d, cx, cy, s):
    green, dark = (30, 120, 55, 255), (15, 70, 30, 255)
    for ang in (-0.5, 0.5 + math.pi, 1.6):
        ex, ey = cx + math.cos(ang) * s, cy + math.sin(ang) * s * 0.7
        nx, ny = -(ey - cy) * 0.35, (ex - cx) * 0.35
        pts = []
        for k in range(7):
            t = k / 6
            bx, by = cx + (ex - cx) * t, cy + (ey - cy) * t
            bump = math.sin(math.pi * t) * (1.0 if k % 2 else 0.7)
            pts.append((bx + nx * bump, by + ny * bump))
        for k in range(6, -1, -1):
            t = k / 6
            bx, by = cx + (ex - cx) * t, cy + (ey - cy) * t
            bump = math.sin(math.pi * t) * (1.0 if k % 2 else 0.7)
            pts.append((bx - nx * bump, by - ny * bump))
        d.polygon(pts, fill=green, outline=dark, width=max(1, int(s * 0.04)))
        d.line([(cx, cy), (ex, ey)], fill=dark, width=max(1, int(s * 0.03)))
    r = s * 0.16
    for dx, dy in ((-0.8, 0.2), (0.6, 0.35), (0.0, -0.6)):
        d.ellipse([cx + dx * r - r, cy + dy * r - r, cx + dx * r + r, cy + dy * r + r], fill=(215, 25, 40, 255),
                  outline=(120, 10, 20, 255), width=max(1, int(r * 0.15)))


def _gradcap(d, cx, cy, s, cap=(25, 30, 60, 255), tassel=(240, 190, 60, 255)):
    d.polygon([(cx - s * .45, cy + s * .05), (cx + s * .45, cy + s * .05), (cx + s * .38, cy + s * .42), (cx - s * .38, cy + s * .42)], fill=cap)
    d.polygon([(cx, cy - s * .32), (cx + s * .85, cy), (cx, cy + s * .3), (cx - s * .85, cy)], fill=cap, outline=(255, 255, 255, 255),
              width=max(1, int(s * 0.03)))
    d.line([(cx, cy), (cx + s * .55, cy + s * .12), (cx + s * .58, cy + s * .55)], fill=tassel, width=max(2, int(s * .06)))
    d.ellipse([cx + s * .5, cy + s * .5, cx + s * .66, cy + s * .7], fill=tassel)


def _scroll(d, cx, cy, s):
    paper, ribbon = (250, 244, 225, 255), (200, 40, 50, 255)
    d.rounded_rectangle([cx - s * .7, cy - s * .16, cx + s * .7, cy + s * .16], radius=s * .16, fill=paper, outline=(120, 100, 70, 255),
                        width=max(1, int(s * .03)))
    d.rectangle([cx - s * .08, cy - s * .18, cx + s * .08, cy + s * .18], fill=ribbon)
    d.polygon([(cx - s * .02, cy + s * .1), (cx - s * .2, cy + s * .45), (cx - s * .05, cy + s * .38)], fill=ribbon)
    d.polygon([(cx + s * .02, cy + s * .1), (cx + s * .2, cy + s * .45), (cx + s * .05, cy + s * .38)], fill=ribbon)


def _rings(d, cx, cy, r, color):
    wdt = max(2, int(r * 0.2))
    d.ellipse([cx - r * 1.55, cy - r, cx + r * 0.45, cy + r], outline=color, width=wdt)
    d.ellipse([cx - r * 0.45, cy - r, cx + r * 1.55, cy + r], outline=color, width=wdt)
    scenery.star4(d, cx - r * 0.2, cy - r * 1.25, r * 0.45, (255, 255, 240, 255))


def _burst(d, cx, cy, r, color):
    for k in range(16):
        a = 2 * math.pi * k / 16
        d.line([(cx + math.cos(a) * r * .3, cy + math.sin(a) * r * .3), (cx + math.cos(a) * r, cy + math.sin(a) * r)],
               fill=color, width=max(1, int(r * 0.06)))
        d.ellipse([cx + math.cos(a) * r - r * .06, cy + math.sin(a) * r - r * .06, cx + math.cos(a) * r + r * .06,
                   cy + math.sin(a) * r + r * .06], fill=(255, 255, 240, 255))


def _sprig(d, x, y, s, ang, color):
    ex, ey = x + math.cos(ang) * s, y + math.sin(ang) * s
    d.line([(x, y), (ex, ey)], fill=color, width=max(1, int(s * 0.04)))
    for k in range(1, 6):
        t = k / 6
        bx, by = x + (ex - x) * t, y + (ey - y) * t
        for side in (-1, 1):
            a = ang + side * 0.8
            L = s * 0.2 * (1 - t * 0.4)
            tipx, tipy = bx + math.cos(a) * L, by + math.sin(a) * L
            nx, ny = -math.sin(a) * L * 0.28, math.cos(a) * L * 0.28
            midx, midy = (bx + tipx) / 2, (by + tipy) / 2
            d.polygon([(bx, by), (midx + nx, midy + ny), (tipx, tipy), (midx - nx, midy - ny)], fill=color)


def _flags(d, w, y, size, colors, n=None):
    n = n or max(6, int(w / (size * 1.25)))
    pts = [(w * i / n, y + size * 0.35 * math.sin(math.pi * i / n)) for i in range(n + 1)]
    d.line(pts, fill=(90, 70, 60, 255), width=max(1, int(size * 0.06)))
    for i in range(n):
        (xa, ya), (xb, yb) = pts[i], pts[i + 1]
        d.polygon([(xa + (xb - xa) * .08, ya), (xb - (xb - xa) * .08, yb), ((xa + xb) / 2, (ya + yb) / 2 + size)],
                  fill=colors[i % len(colors)], outline=(60, 50, 50, 255), width=max(1, int(size * 0.04)))


def _dots(d, w, h, win, rng, colors, n, r):
    """Confetti on the border only (never over the photo)."""
    x0, y0, x1, y1 = win
    k = 0
    while k < n:
        x, y = rng.uniform(0, w), rng.uniform(0, h)
        if x0 - r < x < x1 + r and y0 - r < y < y1 + r:
            continue
        rr = r * rng.uniform(0.6, 1.1)
        d.ellipse([x - rr, y - rr, x + rr, y + rr], fill=rng.choice(colors))
        k += 1


# ---------------------------------------------------------------- the frames
# each returns nothing; it draws on img (RGBA, transparent) of size w x h. `cap` is the caption (may be "").
def _clean_white(img, d, w, h, m, cap):
    t = m * 0.045
    bottom = m * 0.13 if cap else t
    win = _mat(d, w, h, t, bottom, (255, 255, 255, 255), m * 0.02)
    d.rounded_rectangle(win, radius=m * 0.02, outline=(200, 205, 215, 255), width=max(1, int(m * 0.004)))
    if cap:
        _text(img, cap, "courgette", (t, h - bottom, w - t, h - t * 0.4), (60, 70, 90, 255))


def _polaroid(img, d, w, h, m, cap):
    t = m * 0.05
    bottom = m * 0.2
    _mat(d, w, h, t, bottom, (253, 252, 248, 255))
    d.rectangle([0, 0, w - 1, h - 1], outline=(215, 212, 205, 255), width=max(1, int(m * 0.004)))
    if cap:
        _text(img, cap, "kalam", (t, h - bottom + m * 0.02, w - t, h - m * 0.03), (40, 45, 60, 255))


def _birthday(img, d, w, h, m, cap):
    rng = random.Random(1)
    t = m * 0.05
    bottom = m * 0.15
    win = _mat(d, w, h, t, bottom, (255, 255, 255, 255), m * 0.03)
    cols = [(255, 90, 130, 255), (255, 200, 50, 255), (70, 170, 250, 255), (120, 210, 120, 255), (180, 120, 240, 255)]
    _dots(d, w, h, win, rng, cols, int((w + h) / m * 18), m * 0.009)
    d.rounded_rectangle(win, radius=m * 0.03, outline=(255, 90, 130, 255), width=max(2, int(m * 0.008)))
    r = m * 0.05
    for (x, y, c) in ((t + r * 1.2, t + r * 1.6, 0), (t + r * 2.6, t + r * 1.1, 1), (t + r * 3.6, t + r * 2.1, 2)):
        _balloon(d, x, y, r, cols[c])
    for (x, y, c) in ((w - t - r * 1.2, t + r * 1.6, 3), (w - t - r * 2.6, t + r * 1.1, 4), (w - t - r * 3.6, t + r * 2.1, 0)):
        _balloon(d, x, y, r, cols[c])
    _text(img, cap, "pacifico", (t, h - bottom, w - t, h - t * 0.2), (230, 50, 110, 255), (255, 255, 255, 255))


def _kiddie(img, d, w, h, m, cap):
    t = m * 0.06
    bottom = m * 0.15
    win = _mat(d, w, h, t, bottom, (255, 212, 60, 255), m * 0.04)
    d.rounded_rectangle(win, radius=m * 0.04, outline=(60, 50, 40, 255), width=max(2, int(m * 0.01)))
    cols = [(255, 90, 90, 255), (70, 160, 250, 255), (90, 200, 110, 255), (255, 255, 255, 255)]
    k = 0
    for x in np.linspace(t * 0.5, w - t * 0.5, max(4, int(w / (m * 0.11)))):
        _star5(d, x, t * 0.5, t * 0.36, cols[k % 4], (60, 50, 40, 255), max(1, int(m * 0.003)))
        k += 1
    _star5(d, t + m * 0.06, t + m * 0.06, m * 0.06, (255, 255, 255, 255), (60, 50, 40, 255), max(1, int(m * 0.006)))
    _star5(d, w - t - m * 0.06, t + m * 0.06, m * 0.06, (255, 90, 90, 255), (60, 50, 40, 255), max(1, int(m * 0.006)))
    _text(img, cap, "pacifico", (t, h - bottom, w - t, h - t * 0.1), (40, 60, 150, 255), (255, 255, 255, 255))


def _wedding(img, d, w, h, m, cap):
    t = m * 0.055
    bottom = m * 0.17
    gold = (190, 150, 70, 255)
    win = _mat(d, w, h, t, bottom, (252, 248, 240, 255), m * 0.01)
    lw = max(1, int(m * 0.005))
    d.rectangle([t * 0.35, t * 0.35, w - t * 0.35, h - t * 0.35], outline=gold, width=lw)
    d.rectangle([win[0] - lw * 2, win[1] - lw * 2, win[2] + lw * 2, win[3] + lw * 2], outline=gold, width=lw)
    for x, ang in ((t * 0.6, 0.55), (w - t * 0.6, math.pi - 0.55)):
        _sprig(d, x, t * 0.6, m * 0.2, ang, (170, 140, 80, 235))
    _rings(d, t + m * 0.07, h - bottom * 0.5, m * 0.028, gold)
    scenery.heart(d, w - t - m * 0.06, h - bottom * 0.5, m * 0.03, (215, 150, 160, 255))
    _text(img, cap, "greatvibes", (t + m * 0.13, h - bottom + m * 0.01, w - t - m * 0.13, h - t * 0.3), (140, 100, 40, 255))


def _debut(img, d, w, h, m, cap):
    rng = random.Random(4)
    t = m * 0.055
    bottom = m * 0.16
    win = _mat(d, w, h, t, bottom, (250, 218, 228, 255), m * 0.03)
    d.rounded_rectangle(win, radius=m * 0.03, outline=(215, 170, 90, 255), width=max(2, int(m * 0.007)))
    r = m * 0.05
    for cx, cy, s in ((t + r * 0.6, t + r * 0.6, 1.0), (t + r * 2.1, t + r * 0.3, 0.7), (t + r * 0.3, t + r * 2.0, 0.65)):
        _rose(d, cx, cy, r * s, (240, 120, 160, 255), (170, 50, 90, 255))
    for cx, cy, s in ((w - t - r * 0.6, h - bottom - r * 0.2, 1.0), (w - t - r * 2.1, h - bottom + r * 0.2, 0.7)):
        _rose(d, cx, cy, r * s, (250, 160, 190, 255), (170, 50, 90, 255))
    for _ in range(10):
        x, y = rng.uniform(w * .3, w * .95), rng.uniform(0, t)
        scenery.star4(d, x, y, t * 0.35, (255, 255, 255, 255))
    _text(img, cap, "greatvibes", (t * 2.5, h - bottom, w - t * 4, h - t * 0.2), (180, 50, 100, 255), (255, 255, 255, 255), 0.04)


def _christmas(img, d, w, h, m, cap):
    rng = random.Random(7)
    t = m * 0.055
    bottom = m * 0.15
    win = _mat(d, w, h, t, bottom, (185, 25, 40, 255), m * 0.02)
    d.rectangle([0, h - bottom, w, h], fill=(25, 105, 60, 255))
    stripe = max(2, int(m * 0.012))
    d.rounded_rectangle(win, radius=m * 0.02, outline=(255, 255, 255, 255), width=stripe)
    _dots(d, w, h, win, rng, [(255, 255, 255, 230)], int((w + h) / m * 22), m * 0.006)
    _holly(d, t * 1.2, t * 1.2, m * 0.09)
    _holly(d, w - t * 1.2, t * 1.2, m * 0.09)
    _text(img, cap, "pacifico", (t, h - bottom, w - t, h - t * 0.15), (255, 255, 255, 255), (20, 70, 40, 255), 0.05)


def _graduation(img, d, w, h, m, cap):
    t = m * 0.055
    bottom = m * 0.16
    navy, gold = (22, 38, 88, 255), (235, 185, 60, 255)
    win = _mat(d, w, h, t, bottom, navy, m * 0.01)
    lw = max(2, int(m * 0.007))
    d.rectangle([win[0] - lw * 2, win[1] - lw * 2, win[2] + lw * 2, win[3] + lw * 2], outline=gold, width=lw)
    _gradcap(d, t + m * 0.08, t + m * 0.03, m * 0.11, (15, 20, 45, 255), gold)
    _scroll(d, w - t - m * 0.08, t + m * 0.04, m * 0.11)
    for x in np.linspace(w * 0.3, w * 0.7, 5):
        _star5(d, x, t * 0.5, t * 0.3, gold)
    _text(img, cap, "courgette", (t, h - bottom, w - t, h - t * 0.2), (255, 255, 255, 255), (10, 20, 50, 255), 0.04)


def _fiesta(img, d, w, h, m, cap):
    t = m * 0.05
    bottom = m * 0.15
    win = _mat(d, w, h, t, bottom, (255, 255, 255, 255), m * 0.02)
    cols = [(240, 60, 60, 255), (255, 200, 40, 255), (40, 150, 240, 255), (60, 190, 90, 255), (250, 120, 200, 255)]
    zig = max(2, int(m * 0.012))
    x0, y0, x1, y1 = win
    for k, (a, b) in enumerate((((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0)))):
        d.line([a, b], fill=cols[k], width=zig)
    _flags(d, w, t * 0.15, m * 0.08, cols)
    d.rectangle([0, h - bottom, w, h], fill=(255, 205, 50, 255))
    for i, x in enumerate(np.arange(0, w, m * 0.05)):
        d.polygon([(x, h - bottom), (x + m * 0.025, h - bottom + m * 0.03), (x + m * 0.05, h - bottom)], fill=cols[i % 5])
    _text(img, cap, "pacifico", (t, h - bottom + m * 0.025, w - t, h - t * 0.1), (200, 30, 50, 255), (255, 255, 255, 255))


def _christening(img, d, w, h, m, cap):
    t = m * 0.055
    bottom = m * 0.15
    win = _mat(d, w, h, t, bottom, (220, 235, 252, 255), m * 0.04)
    d.rounded_rectangle(win, radius=m * 0.04, outline=(255, 255, 255, 255), width=max(2, int(m * 0.01)))
    for cx, cy, s in ((t * 1.5, t * 1.2, m * 0.05), (w - t * 1.6, t * 1.1, m * 0.045), (w - t * 3.2, t * 0.6, m * 0.03)):
        scenery.cloud(d, cx, cy, s, (255, 255, 255, 255))
    for x in np.linspace(w * 0.25, w * 0.75, 4):
        _star5(d, x, t * 0.5, t * 0.3, (255, 220, 120, 255))
    _text(img, cap, "courgette", (t, h - bottom, w - t, h - t * 0.2), (60, 100, 170, 255), (255, 255, 255, 255), 0.04)


def _anniversary(img, d, w, h, m, cap):
    rng = random.Random(9)
    t = m * 0.055
    bottom = m * 0.15
    win = _mat(d, w, h, t, bottom, (150, 20, 45, 255), m * 0.02)
    d.rounded_rectangle(win, radius=m * 0.02, outline=(240, 200, 120, 255), width=max(2, int(m * 0.006)))
    x0, y0, x1, y1 = win
    for _ in range(int((w + h) / m * 9)):
        x, y = rng.uniform(0, w), rng.uniform(0, h - bottom)
        if x0 - t < x < x1 + t * 0.2 and y0 - t * 0.2 < y < y1:
            continue
        scenery.heart(d, x, y, t * 0.32, rng.choice([(255, 120, 150, 255), (255, 200, 210, 255)]))
    _text(img, cap, "greatvibes", (t, h - bottom, w - t, h - t * 0.2), (255, 230, 170, 255))


def _new_year(img, d, w, h, m, cap):
    t = m * 0.055
    bottom = m * 0.15
    win = _mat(d, w, h, t, bottom, (18, 18, 28, 255), m * 0.01)
    d.rectangle(win, outline=(225, 180, 80, 255), width=max(2, int(m * 0.007)))
    _burst(d, t + m * 0.05, t + m * 0.05, m * 0.07, (255, 200, 80, 255))
    _burst(d, w - t - m * 0.05, t + m * 0.05, m * 0.07, (120, 200, 255, 255))
    _burst(d, w - t - m * 0.13, t + m * 0.01, m * 0.04, (255, 120, 170, 255))
    _text(img, cap, "pacifico", (t, h - bottom, w - t, h - t * 0.2), (240, 200, 100, 255))


def _valentine(img, d, w, h, m, cap):
    rng = random.Random(2)
    t = m * 0.055
    bottom = m * 0.15
    win = _mat(d, w, h, t, bottom, (255, 190, 210, 255), m * 0.05)
    d.rounded_rectangle(win, radius=m * 0.05, outline=(230, 60, 100, 255), width=max(2, int(m * 0.008)))
    for x, y, r in ((t * 1.6, t * 1.4, m * 0.05), (t * 3.2, t * 0.8, m * 0.03), (w - t * 1.6, h - bottom - t * 0.2, m * 0.045)):
        scenery.heart(d, x, y, r, (230, 50, 90, 255))
    for _ in range(int((w + h) / m * 6)):
        x, y = rng.uniform(0, w), rng.uniform(0, t * 0.8)
        scenery.heart(d, x, y, t * 0.25, (255, 255, 255, 220))
    _text(img, cap, "pacifico", (t, h - bottom, w - t, h - t * 0.1), (210, 30, 80, 255), (255, 255, 255, 255))


def _baby_shower(img, d, w, h, m, cap):
    rng = random.Random(6)
    t = m * 0.055
    bottom = m * 0.15
    win = _mat(d, w, h, t, bottom, (205, 238, 225, 255), m * 0.04)
    d.rounded_rectangle(win, radius=m * 0.04, outline=(255, 255, 255, 255), width=max(2, int(m * 0.009)))
    _dots(d, w, h, win, rng, [(255, 230, 120, 255), (255, 190, 210, 255), (170, 210, 255, 255)], int((w + h) / m * 16), m * 0.008)
    _star5(d, t * 1.3, t * 1.3, m * 0.05, (255, 230, 120, 255), (120, 140, 130, 255), max(1, int(m * 0.004)))
    _star5(d, w - t * 1.3, t * 1.3, m * 0.05, (255, 190, 210, 255), (120, 140, 130, 255), max(1, int(m * 0.004)))
    _text(img, cap, "pacifico", (t, h - bottom, w - t, h - t * 0.1), (70, 130, 120, 255), (255, 255, 255, 255))


def _gold_elegant(img, d, w, h, m, cap):
    t = m * 0.035
    bottom = m * 0.13 if cap else t
    gold = (200, 160, 80, 255)
    win = _mat(d, w, h, t, bottom, (255, 255, 255, 0))
    lw = max(1, int(m * 0.006))
    d.rectangle([t * 0.4, t * 0.4, w - t * 0.4, h - t * 0.4], outline=gold, width=lw * 2)
    d.rectangle([t, t, w - t, h - t], outline=gold, width=lw)
    for cx, cy in ((t, t), (w - t, t), (t, h - t), (w - t, h - t)):
        scenery.star4(d, cx, cy, m * 0.03, (230, 195, 110, 255))
    if cap:
        d.rectangle([t, h - bottom, w - t, h - t], fill=(255, 255, 255, 215))
        _text(img, cap, "greatvibes", (t, h - bottom, w - t, h - t), (150, 110, 40, 255))


def _film(img, d, w, h, m, cap):
    t = m * 0.09
    bottom = m * 0.13 if cap else t
    _mat(d, w, h, t * 0.35, bottom, (20, 20, 22, 255), 0, top=t)
    hole_w, hole_h = m * 0.035, t * 0.42
    x = m * 0.02
    while x < w - hole_w:
        d.rounded_rectangle([x, t * 0.28, x + hole_w, t * 0.28 + hole_h], radius=hole_w * 0.2, fill=(255, 255, 255, 0))
        if not cap:
            d.rounded_rectangle([x, h - t * 0.28 - hole_h, x + hole_w, h - t * 0.28], radius=hole_w * 0.2, fill=(255, 255, 255, 0))
        x += hole_w * 2.1
    if cap:
        _text(img, cap, "kalam", (t, h - bottom, w - t, h - m * 0.01), (245, 245, 235, 255))


# name -> (drawing, default caption, group). Captions are ordinary event words only.
BUILTIN = {
    "Clean White": (_clean_white, "", "Simple"),
    "Polaroid": (_polaroid, "", "Simple"),
    "Gold Elegant": (_gold_elegant, "", "Simple"),
    "Film Roll": (_film, "", "Simple"),
    "Birthday": (_birthday, "Happy Birthday!", "Events"),
    "Kiddie Party": (_kiddie, "Let's Party!", "Events"),
    "Wedding": (_wedding, "Just Married", "Events"),
    "Debut": (_debut, "Happy 18th!", "Events"),
    "Christmas": (_christmas, "Merry Christmas", "Events"),
    "Graduation": (_graduation, "Congrats, Grad!", "Events"),
    "Fiesta": (_fiesta, "Mabuhay!", "Events"),
    "Christening": (_christening, "God Bless!", "Events"),
    "Anniversary": (_anniversary, "Happy Anniversary", "Events"),
    "New Year": (_new_year, "Happy New Year!", "Events"),
    "Valentine": (_valentine, "Be Mine", "Events"),
    "Baby Shower": (_baby_shower, "Oh Baby!", "Events"),
}
OWN_GROUP = "Yours"


def caption_for(name: str, text: str = "") -> str:
    """The words on a built-in frame: the owner's text if set, else the frame's own words."""
    text = " ".join(str(text or "").split())[:MAX_TEXT]
    spec = BUILTIN.get(name)
    if spec is None:
        return ""
    return text or spec[1]


def draw_builtin(name: str, size: tuple[int, int], text: str = "") -> Image.Image:
    fn = BUILTIN[name][0]
    w, h = int(size[0]), int(size[1])
    k = 2 if max(w, h) <= 900 else 1                 # draw small sizes at 2x and shrink: smooth curves and text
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


def items(store: Store | None, off=()) -> list[tuple[str, str]]:
    off = set(off)
    out = [NONE]
    out += [("g:" + n, n) for n in BUILTIN if n not in off]
    if store is not None:
        out += [("o:" + n, n) for n in store.names() if n not in off]
    return out


def group_of(fid: str) -> str:
    kind, _, name = fid.partition(":")
    if kind == "o":
        return OWN_GROUP
    return BUILTIN[name][2] if name in BUILTIN else "Simple"


def render(fid: str, size: tuple[int, int], store: Store | None = None, text: str = "") -> Image.Image | None:
    """The frame as an RGBA picture of `size`, or None for "none"."""
    if fid == "none":
        return None
    kind, _, name = fid.partition(":")
    size = (max(8, int(size[0])), max(8, int(size[1])))
    if kind == "g" and name in BUILTIN:
        key = ("g", name, size, caption_for(name, text))
        make = lambda: draw_builtin(name, size, text)          # noqa: E731
    elif kind == "o" and store is not None and name in store.names():
        try:
            stamp = (store.dir / (name + ".png")).stat().st_mtime_ns
        except OSError:
            stamp = 0
        key = ("o", str(store.dir), name, stamp, size)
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


def thumb(fid: str, store: Store | None = None, size=(240, 180), text: str = "") -> Image.Image:
    """A sample photo (soft grey person on a light wall) inside the frame, for the pickers."""
    w, h = size
    img = scenery.radial(w, h, 0.5, 0.4, (236, 240, 246), (190, 198, 212), 0.9, 0.95, 1.6)
    d = ImageDraw.Draw(img)
    d.ellipse([w * .4, h * .24, w * .6, h * .56], fill=(150, 160, 180))
    d.rounded_rectangle([w * .26, h * .58, w * .74, h * 1.15], radius=int(w * .1), fill=(150, 160, 180))
    if fid == "none":
        return img
    return apply(img, fid, store, text)
