"""Face accessories (hat, curly hair, band-aid, mustache ...): stickers the customer drags onto the photo.

ORIGINAL drawings made in code, like the companions: no real person, no existing character, nothing
downloaded. Each one is cropped tight to its drawing, so its width follows its real shape, and has a
sensible starting height (fraction of the photo height) in DEFAULT_H.
"""
from __future__ import annotations

import math

from PIL import Image, ImageDraw

S = 3                                   # drawn at 3x and shrunk
INK = (20, 16, 10, 255)
LW = 5


def _c(w, h):
    img = Image.new("RGBA", (w * S, h * S), (0, 0, 0, 0))
    return img, ImageDraw.Draw(img)


def _p(pts):
    return [(x * S, y * S) for x, y in pts]


def _poly(d, pts, fill, w=LW):
    d.polygon(_p(pts), fill=fill, outline=INK, width=w * S)
    d.line(_p(list(pts) + [pts[0]]), fill=INK, width=w * S, joint="curve")


def _el(d, box, fill, w=LW):
    d.ellipse([v * S for v in box], fill=fill, outline=INK, width=w * S)


def _rr(d, box, fill, r=14, w=LW):
    d.rounded_rectangle([v * S for v in box], radius=r * S, fill=fill, outline=INK, width=w * S)


def _bez(p0, p1, p2, p3, n=18):
    out = []
    for i in range(n + 1):
        t = i / n
        a, b, c, e = (1 - t) ** 3, 3 * (1 - t) ** 2 * t, 3 * (1 - t) * t * t, t ** 3
        out.append((a * p0[0] + b * p1[0] + c * p2[0] + e * p3[0], a * p0[1] + b * p1[1] + c * p2[1] + e * p3[1]))
    return out


