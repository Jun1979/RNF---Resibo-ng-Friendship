"""Clean studio backdrops and scenery backgrounds for the Event photo strip, all drawn in code.

Nothing here is a copied picture: every scene is built from gradients, shapes and blur with a fixed random seed, so
it looks the same every time, needs no file, and carries no copyright. Each function takes (width, height) and
returns an RGB picture of exactly that size. Small sizes are drawn at 2x and shrunk, so edges stay smooth.
"""
from __future__ import annotations

import math
import random

import numpy as np
from PIL import Image, ImageDraw, ImageFilter


# ---------------------------------------------------------------- helpers
def vgrad(w: int, h: int, stops) -> Image.Image:
    """Vertical gradient. stops = [(0.0, rgb), (0.6, rgb), (1.0, rgb)]."""
    ys = np.linspace(0.0, 1.0, h, dtype=np.float32)
    pos = np.array([s[0] for s in stops], np.float32)
    cols = np.array([s[1] for s in stops], np.float32)
    rows = np.stack([np.interp(ys, pos, cols[:, c]) for c in range(3)], axis=1)
    return Image.fromarray(np.repeat(rows[:, None, :], w, axis=1).astype(np.uint8), "RGB")


def radial(w: int, h: int, cx: float, cy: float, inner, outer, rx: float = 0.75, ry: float = 0.75, power: float = 1.6) -> Image.Image:
    """Elliptical radial gradient (a studio light). cx, cy, rx, ry are fractions of the size."""
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    d = np.sqrt(((x / w - cx) / rx) ** 2 + ((y / h - cy) / ry) ** 2)
    t = np.clip(d, 0, 1) ** power
    a = np.array(inner, np.float32)[None, None, :] * (1 - t[..., None]) + np.array(outer, np.float32)[None, None, :] * t[..., None]
    return Image.fromarray(a.astype(np.uint8), "RGB")


def layer(w: int, h: int) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    lay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    return lay, ImageDraw.Draw(lay)


def put(base: Image.Image, lay: Image.Image, blur: float = 0.0) -> Image.Image:
    if blur > 0:
        lay = lay.filter(ImageFilter.GaussianBlur(blur))
    return Image.alpha_composite(base.convert("RGBA"), lay).convert("RGB")


def mix(a, b, t: float) -> tuple:
    return tuple(int(round(a[i] * (1 - t) + b[i] * t)) for i in range(3))


def ridge(rng: random.Random, w: int, h: int, base: float, amp: float, rough: float = 0.55, n: int = 7) -> list:
    """A mountain / hill outline (midpoint displacement), as polygon points closed at the bottom."""
    pts = [0.0, 0.0]
    for _ in range(n):
        new = []
        for i in range(len(pts) - 1):
            new += [pts[i], (pts[i] + pts[i + 1]) / 2 + rng.uniform(-amp, amp)]
        new.append(pts[-1])
        pts = new
        amp *= rough
    k = len(pts) - 1
    return [(w * i / k, h * base + pts[i] * h) for i in range(k + 1)] + [(w, h), (0, h)]


def star4(d: ImageDraw.ImageDraw, cx: float, cy: float, r: float, fill) -> None:
    """A twinkle (4-point sparkle)."""
    t = r * 0.22
    d.polygon([(cx, cy - r), (cx + t, cy - t), (cx + r, cy), (cx + t, cy + t), (cx, cy + r), (cx - t, cy + t),
               (cx - r, cy), (cx - t, cy - t)], fill=fill)


def heart(d: ImageDraw.ImageDraw, cx: float, cy: float, r: float, fill) -> None:
    pts = []
    for i in range(40):
        a = 2 * math.pi * i / 40
        x = 16 * math.sin(a) ** 3
        y = 13 * math.cos(a) - 5 * math.cos(2 * a) - 2 * math.cos(3 * a) - math.cos(4 * a)
        pts.append((cx + x * r / 16, cy - y * r / 16))
    d.polygon(pts, fill=fill)


def cloud(d: ImageDraw.ImageDraw, cx: float, cy: float, s: float, fill) -> None:
    for dx, dy, r in ((-1.0, 0.15, 0.55), (-0.45, -0.2, 0.7), (0.2, -0.3, 0.8), (0.85, 0.05, 0.6), (0.0, 0.25, 0.65)):
        d.ellipse([cx + (dx - r) * s, cy + (dy - r * 0.8) * s, cx + (dx + r) * s, cy + (dy + r * 0.8) * s], fill=fill)


def palm(d: ImageDraw.ImageDraw, x0: float, y0: float, hgt: float, lean: float, trunk, leaf) -> None:
    """A palm tree from its foot (x0, y0): curved trunk, fan of fronds."""
    seg = 18
    pts = []
    for i in range(seg + 1):
        t = i / seg
        pts.append((x0 + lean * hgt * t * t, y0 - hgt * t))
    for i in range(seg):
        wdt = hgt * (0.05 - 0.025 * i / seg)
        (xa, ya), (xb, yb) = pts[i], pts[i + 1]
        d.polygon([(xa - wdt, ya), (xa + wdt, ya), (xb + wdt * 0.9, yb), (xb - wdt * 0.9, yb)], fill=trunk)
    tx, ty = pts[-1]
    for k in range(9):
        a = math.radians(-180 + k * 22.5 + (8 if k % 2 else -4))
        L = hgt * (0.42 if k in (0, 8) else 0.5)
        ex, ey = tx + math.cos(a) * L, ty + math.sin(a) * L * 0.55 + L * 0.35
        mx, my = tx + math.cos(a) * L * 0.5, ty + math.sin(a) * L * 0.5 - L * 0.08
        nx, ny = -(ey - ty), (ex - tx)
        n = math.hypot(nx, ny) or 1
        nx, ny = nx / n * hgt * 0.06, ny / n * hgt * 0.06
        d.polygon([(tx, ty), (mx + nx, my + ny), (ex, ey), (mx - nx, my - ny)], fill=leaf)


def pine(d: ImageDraw.ImageDraw, cx: float, base: float, hgt: float, fill, snow=None) -> None:
    for k in range(4):
        top = base - hgt * (1 - k * 0.2)
        wid = hgt * (0.18 + k * 0.07)
        bot = base - hgt * (0.45 - k * 0.15)
        d.polygon([(cx, top), (cx + wid, bot), (cx - wid, bot)], fill=fill)
        if snow:
            d.polygon([(cx, top), (cx + wid * 0.35, top + (bot - top) * 0.35), (cx - wid * 0.35, top + (bot - top) * 0.35)], fill=snow)
    d.rectangle([cx - hgt * 0.03, base - hgt * 0.1, cx + hgt * 0.03, base], fill=(70, 45, 30))


def hq(fn):
    """Draw small pictures at 2x and shrink them: smooth edges without anti-aliasing in PIL's polygon drawing."""
    def wrapper(size):
        w, h = int(size[0]), int(size[1])
        k = 2 if max(w, h) <= 800 else 1
        img = fn(w * k, h * k)
        return img.resize((w, h), Image.LANCZOS) if k != 1 else img
    wrapper.__name__ = fn.__name__
    return wrapper


# ---------------------------------------------------------------- clean studio backdrops
def studio(inner, outer):
    return hq(lambda w, h: radial(w, h, 0.5, 0.38, inner, outer, 0.9, 0.95, 1.8))