def _crop(img: Image.Image, pad=6) -> Image.Image:
    box = img.getbbox()
    box = (max(0, box[0] - pad * S), max(0, box[1] - pad * S), min(img.width, box[2] + pad * S), min(img.height, box[3] + pad * S))
    out = img.crop(box)
    return out.resize((max(1, out.width // S), max(1, out.height // S)), Image.LANCZOS)


def party_hat():
    img, d = _c(200, 260)
    _poly(d, [(100, 18), (172, 230), (28, 230)], (236, 70, 110, 255))
    for (x, y, r) in ((100, 96, 11), (80, 150, 11), (122, 150, 11), (60, 202, 11), (100, 202, 11), (140, 202, 11)):
        _el(d, (x - r, y - r, x + r, y + r), (255, 214, 64, 255), 3)
    _rr(d, (22, 222, 178, 246), (255, 214, 64, 255), 10)
    _el(d, (80, 2, 120, 38), (90, 200, 240, 255))
    return img


def curly_hair():
    img, d = _c(420, 220)
    cx, cy, rx, ry = 210, 150, 178, 118
    circles = []
    for i in range(15):                                   # an arch of curls over the head
        a = math.radians(188 - i * (196 / 14))
        circles.append((cx + rx * math.cos(a), cy - ry * math.sin(a), 38 + (i % 3) * 3))
    for i in range(10):                                   # a second row of curls inside the arch
        a = math.radians(176 - i * (172 / 9))
        circles.append((cx + (rx - 44) * math.cos(a), cy - (ry - 46) * math.sin(a), 30 + (i % 2) * 4))
    for fillpass in (False, True):                        # outlines first, then fills: one outline round the whole bush
        for x, y, r in circles:
            if fillpass:
                d.ellipse([(x - r) * S, (y - r) * S, (x + r) * S, (y + r) * S], fill=(112, 66, 34, 255))
            else:
                d.ellipse([(x - r - LW) * S, (y - r - LW) * S, (x + r + LW) * S, (y + r + LW) * S], fill=INK)
    for x, y, r in circles[::2]:                          # a curl on each curl
        d.arc([(x - r * .55) * S, (y - r * .55) * S, (x + r * .55) * S, (y + r * .55) * S], 200, 20, fill=(70, 38, 16, 255), width=3 * S)
        d.arc([(x - r * .25) * S, (y - r * .25) * S, (x + r * .25) * S, (y + r * .25) * S], 20, 200, fill=(70, 38, 16, 255), width=3 * S)
    return img


def band_aid():
    img, d = _c(320, 130)
    _rr(d, (12, 28, 308, 102), (238, 190, 140, 255), 36)
    _rr(d, (112, 28, 208, 102), (250, 224, 190, 255), 6)
    for x in (130, 160, 190):
        for y in (46, 64, 82):
            _el(d, (x - 3, y - 3, x + 3, y + 3), (205, 150, 100, 255), 1)
    for x in (48, 74, 246, 272):                          # the small holes of the strip
        _el(d, (x - 3, 59, x + 3, 71), (205, 150, 100, 255), 1)
    return img.rotate(-14, expand=True, resample=Image.BICUBIC)


def mustache():
    img, d = _c(420, 170)
    top = _bez((210, 56), (180, 14), (92, 18), (52, 62)) + _bez((52, 62), (30, 84), (12, 80), (10, 54))
    top += _bez((10, 54), (6, 108), (60, 132), (118, 100)) + _bez((118, 100), (160, 78), (190, 84), (210, 98))
    half = top
    mir = [(420 - x, y) for x, y in reversed(half)]
    _poly(d, half + mir, (60, 36, 20, 255), 6)
    for i in range(4):                                    # hair lines
        y = 56 + i * 9
        d.line(_p([(194, y), (120, y + 6)]), fill=(120, 80, 48, 255), width=2 * S)
        d.line(_p([(226, y), (300, y + 6)]), fill=(120, 80, 48, 255), width=2 * S)
    return img


def sunglasses():
    img, d = _c(420, 150)
    d.line(_p([(14, 48), (60, 56)]), fill=INK, width=8 * S)
    d.line(_p([(406, 48), (360, 56)]), fill=INK, width=8 * S)
    d.arc([180 * S, 40 * S, 240 * S, 84 * S], 200, 340, fill=INK, width=8 * S)
    for x0 in (44, 222):
        _rr(d, (x0, 46, x0 + 154, 128), (28, 28, 34, 255), 34, 6)
        d.line(_p([(x0 + 26, 66), (x0 + 62, 62)]), fill=(255, 255, 255, 235), width=7 * S)
        d.line(_p([(x0 + 26, 84), (x0 + 40, 83)]), fill=(255, 255, 255, 200), width=5 * S)
    return img


def crown():
    img, d = _c(300, 200)
    _poly(d, [(26, 168), (14, 56), (80, 104), (150, 22), (220, 104), (286, 56), (274, 168)], (255, 205, 40, 255))
    _rr(d, (26, 150, 274, 184), (240, 170, 20, 255), 8)
    for x, y, col in ((150, 40, (230, 60, 70, 255)), (30, 68, (60, 160, 235, 255)), (270, 68, (60, 190, 120, 255))):
        _el(d, (x - 13, y - 13, x + 13, y + 13), col, 3)
    for x in (80, 150, 220):
        _el(d, (x - 9, 158, x + 9, 176), (255, 255, 255, 255), 3)
    return img


def clown_nose():
    img, d = _c(120, 120)
    _el(d, (8, 8, 112, 112), (230, 50, 55, 255), 6)
    _el(d, (30, 24, 54, 46), (255, 255, 255, 215), 1)
    return img


def bow_tie():
    img, d = _c(300, 170)
    _poly(d, [(150, 85), (20, 22), (36, 148)], (60, 110, 220, 255))
    _poly(d, [(150, 85), (280, 22), (264, 148)], (60, 110, 220, 255))
    for x, y in ((70, 70), (62, 104), (230, 70), (238, 104)):
        _el(d, (x - 6, y - 6, x + 6, y + 6), (255, 255, 255, 255), 1)
    _rr(d, (122, 54, 178, 118), (40, 80, 190, 255), 14)
    return img


def halo():
    img, d = _c(300, 100)
    d.ellipse([14 * S, 14 * S, 286 * S, 84 * S], outline=INK, width=22 * S)
    d.ellipse([20 * S, 20 * S, 280 * S, 78 * S], outline=(255, 214, 64, 255), width=10 * S)
    return img


BUILTIN = {
    "Party Hat": party_hat, "Curly Hair": curly_hair, "Band-Aid": band_aid, "Mustache": mustache,
    "Sunglasses": sunglasses, "Crown": crown, "Clown Nose": clown_nose, "Bow Tie": bow_tie, "Halo": halo,
}
# starting height as a fraction of the photo height (the customer can pinch to resize)
DEFAULT_H = {"Party Hat": 0.30, "Curly Hair": 0.20, "Band-Aid": 0.10, "Mustache": 0.09, "Sunglasses": 0.11,
             "Crown": 0.15, "Clown Nose": 0.10, "Bow Tie": 0.11, "Halo": 0.09}


def draw(name: str) -> Image.Image:
    return _crop(BUILTIN[name]())