# ---------------------------------------------------------------- scenery
@hq
def beach(w, h):
    img = vgrad(w, h, [(0, (70, 155, 230)), (0.55, (185, 225, 250)), (0.551, (40, 135, 200)), (0.7, (80, 190, 210)),
                       (0.701, (245, 228, 185)), (1.0, (228, 198, 145))])
    rng = random.Random(11)
    lay, d = layer(w, h)
    d.ellipse([w * .74, h * .08, w * .88, h * .08 + w * .14], fill=(255, 250, 220, 255))
    lay = lay.filter(ImageFilter.GaussianBlur(w * 0.01))
    img = put(img, lay)
    glow = radial(w, h, 0.81, 0.17, (255, 255, 235), (0, 0, 0), 0.25, 0.3, 1.0)
    img = Image.fromarray(np.clip(np.asarray(img, np.int16) + np.asarray(glow, np.int16) // 4, 0, 255).astype(np.uint8))
    lay, d = layer(w, h)
    for cx, cy, s in ((.2, .14, .07), (.52, .22, .05), (.36, .08, .04)):
        cloud(d, w * cx, h * cy, w * s, (255, 255, 255, 235))
    img = put(img, lay, w * 0.004)
    lay, d = layer(w, h)
    for i in range(26):                                         # sparkles and wave lines on the sea
        y = h * rng.uniform(0.57, 0.69)
        x = w * rng.uniform(0, 1)
        d.line([(x, y), (x + w * rng.uniform(.02, .07), y)], fill=(235, 250, 255, 150), width=max(1, h // 260))
    pts = [(0, h * .705)] + [(w * i / 40, h * (0.705 + 0.012 * math.sin(i * 0.9))) for i in range(41)] + [(w, h * .74), (0, h * .74)]
    d.polygon(pts, fill=(255, 255, 255, 170))                   # foam on the shore
    img = put(img, lay, w * 0.002)
    lay, d = layer(w, h)
    palm(d, w * 0.08, h * 1.02, h * 0.78, 0.35, (110, 75, 45, 255), (40, 130, 60, 255))
    palm(d, w * 0.93, h * 1.02, h * 0.62, -0.3, (120, 82, 50, 255), (50, 145, 70, 255))
    return put(img, lay)


@hq
def tropical_sunset(w, h):
    img = vgrad(w, h, [(0, (55, 35, 105)), (0.32, (180, 75, 120)), (0.58, (255, 165, 100)), (0.6, (255, 205, 130)),
                       (0.601, (85, 55, 105)), (1.0, (25, 20, 55))])
    lay, d = layer(w, h)
    r = w * 0.11
    d.ellipse([w * .5 - r, h * .6 - r, w * .5 + r, h * .6 + r], fill=(255, 225, 150, 255))
    d.rectangle([0, h * .6, w, h], fill=(0, 0, 0, 0))
    lay2, d2 = layer(w, h)
    d2.ellipse([w * .5 - r * 2.4, h * .6 - r * 2.0, w * .5 + r * 2.4, h * .6 + r * 1.2], fill=(255, 190, 120, 110))
    img = put(img, lay2, w * 0.05)
    img = put(img, lay, w * 0.002)
    lay, d = layer(w, h)
    for i in range(14):                                         # the sun's reflection on the water
        y = h * (0.615 + i * 0.022)
        half = r * (1.1 - i * 0.05) * (1 + 0.3 * math.sin(i * 1.7))
        d.rounded_rectangle([w * .5 - half, y, w * .5 + half, y + h * 0.008], radius=h * 0.004, fill=(255, 200, 130, 200 - i * 12))
    img = put(img, lay, w * 0.002)
    lay, d = layer(w, h)
    palm(d, w * 0.1, h * 1.02, h * 0.82, 0.28, (25, 18, 35, 255), (25, 18, 35, 255))
    palm(d, w * 0.2, h * 1.02, h * 0.55, 0.45, (25, 18, 35, 255), (25, 18, 35, 255))
    palm(d, w * 0.9, h * 1.02, h * 0.7, -0.35, (25, 18, 35, 255), (25, 18, 35, 255))
    return put(img, lay)


@hq
def mountains(w, h):
    sky = (205, 230, 248)
    img = vgrad(w, h, [(0, (110, 170, 230)), (0.6, sky), (1.0, sky)])
    rng = random.Random(5)
    lay, d = layer(w, h)
    for cx, cy, s in ((.25, .12, .06), (.7, .18, .05)):
        cloud(d, w * cx, h * cy, w * s, (255, 255, 255, 220))
    img = put(img, lay, w * 0.004)
    cols = [(150, 175, 210), (110, 145, 170), (75, 120, 115), (45, 95, 70)]
    for k, (base, amp) in enumerate(((0.38, 0.22), (0.5, 0.16), (0.63, 0.12), (0.76, 0.08))):
        lay, d = layer(w, h)
        pts = ridge(rng, w, h, base, amp)
        d.polygon(pts, fill=cols[k] + (255,))
        if k == 0:                                              # snow on the far peaks
            for (x, y) in pts[:-2]:
                if y < h * (base - 0.08):
                    d.ellipse([x - w * .012, y - 1, x + w * .012, y + h * .03], fill=(245, 248, 255, 255))
        img = put(img, lay)
        mist = vgrad(w, h, [(0, sky), (1, sky)])
        m = vgrad(w, h, [(0, (0, 0, 0)), (base + 0.05, (0, 0, 0)), (min(1, base + 0.25), (70, 70, 70)), (1, (70, 70, 70))]).convert("L")
        if k < 3:
            img = Image.composite(mist, img, m)
    return img


@hq
def rice_terraces(w, h):
    img = vgrad(w, h, [(0, (125, 185, 235)), (0.3, (215, 235, 245)), (1.0, (215, 235, 245))])
    rng = random.Random(8)
    lay, d = layer(w, h)
    d.polygon(ridge(rng, w, h, 0.26, 0.1), fill=(120, 160, 150, 255))
    d.polygon(ridge(rng, w, h, 0.32, 0.08), fill=(85, 135, 105, 255))
    img = put(img, lay)
    lay, d = layer(w, h)
    y = h * 0.36
    band = h * 0.03
    k = 0
    while y < h * 1.05:
        top = [(w * i / 60, y + h * (0.03 * math.sin(i / 60 * 5 + k * 0.6) + 0.015 * math.sin(i / 60 * 13 + k))) for i in range(61)]
        bot = [(x, yy + band) for x, yy in reversed(top)]
        green = (95 + (k % 2) * 30, 165 + (k % 3) * 12, 65 + (k % 2) * 15, 255)
        d.polygon(top + bot, fill=green)
        d.line(top, fill=(60, 110, 45, 255), width=max(1, int(band * 0.12)))
        d.line([(x, yy + band * 0.18) for x, yy in top], fill=(170, 215, 120, 200), width=max(1, int(band * 0.08)))
        y += band * 0.82
        band *= 1.16
        k += 1
    return put(img, lay)


@hq
def city_night(w, h):
    img = vgrad(w, h, [(0, (8, 12, 38)), (0.65, (45, 35, 90)), (1.0, (80, 50, 110))])
    rng = random.Random(3)
    lay, d = layer(w, h)
    for _ in range(int(w * h / 3000)):
        x, y, r = rng.uniform(0, w), rng.uniform(0, h * .5), rng.uniform(0.6, 1.8) * w / 900
        d.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 240, rng.randint(120, 255)))
    d.ellipse([w * .78, h * .08, w * .78 + w * .07, h * .08 + w * .07], fill=(250, 245, 220, 255))
    img = put(img, lay)
    for depth, col, win, lit in ((0.42, (38, 40, 80), (150, 150, 200), 0.25), (0.55, (18, 20, 40), (255, 210, 120), 0.45)):
        lay, d = layer(w, h)
        x = -rng.uniform(0, w * .05)
        while x < w:
            bw = w * rng.uniform(0.05, 0.11)
            top = h * (depth + rng.uniform(0, 0.25))
            d.rectangle([x, top, x + bw, h], fill=col + (255,))
            if rng.random() < 0.25:
                d.rectangle([x + bw * .4, top - h * .05, x + bw * .45, top], fill=col + (255,))
            ww, wh = bw / 7, h * 0.016
            yy = top + wh * 1.5
            while yy < h - wh:
                for cx in range(3):
                    if rng.random() < lit:
                        wx = x + bw * (0.15 + cx * 0.28)
                        d.rectangle([wx, yy, wx + ww, yy + wh], fill=win + (255,))
                yy += wh * 2.2
            x += bw + w * rng.uniform(0.002, 0.012)
        img = put(img, lay)
    glow, d = layer(w, h)
    d.rectangle([0, h * .85, w, h], fill=(255, 170, 90, 70))
    return put(img, glow, h * 0.06)


@hq
def starry_night(w, h):
    img = vgrad(w, h, [(0, (6, 8, 30)), (0.6, (30, 40, 95)), (1.0, (60, 70, 130))])
    rng = random.Random(21)
    band, d = layer(w, h)
    for _ in range(60):                                         # a faint milky way
        x = rng.uniform(0, w)
        y = h * 0.75 - x / w * h * 0.6 + rng.uniform(-h * .08, h * .08)
        r = rng.uniform(.03, .08) * w
        d.ellipse([x - r, y - r * .6, x + r, y + r * .6], fill=(170, 160, 230, 18))
    img = put(img, band, w * 0.03)
    lay, d = layer(w, h)
    for _ in range(int(w * h / 1800)):
        x, y, r = rng.uniform(0, w), rng.uniform(0, h * .8), rng.uniform(0.5, 1.6) * w / 900
        d.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, rng.randint(110, 255)))
    for _ in range(9):
        star4(d, rng.uniform(0, w), rng.uniform(0, h * .6), w * rng.uniform(.006, .012), (255, 255, 235, 255))
    mx, my, mr = w * .2, h * .18, w * .055
    d.ellipse([mx - mr, my - mr, mx + mr, my + mr], fill=(250, 240, 200, 255))
    d.ellipse([mx - mr * .55, my - mr * 1.15, mx + mr * 1.45, my + mr * .85], fill=(0, 0, 0, 0))
    img = put(img, lay)
    lay, d = layer(w, h)
    d.polygon(ridge(rng, w, h, 0.82, 0.05), fill=(15, 20, 40, 255))
    d.polygon(ridge(rng, w, h, 0.9, 0.04), fill=(8, 10, 22, 255))
    return put(img, lay)


@hq
def garden(w, h):
    img = vgrad(w, h, [(0, (120, 185, 240)), (0.45, (210, 235, 250)), (0.451, (120, 185, 90)), (1.0, (75, 150, 60))])
    rng = random.Random(14)
    far, d = layer(w, h)
    for _ in range(18):
        x, r = rng.uniform(0, w), w * rng.uniform(0.05, 0.1)
        d.ellipse([x - r, h * .45 - r, x + r, h * .45 + r * .6], fill=(70 + rng.randint(0, 30), 140 + rng.randint(0, 30), 70, 255))
    img = put(img, far, w * 0.006)
    lay, d = layer(w, h)
    top, bot = h * 0.56, h * 0.72                              # white picket fence
    d.rectangle([0, top + (bot - top) * .25, w, top + (bot - top) * .35], fill=(250, 250, 245, 255))
    d.rectangle([0, top + (bot - top) * .7, w, top + (bot - top) * .8], fill=(250, 250, 245, 255))
    x = 0.0
    while x < w:
        pw = w * 0.022
        d.polygon([(x, bot), (x, top + pw), (x + pw / 2, top), (x + pw, top + pw), (x + pw, bot)], fill=(252, 252, 248, 255))
        x += pw * 1.9
    img = put(img, lay, w * 0.0015)
    lay, d = layer(w, h)
    flower_cols = [(250, 90, 120), (255, 200, 60), (250, 250, 250), (190, 110, 230), (255, 140, 60)]
    for row, (y0, s) in enumerate(((0.74, 0.07), (0.86, 0.09))):
        x = -w * 0.05
        while x < w * 1.05:
            r = w * s * rng.uniform(0.8, 1.2)
            d.ellipse([x - r, h * y0 - r * .7, x + r, h * y0 + r * 1.3], fill=(50 + row * 10, 120 + row * 15, 50, 255))
            for _ in range(7):
                fx, fy = x + rng.uniform(-r * .8, r * .8), h * y0 + rng.uniform(-r * .5, r * .6)
                fr = w * 0.009 * (1 + row * .4)
                c = rng.choice(flower_cols)
                for k in range(5):
                    a = 2 * math.pi * k / 5
                    px, py = fx + math.cos(a) * fr, fy + math.sin(a) * fr
                    d.ellipse([px - fr, py - fr, px + fr, py + fr], fill=c + (255,))
                d.ellipse([fx - fr * .7, fy - fr * .7, fx + fr * .7, fy + fr * .7], fill=(255, 220, 80, 255))
            x += r * 1.3
    return put(img, lay)


@hq
def cherry_blossom(w, h):
    img = vgrad(w, h, [(0, (255, 228, 238)), (1.0, (205, 225, 250))])
    rng = random.Random(9)
    lay, d = layer(w, h)
    branch = (95, 60, 55, 255)
    tips = []

    def grow(x, y, ang, length, width, depth):
        ex, ey = x + math.cos(ang) * length, y + math.sin(ang) * length
        d.line([(x, y), (ex, ey)], fill=branch, width=max(1, int(width)))
        d.ellipse([ex - width / 2, ey - width / 2, ex + width / 2, ey + width / 2], fill=branch)
        if depth == 0:
            tips.append((ex, ey))
            return
        for da in (-0.45, 0.35):
            grow(ex, ey, ang + da + rng.uniform(-.15, .15), length * rng.uniform(0.6, 0.78), width * 0.68, depth - 1)
        tips.append((ex, ey))

    grow(-w * 0.02, h * 0.04, 0.12, w * 0.17, w * 0.03, 5)
    grow(w * 1.02, h * 0.1, math.pi - 0.18, w * 0.15, w * 0.028, 5)
    img = put(img, lay)
    lay, d = layer(w, h)
    pinks = [(255, 183, 205), (255, 205, 222), (248, 160, 190), (255, 225, 235)]
    for tx, ty in tips:
        for _ in range(6):
            r = w * rng.uniform(0.012, 0.024)
            x, y = tx + rng.uniform(-w * .03, w * .03), ty + rng.uniform(-w * .03, w * .03)
            d.ellipse([x - r, y - r, x + r, y + r], fill=rng.choice(pinks) + (235,))
    for _ in range(40):                                         # falling petals
        x, y, r = rng.uniform(0, w), rng.uniform(h * .3, h), w * rng.uniform(0.004, 0.008)
        d.ellipse([x - r * 1.6, y - r, x + r * 1.6, y + r], fill=rng.choice(pinks) + (200,))
    return put(img, lay, w * 0.0015)


@hq
def forest(w, h):
    img = vgrad(w, h, [(0, (200, 230, 210)), (0.6, (150, 200, 160)), (1.0, (60, 110, 70))])
    rng = random.Random(4)
    for k, col in enumerate(((120, 170, 135), (85, 140, 100), (55, 105, 70), (30, 70, 45))):
        lay, d = layer(w, h)
        n = 9 + k * 3
        for i in range(n):
            cx = w * (i + rng.uniform(-.3, .3)) / (n - 1)
            hgt = h * (0.3 + k * 0.08) * rng.uniform(0.85, 1.15)
            pine(d, cx, h * (0.6 + k * 0.12), hgt, col + (255,))
        d.rectangle([0, h * (0.595 + k * 0.12), w, h], fill=col + (255,))
        img = put(img, lay, w * 0.004 * (3 - k) if k < 3 else 0)
    rays, d = layer(w, h)
    for i in range(5):
        x = w * (0.15 + i * 0.18)
        d.polygon([(x, 0), (x + w * .06, 0), (x + w * .2, h), (x + w * .1, h)], fill=(255, 255, 220, 40))
    return put(img, rays, w * 0.02)


@hq
def underwater(w, h):
    img = vgrad(w, h, [(0, (70, 200, 230)), (0.6, (25, 110, 175)), (1.0, (12, 55, 115))])
    rng = random.Random(6)
    rays, d = layer(w, h)
    for i in range(6):
        x = w * (0.05 + i * 0.17)
        d.polygon([(x, 0), (x + w * .05, 0), (x + w * .14, h * .8), (x + w * .06, h * .8)], fill=(220, 250, 255, 45))
    img = put(img, rays, w * 0.02)
    lay, d = layer(w, h)
    d.polygon([(0, h * .9)] + [(w * i / 20, h * (0.88 + 0.02 * math.sin(i))) for i in range(21)] + [(w, h), (0, h)],
              fill=(225, 205, 150, 255))
    for i in range(9):                                          # sea grass
        x0 = w * (0.03 + i * 0.12 + rng.uniform(-.02, .02))
        hgt = h * rng.uniform(0.25, 0.45)
        pts = [(x0 + w * 0.015 * math.sin(t / 3 + i), h * .93 - hgt * t / 10) for t in range(11)]
        d.line(pts, fill=(40, 150, 90, 255), width=max(2, int(w * 0.008)))
    for i in range(5):                                          # simple fish
        fx, fy, s = w * rng.uniform(.1, .9), h * rng.uniform(.2, .6), w * rng.uniform(.025, .04)
        col = rng.choice([(255, 150, 50), (255, 210, 60), (250, 110, 120)])
        flip = rng.choice((-1, 1))
        d.ellipse([fx - s, fy - s * .55, fx + s, fy + s * .55], fill=col + (255,))
        d.polygon([(fx - flip * s * .8, fy), (fx - flip * s * 1.6, fy - s * .5), (fx - flip * s * 1.6, fy + s * .5)], fill=col + (255,))
        d.ellipse([fx + flip * s * .5 - s * .1, fy - s * .2, fx + flip * s * .5 + s * .1, fy], fill=(30, 30, 40, 255))
    for _ in range(30):                                         # bubbles
        x, y, r = rng.uniform(0, w), rng.uniform(0, h * .85), w * rng.uniform(.004, .014)
        d.ellipse([x - r, y - r, x + r, y + r], outline=(230, 250, 255, 200), width=max(1, int(r * .25)))
    return put(img, lay, w * 0.001)


@hq
def snowy_night(w, h):
    img = vgrad(w, h, [(0, (18, 35, 85)), (0.6, (60, 95, 155)), (1.0, (95, 130, 185))])
    rng = random.Random(12)
    lay, d = layer(w, h)
    d.ellipse([w * .72, h * .07, w * .72 + w * .08, h * .07 + w * .08], fill=(250, 248, 230, 255))
    img = put(img, lay)
    lay, d = layer(w, h)
    d.polygon(ridge(rng, w, h, 0.7, 0.05), fill=(205, 220, 240, 255))
    for i in range(10):
        pine(d, w * (0.02 + i * 0.11 + rng.uniform(-.02, .02)), h * rng.uniform(.74, .8), h * rng.uniform(.25, .38),
             (25, 75, 60, 255), (240, 245, 255, 255))
    d.polygon(ridge(rng, w, h, 0.84, 0.03), fill=(235, 242, 252, 255))
    img = put(img, lay)
    lay, d = layer(w, h)
    for _ in range(int(w * h / 2500)):
        x, y, r = rng.uniform(0, w), rng.uniform(0, h), w * rng.uniform(0.0015, 0.004)
        d.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, rng.randint(150, 240)))
    return put(img, lay, w * 0.0008)


@hq
def rainbow_sky(w, h):
    img = vgrad(w, h, [(0, (90, 170, 240)), (1.0, (200, 230, 252))])
    lay, d = layer(w, h)
    cols = [(240, 70, 70), (250, 150, 50), (250, 220, 70), (90, 190, 90), (70, 140, 230), (110, 90, 200), (170, 90, 200)]
    cx, cy, r = w * 0.5, h * 1.05, w * 0.62
    bw = w * 0.022
    for i, c in enumerate(cols):
        rr = r - i * bw
        d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=c + (170,))
    rr = r - len(cols) * bw
    d.ellipse([cx - rr, cy - rr, cx + rr, cy + rr], fill=(0, 0, 0, 0))
    img = put(img, lay, w * 0.003)
    lay, d = layer(w, h)
    for cx2, cy2, s in ((.12, .82, .09), (.88, .85, .1), (.3, .15, .06), (.75, .2, .05)):
        cloud(d, w * cx2, h * cy2, w * s, (255, 255, 255, 245))
    return put(img, lay, w * 0.003)


@hq
def galaxy(w, h):
    img = vgrad(w, h, [(0, (10, 6, 30)), (1.0, (25, 10, 55))])
    rng = random.Random(31)
    neb, d = layer(w, h)
    for _ in range(45):
        x, y, r = rng.uniform(0, w), rng.uniform(0, h), w * rng.uniform(0.06, 0.2)
        c = rng.choice([(150, 60, 200), (60, 90, 220), (220, 70, 150), (70, 190, 220)])
        d.ellipse([x - r, y - r * .7, x + r, y + r * .7], fill=c + (28,))
    img = put(img, neb, w * 0.04)
    lay, d = layer(w, h)
    for _ in range(int(w * h / 1200)):
        x, y, r = rng.uniform(0, w), rng.uniform(0, h), rng.uniform(0.5, 1.7) * w / 900
        d.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255, rng.randint(100, 255)))
    for _ in range(12):
        star4(d, rng.uniform(0, w), rng.uniform(0, h), w * rng.uniform(.006, .014), (255, 250, 255, 255))
    return put(img, lay)


# ---------------------------------------------------------------- party
def _bokeh(bg_stops, colors, seed, n=55, big=0.07):
    @hq
    def f(w, h):
        img = vgrad(w, h, bg_stops)
        rng = random.Random(seed)
        for blur, alpha, scale in ((w * 0.012, 70, 1.4), (w * 0.004, 120, 0.9), (0, 170, 0.5)):
            lay, d = layer(w, h)
            for _ in range(n // 3):
                x, y, r = rng.uniform(0, w), rng.uniform(0, h), w * big * scale * rng.uniform(0.4, 1.0)
                d.ellipse([x - r, y - r, x + r, y + r], fill=rng.choice(colors) + (alpha,))
            img = put(img, lay, blur)
        return img
    return f


@hq
def fireworks(w, h):
    img = vgrad(w, h, [(0, (5, 8, 30)), (0.8, (35, 30, 80)), (1.0, (60, 40, 90))])
    rng = random.Random(15)
    glow, dg = layer(w, h)
    lay, d = layer(w, h)
    for cx, cy, r, c in ((.22, .25, .16, (255, 90, 120)), (.7, .2, .2, (90, 200, 255)), (.48, .45, .12, (255, 215, 90)),
                         (.85, .5, .11, (150, 255, 150)), (.1, .55, .1, (220, 120, 255))):
        x0, y0, rr = w * cx, h * cy, w * r
        dg.ellipse([x0 - rr, y0 - rr, x0 + rr, y0 + rr], fill=c + (60,))
        for k in range(28):
            a = 2 * math.pi * k / 28 + rng.uniform(-.05, .05)
            L = rr * rng.uniform(0.75, 1.0)
            ex, ey = x0 + math.cos(a) * L, y0 + math.sin(a) * L
            d.line([(x0 + math.cos(a) * L * .25, y0 + math.sin(a) * L * .25), (ex, ey)], fill=c + (230,), width=max(1, int(w * .003)))
            d.ellipse([ex - w * .004, ey - w * .004, ex + w * .004, ey + w * .004], fill=(255, 255, 240, 255))
    img = put(img, glow, w * 0.05)
    img = put(img, lay, w * 0.0008)
    lay, d = layer(w, h)
    d.polygon(ridge(rng, w, h, 0.9, 0.03), fill=(10, 10, 25, 255))
    return put(img, lay)


@hq
def balloons(w, h):
    img = vgrad(w, h, [(0, (255, 240, 246)), (1.0, (232, 240, 255))])
    rng = random.Random(17)
    cols = [(255, 105, 140), (255, 200, 70), (90, 180, 255), (140, 220, 150), (190, 130, 240), (255, 150, 90)]
    lay, d = layer(w, h)
    spots = [(.08, .2), (.2, .55), (.12, .85), (.9, .18), (.8, .5), (.92, .82), (.3, .12), (.7, .1), (.5, .08)]
    for sx, sy in spots:
        bx, by, r = w * sx, h * sy, w * rng.uniform(0.045, 0.065)
        c = rng.choice(cols)
        d.line([(bx, by + r * 1.2)] + [(bx + r * 0.2 * math.sin(t / 2), by + r * 1.2 + t * h * 0.03) for t in range(1, 10)],
               fill=(150, 150, 160, 255), width=max(1, int(w * .002)))
        d.ellipse([bx - r, by - r * 1.2, bx + r, by + r * 1.2], fill=c + (255,))
        d.polygon([(bx, by + r * 1.15), (bx - r * .15, by + r * 1.35), (bx + r * .15, by + r * 1.35)], fill=c + (255,))
        d.ellipse([bx - r * .55, by - r * .85, bx - r * .2, by - r * .35], fill=(255, 255, 255, 140))
    for _ in range(70):
        x, y, s = rng.uniform(0, w), rng.uniform(0, h), w * rng.uniform(.004, .009)
        d.rectangle([x, y, x + s, y + s * 2], fill=rng.choice(cols) + (200,))
    return put(img, lay, w * 0.0008)


@hq
def hearts(w, h):
    img = vgrad(w, h, [(0, (255, 214, 228)), (1.0, (250, 160, 190))])
    rng = random.Random(19)
    for blur, alpha, scale in ((w * 0.01, 90, 1.3), (w * 0.002, 190, 0.7)):
        lay, d = layer(w, h)
        for _ in range(16):
            heart(d, rng.uniform(0, w), rng.uniform(0, h), w * 0.06 * scale * rng.uniform(.5, 1),
                  rng.choice([(255, 90, 130), (255, 255, 255), (235, 60, 100), (255, 170, 200)]) + (alpha,))
        img = put(img, lay, blur)
    return img


@hq
def fiesta_flags(w, h):
    img = vgrad(w, h, [(0, (95, 185, 245)), (0.7, (200, 235, 255)), (1.0, (255, 235, 190))])
    rng = random.Random(23)
    cols = [(240, 60, 60), (255, 200, 40), (40, 150, 240), (60, 190, 90), (250, 120, 200), (255, 140, 40), (255, 255, 255)]
    lay, d = layer(w, h)
    for row, (y0, sag) in enumerate(((0.06, 0.1), (0.24, 0.12), (0.44, 0.1))):
        n = 18
        pts = [(w * i / n, h * (y0 + sag * math.sin(math.pi * i / n))) for i in range(n + 1)]
        d.line(pts, fill=(90, 70, 60, 255), width=max(1, int(w * .002)))
        for i in range(n):
            (xa, ya), (xb, yb) = pts[i], pts[i + 1]
            fl = h * 0.07
            d.polygon([(xa + (xb - xa) * .08, ya), (xb - (xb - xa) * .08, yb), ((xa + xb) / 2, (ya + yb) / 2 + fl)],
                      fill=cols[(i + row * 3) % len(cols)] + (255,))
    for _ in range(50):
        x, y, s = rng.uniform(0, w), rng.uniform(h * .5, h), w * rng.uniform(.004, .008)
        d.ellipse([x, y, x + s, y + s], fill=rng.choice(cols) + (200,))
    return put(img, lay, w * 0.0008)


@hq
def gold_sparkle(w, h):
    img = radial(w, h, 0.5, 0.35, (255, 246, 225), (215, 175, 110), 0.95, 1.0, 1.3)
    rng = random.Random(27)
    for blur, alpha, scale in ((w * 0.01, 90, 1.3), (w * 0.003, 150, 0.6)):
        lay, d = layer(w, h)
        for _ in range(26):
            x, y, r = rng.uniform(0, w), rng.uniform(0, h), w * 0.04 * scale * rng.uniform(.4, 1)
            d.ellipse([x - r, y - r, x + r, y + r], fill=rng.choice([(255, 225, 140), (255, 250, 230), (230, 180, 90)]) + (alpha,))
        img = put(img, lay, blur)
    lay, d = layer(w, h)
    for _ in range(18):
        star4(d, rng.uniform(0, w), rng.uniform(0, h), w * rng.uniform(.008, .018), (255, 255, 245, 255))
    return put(img, lay, w * 0.0006)


@hq
def stage_curtain(w, h):
    img = radial(w, h, 0.5, 0.95, (150, 30, 40), (45, 5, 12), 0.6, 0.9, 1.2)
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    folds = 0.62 + 0.38 * (0.5 + 0.5 * np.sin(x / w * 2 * math.pi * 9)) ** 1.5
    cur = np.dstack([175 * folds, 22 * folds, 35 * folds]).astype(np.uint8)
    curtain = Image.fromarray(cur, "RGB")
    m = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(m)
    d.polygon([(0, 0), (w * .28, 0), (w * .2, h * .45), (w * .12, h)] + [(0, h)], fill=255)
    d.polygon([(w, 0), (w * .72, 0), (w * .8, h * .45), (w * .88, h), (w, h)], fill=255)
    d.rectangle([0, 0, w, h * .12], fill=255)
    for i in range(12):                                         # scalloped top
        cx = w * (i + .5) / 12
        d.ellipse([cx - w / 24, h * .08, cx + w / 24, h * .17], fill=255)
    img.paste(curtain, (0, 0), m.filter(ImageFilter.GaussianBlur(w * 0.002)))
    lay, d = layer(w, h)
    d.ellipse([w * .25, h * .7, w * .75, h * 1.05], fill=(255, 235, 180, 60))
    d.polygon([(w * .44, 0), (w * .56, 0), (w * .75, h), (w * .25, h)], fill=(255, 240, 200, 28))
    lay2, d2 = layer(w, h)
    d2.rectangle([0, h * .125, w, h * .14], fill=(230, 180, 70, 255))
    return put(put(img, lay, w * 0.03), lay2)


@hq
def christmas_lights(w, h):
    img = _bokeh([(0, (20, 45, 35)), (1.0, (60, 15, 25))], [(255, 70, 70), (255, 210, 90), (90, 220, 120), (255, 250, 230)],
                 33, 60, 0.05)((w, h))
    lay, d = layer(w, h)
    cols = [(255, 60, 60), (255, 215, 80), (80, 220, 120), (90, 160, 255)]
    for row, (y0, sag) in enumerate(((0.08, 0.08), (0.3, 0.1))):
        n = 16
        pts = [(w * i / n, h * (y0 + sag * math.sin(math.pi * i / n))) for i in range(n + 1)]
        d.line(pts, fill=(20, 60, 30, 255), width=max(1, int(w * .003)))
        for i, (bx, by) in enumerate(pts[1:-1]):
            r = w * 0.012
            c = cols[(i + row) % len(cols)]
            d.ellipse([bx - r * 1.8, by, bx + r * 1.8, by + r * 4.2], fill=c + (70,))
            d.ellipse([bx - r * .7, by + r * .8, bx + r * .7, by + r * 3], fill=c + (255,))
    return put(img, lay, w * 0.001)


party_lights = _bokeh([(0, (40, 10, 60)), (1.0, (10, 10, 40))],
                      [(255, 90, 160), (255, 200, 80), (120, 180, 255), (180, 110, 255), (255, 140, 90)], 29)

CLEAN = {
    "Studio White": studio((255, 255, 255), (205, 210, 218)),
    "Studio Grey": studio((205, 208, 214), (110, 115, 125)),
    "Studio Cream": studio((255, 248, 232), (220, 200, 170)),
    "Studio Black": studio((70, 72, 80), (8, 8, 12)),
    "Soft Pink": studio((255, 236, 242), (240, 180, 200)),
    "Soft Blue": studio((236, 245, 255), (165, 195, 235)),
}
SCENERY = {
    "Beach": beach, "Tropical Sunset": tropical_sunset, "Mountains": mountains, "Rice Terraces": rice_terraces,
    "City Night": city_night, "Starry Night": starry_night, "Garden": garden, "Cherry Blossom": cherry_blossom,
    "Forest": forest, "Underwater": underwater, "Snowy Night": snowy_night, "Rainbow Sky": rainbow_sky, "Galaxy": galaxy,
}
PARTY = {
    "Fireworks": fireworks, "Party Lights": party_lights, "Balloons": balloons, "Hearts": hearts,
    "Fiesta Flags": fiesta_flags, "Gold Sparkle": gold_sparkle, "Stage Curtain": stage_curtain,
    "Christmas Lights": christmas_lights,
}
