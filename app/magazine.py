"""Magazine cover layouts: the customer's photo printed like the cover of a magazine.

Every cover is typography and layout only (big masthead, cover lines, issue line and price, barcode block, solid
bands and boxes): no clip-art. The magazine names are invented Tagalog words; none of them copies a real magazine's
name, logo or look.

How a cover is made:
- `pick_texts()` chooses the words once per customer turn (masthead, strap, issue, price, 3-4 cover lines, kicker,
  headline). The live preview, the review screen and the print all use the same words.
- `layers()` draws the words as two see-through pictures: BACK (the masthead, which the person may stand in front of)
  and FRONT (everything else). The colours are picked so that on the 1-bit thermal printer dark colours print black
  and light colours print white (`mono()`), so one drawing serves the screen, the colour copy and the thermal paper.
- `cover_color()` puts them on the colour photo; `cover_mono()` on the dithered thermal tile.
"""
from __future__ import annotations

import datetime as dt
import random
import re
import sys
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parent))
import receipt as R  # noqa: E402

FONT_DIR = Path(__file__).resolve().parent / "fonts"
FONTS = {
    "anton": "Anton-Regular.ttf",            # tall condensed bold (SIL OFL 1.1)
    "abril": "AbrilFatface-Regular.ttf",     # high-contrast display serif (SIL OFL 1.1)
    "archivo": "ArchivoBlack-Regular.ttf",   # heavy grotesque (SIL OFL 1.1)
    "bebas": "BebasNeue-Regular.ttf",        # all-caps condensed (SIL OFL 1.1)
    "pacifico": "Pacifico-Regular.ttf",      # brush script (already bundled for titles)
}
RATIO = 1.32                 # cover height / width (close to a real magazine)
MIN_RATIO, MAX_RATIO = 0.9, 1.5
SS = 2                       # drawn this many times bigger, then shrunk: smooth letters, clean 1-bit edges

INK = (17, 17, 17)           # "black": prints black
PAPER = (255, 255, 255)      # "white": prints white
LIMITS = {"masthead": 16, "line": 44, "price": 14, "issue": 24, "lines": 30, "name": 20}

MONTHS = ["JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST", "SEPTEMBER", "OCTOBER",
          "NOVEMBER", "DECEMBER"]

# id, name on the customer's layout button, masthead, look, colours (dark accent prints black, light accent white)
COVERS: list[dict] = [
    {"id": "fashion", "name": "Fashion", "masthead": "GANDA", "look": "classic", "mast_font": "abril",
     "head_font": "abril", "accent": (200, 16, 46), "light": (255, 214, 64),
     "strap": "THE STYLE ISSUE", "kicker": "EXCLUSIVE", "kicker_name": "COVER STAR",
     "headlines": ["BORN TO SLAY", "MAIN CHARACTER ENERGY", "ICONIC, AS ALWAYS", "WALANG KUPAS",
                   "THE LOOK OF THE YEAR", "STYLE ICON NA 'TO"],
     "lines": ["10 Ways to Pose Like It's Your Birthday", "OOTD Secrets: Kahit Ukay, Pang-Runway",
               "Why Everyone Is Copying This Smile", "The Glow-Up Nobody Saw Coming", "Effortless Chic, Kahit Puyat",
               "Your Best Angle? Lahat!", "Red Carpet Ready in 3 Seconds", "Confidence Is the New Black",
               "The Pose That Broke the Internet", "Sleek, Chic, at Medyo Sabog", "Minimalist Look, Maximum Ganda",
               "Fashion Week Who? Dito ang Style"]},
    {"id": "showbiz", "name": "Showbiz", "masthead": "SIKAT", "look": "tabloid", "mast_font": "anton",
     "head_font": "anton", "accent": (200, 16, 46), "light": (255, 214, 64),
     "strap": "CELEBS · SCOOPS · EXCLUSIVES", "kicker": "BREAKING", "kicker_name": "EXCLUSIVE", "burst": "WALANG FILTER!",
     "headlines": ["THE NEXT BIG STAR", "SUPERSTAR IN THE MAKING", "FAN SIGN NA PO!", "TRENDING NO. 1",
                   "ARTISTA VIBES", "BIDA SA LAHAT"],
     "lines": ["First Interview: Paano Maging Sikat", "Fans Line Up for Autographs", "Spotted: Smiling Nonstop",
               "Movie Offer? Abangan!", "The Secret Behind That Smile", "Paparazzi Can't Keep Up",
               "From Photo Booth to Billboard", "Teleserye Lead Role, Confirmed?", "Behind the Scenes ng Shoot",
               "Endorsement Deals Pouring In", "The Wave That Fans Love", "Sold Out ang Meet and Greet"]},
    {"id": "sports", "name": "Sports", "masthead": "PANALO", "look": "sports", "mast_font": "anton",
     "head_font": "anton", "accent": (11, 61, 145), "light": (255, 214, 64),
     "strap": "THE CHAMPIONS ISSUE", "kicker": "MVP", "kicker_name": "PLAYER OF THE YEAR",
     "headlines": ["UNSTOPPABLE", "GAME ON!", "PANALO TALAGA", "CHAMPION MOVES", "THE COMEBACK STAR", "ALL-STAR SEASON"],
     "lines": ["Training Secrets: Puro Selfie Lang", "How to Win Every Group Photo", "Undefeated sa Pose Battle",
               "The Smile That Won the Finals", "Bench Warmer No More", "Gold Medal sa Ngiti",
               "Full Court Press: Fans Go Wild", "From Barangay League to the Big Time", "Game Day Look, Locked In",
               "Record-Breaking Saya", "Highlights You Can't Miss", "Coach Says: Pang-MVP Talaga"]},
    {"id": "business", "name": "Business", "masthead": "ASENSO", "look": "business", "mast_font": "archivo",
     "head_font": "archivo", "accent": (20, 90, 50), "light": (255, 214, 64),
     "strap": "MOVERS · SHAKERS · NEGOSYO", "kicker": "POWER LIST", "kicker_name": "CEO OF THE MONTH",
     "headlines": ["THE BOSS HAS ARRIVED", "SUCCESS LOOKS LIKE THIS", "MILLIONAIRE MINDSET", "TOP 1 SA NEGOSYO",
                   "BIG DEALS ONLY", "AYOS ANG ASENSO"],
     "lines": ["How to Close Deals With One Smile", "Ipon Tips: From Sari-Sari to Empire", "The Power Pose Every Boss Knows",
               "Good Vibes Are Up 300%", "Startup Secrets Revealed", "Work Hard, Picture Harder",
               "Stocks of Saya Hit Record High", "Leadership Lessons sa Photo Booth", "Hustle Mode: Always On",
               "Negosyo Tips na Sure Panalo", "The Handshake That Changed It All", "Business Casual, Business Ready"]},
    {"id": "travel", "name": "Travel", "masthead": "LAKBAY", "look": "travel", "mast_font": "anton",
     "head_font": "anton", "accent": (14, 77, 100), "light": (255, 214, 64),
     "strap": "EXPLORE · DISCOVER · ENJOY", "kicker": "COVER STORY", "kicker_name": "TRAVELER OF THE YEAR",
     "headlines": ["WANDERLUST MODE ON", "SAAN TAYO NEXT?", "PASSPORT READY", "ADVENTURE AWAITS", "BIYAHE NA!",
                   "THE GREAT ESCAPE"],
     "lines": ["48 Hours sa Probinsya: The Guide", "Beaches You Need to See This Summer", "Pack Light, Smile Big",
               "Hidden Gems na Hindi Pa Viral", "Road Trip Playlist Essentials", "The Best View? Ito Na 'Yun",
               "Island Hopping on a Budget", "Food Trip: Saan ang Masarap?", "Sunrise Chasers Unite",
               "Travel Buddy Goals", "Lost and Loving It", "Postcards from Paradise"]},
    {"id": "pinoy", "name": "Pinoy Chika", "masthead": "CHIKA", "look": "pinoy", "mast_font": "archivo",
     "head_font": "anton", "accent": (214, 22, 110), "light": (255, 214, 64),
     "strap": "HOT STORIES · HOT TAKES", "kicker": "TRENDING", "kicker_name": "SPOTTED", "burst": "HOT!",
     "headlines": ["TALK OF THE TOWN", "VIRAL NA NAMAN!", "BIDA NG BARANGAY", "MAINIT NA CHIKA", "SIYA NA ANG PEG",
                   "FEELING SIKAT, SIKAT NGA"],
     "lines": ["Bakit Ang Saya Nila? Alamin!", "The Picture Everyone Is Talking About", "Exclusive: Walang Retoke, Promise!",
               "Best Friends Forever? Confirmed!", "Lodi Status: Achieved", "The Selfie That Broke the Group Chat",
               "Bes, Ikaw na Ang Peg", "Petmalu Moments Caught on Camera", "Marites Approved: 10/10",
               "Secrets of the Perfect Pose", "Pa-Autograph Naman!", "May Pa-Merienda Ba?"]},
    {"id": "kilig", "name": "Kilig (couples)", "masthead": "Kilig", "look": "classic", "mast_font": "pacifico",
     "head_font": "anton", "accent": (214, 22, 110), "light": (255, 214, 64),
     "strap": "THE LOVE ISSUE", "kicker": "COUPLE GOALS", "kicker_name": "COVER STAR",
     "headlines": ["FOREVER IS REAL", "KILIG TO THE BONES", "SWEETEST PAIR", "LOVE WINS", "ENDGAME NA 'TO",
                   "THE ONE, CONFIRMED"],
     "lines": ["Paano Malalaman Kung Siya Na?", "10 Signs na Sweet Kayo", "The Love Story Everyone Is Shipping",
               "First Date Tips: Ngiti Lang", "Kilig Moments Caught on Camera", "Forever Starts at the Photo Booth",
               "Love Language: Picture Together", "Sweet Nothings, Big Smiles", "Relationship Goals, Unlocked",
               "Ang Tamis, Nakakalanggam!", "Holding Hands Since Day One", "Mula Crush Hanggang Forever"]},
]
BY_ID = {c["id"]: c for c in COVERS}
DEFAULT_PRICE = "PRICELESS"
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_NAME_OK = re.compile(r"^[A-Za-z0-9ÑñÁÉÍÓÚáéíóúÜü .,'&!?-]+$")


def get(cid: str) -> dict:
    if cid not in BY_ID:
        raise KeyError(cid)
    return BY_ID[cid]


# -- owner's text (settings) ---------------------------------------------------------------------------------------
def _clean_lines(text: str) -> list[str]:
    return [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]


def check_covers(v) -> dict:
    """Validate the owner's cover text: {cover id: {masthead, lines, price, issue}}. Empty values = built-in.
    Raises ValueError with a plain message."""
    if not isinstance(v, dict) or len(v) > len(COVERS):
        raise ValueError("mag_covers: one entry per magazine cover")
    out: dict = {}
    for cid, d in v.items():
        if cid not in BY_ID:
            raise ValueError(f"mag_covers: unknown cover {cid!r}")
        if not isinstance(d, dict) or set(d) - {"masthead", "lines", "price", "issue"}:
            raise ValueError("mag_covers: masthead, lines, price and issue only")
        name = BY_ID[cid]["name"]
        e: dict = {}
        for k, lim in (("masthead", LIMITS["masthead"]), ("price", LIMITS["price"]), ("issue", LIMITS["issue"])):
            s = d.get(k, "")
            if not isinstance(s, str) or _CTRL.search(s) or len(s.strip()) > lim:
                raise ValueError(f"{name} cover, {k}: up to {lim} letters")
            if s.strip():
                e[k] = s.strip()
        lines = d.get("lines", "")
        if not isinstance(lines, str) or len(lines) > 2000:
            raise ValueError(f"{name} cover, cover lines: up to 2000 letters")
        got = _clean_lines(lines)
        if len(got) > LIMITS["lines"]:
            raise ValueError(f"{name} cover: up to {LIMITS['lines']} cover lines")
        for ln in got:
            if _CTRL.search(ln) or not 3 <= len(ln) <= LIMITS["line"]:
                raise ValueError(f"{name} cover, line {ln[:20]!r}: each cover line 3 to {LIMITS['line']} letters")
        if got:
            if len(got) < 3:
                raise ValueError(f"{name} cover: type at least 3 cover lines (or none for the built-in ones)")
            e["lines"] = "\n".join(got)
        if e:
            out[cid] = e
    return out


def clean_name(name) -> str:
    """The customer's name for the cover: up to 20 letters; '' when empty. ValueError for odd characters."""
    if name is None:
        return ""
    if not isinstance(name, str):
        raise ValueError("Type a name")
    n = " ".join(name.split())
    if not n:
        return ""
    if len(n) > LIMITS["name"]:
        raise ValueError(f"Up to {LIMITS['name']} letters")
    if not _NAME_OK.match(n):
        raise ValueError("Letters, numbers and spaces only")
    try:
        import aifun
        if aifun._UNSAFE.search(n):                   # the same family-safe word check as the owner's AI lists
            raise ValueError("Please type another name")
    except (ImportError, AttributeError):
        pass
    return n


def issue_text(when: dt.datetime, custom: str = "") -> str:
    if custom:
        return custom.replace("{month}", MONTHS[when.month - 1]).replace("{year}", str(when.year)).upper()
    return f"{MONTHS[when.month - 1]} {when.year}"


def pick_texts(cid: str, custom: dict | None = None, rng: random.Random | None = None, *, name: str = "",
               event_title: str = "", when: dt.datetime | None = None, first: bool = False) -> dict:
    """The words of one cover. first=True gives a fixed pick (thumbnails, admin preview)."""
    c = get(cid)
    custom = (custom or {}).get(cid, {})
    rng = rng or random.Random()
    when = when or dt.datetime.now()
    pool = _clean_lines(custom.get("lines", "")) or list(c["lines"])
    n = min(len(pool), 4 if c["look"] in ("classic", "sports") else 3)
    lines = pool[:n] if first else rng.sample(pool, n)
    if name:
        kicker, headline = c["kicker_name"], name.upper()
    else:
        kicker, headline = c["kicker"], (c["headlines"][0] if first else rng.choice(c["headlines"]))
    return {"cover": cid, "masthead": custom.get("masthead") or c["masthead"],
            "strap": event_title.upper() if event_title else c["strap"],
            "issue": issue_text(when, custom.get("issue", "")),
            "price": custom.get("price") or DEFAULT_PRICE,
            "lines": lines, "kicker": kicker, "headline": headline,
            "barcode": f"{when:%y%m%d}{rng.randint(10, 99) if not first else 10}", "burst": c.get("burst", "")}


# -- drawing helpers -----------------------------------------------------------------------------------------------
@lru_cache(maxsize=256)
def _font(key: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT_DIR / FONTS[key]), max(6, int(size)))


@lru_cache(maxsize=16)
def _has_peso(key: str) -> bool:
    f = _font(key, 40)
    return f.getmask("₱").getbbox() != f.getmask("").getbbox()


def _safe(key: str, text: str) -> str:
    """Letters this font cannot draw are swapped for a near one (the peso sign is missing from some display fonts)."""
    if "₱" in text and not _has_peso(key):
        text = text.replace("₱", "P")
    return text


def _width(font, text: str, track: float = 0.0) -> float:
    if not track or len(text) < 2:
        return font.getlength(text)
    return sum(font.getlength(ch) for ch in text) + track * (len(text) - 1)


def _ink(font, text: str, sw: int = 0) -> tuple[int, int, int, int]:
    return font.getbbox(text or " ", stroke_width=sw)


def _fit(key: str, text: str, max_w: float, max_h: float, *, track_em: float = 0.0, lo: int = 6) -> ImageFont.FreeTypeFont:
    """Largest size of `key` at which `text` fits max_w wide and max_h tall (ink height)."""
    text = _safe(key, text)
    a, b = lo, max(lo, int(max_h * 1.6))
    while a < b:
        m = (a + b + 1) // 2
        f = _font(key, m)
        x0, y0, x1, y1 = _ink(f, text)
        if _width(f, text, track_em * m) <= max_w and (y1 - y0) <= max_h:
            a = m
        else:
            b = m - 1
    return _font(key, a)


def _text(d: ImageDraw.ImageDraw, x: float, y: float, text: str, font, fill, *, sw: int = 0, sf=INK,
          track: float = 0.0, align: str = "left", width: float | None = None, key: str = "") -> tuple[float, float]:
    """Draw text with its INK top at y. align left / right (x = right edge) / center (x = middle).
    Returns (width, ink height)."""
    if key:
        text = _safe(key, text)
    w = _width(font, text, track)
    if align == "right":
        x -= w
    elif align == "center":
        x -= w / 2
    x0, y0, x1, y1 = _ink(font, text, sw)
    top = y - y0
    if not track or len(text) < 2:
        d.text((x, top), text, font=font, fill=fill, stroke_width=sw, stroke_fill=sf)
    else:
        cx = x
        for ch in text:
            d.text((cx, top), ch, font=font, fill=fill, stroke_width=sw, stroke_fill=sf)
            cx += font.getlength(ch) + track
    return w, y1 - y0


def _wrap(key: str, text: str, size: int, max_w: float, max_lines: int, min_size: int):
    """(font, lines) with every line within max_w; the size shrinks until it fits in max_lines."""
    text = _safe(key, text)
    s = size
    while True:
        f = _font(key, s)
        words, lines, cur = text.split(), [], ""
        for wd in words:
            t = (cur + " " + wd).strip()
            if cur and f.getlength(t) > max_w:
                lines.append(cur)
                cur = wd
            else:
                cur = t
        if cur:
            lines.append(cur)
        if len(lines) == 2 and len(words) > 2:              # balance two rows: no lonely last word
            best = None
            for k in range(1, len(words)):
                a, b = " ".join(words[:k]), " ".join(words[k:])
                m = max(f.getlength(a), f.getlength(b))
                if m <= max_w and (best is None or m < best[0]):
                    best = (m, [a, b])
            if best:
                lines = best[1]
        if (len(lines) <= max_lines and all(f.getlength(ln) <= max_w for ln in lines)) or s <= min_size:
            return f, lines[:max_lines]
        s = max(min_size, int(s * 0.9))


def _stroke(size: int) -> int:
    """Outline width: thicker for small words, so they stay readable over a dithered thermal photo."""
    return max(2, round(size * (0.11 if size < 60 else 0.075)))


def _box(d, x, y, text, font, fg, bg, padx, pady, *, align="left", key="") -> tuple[float, float]:
    """Text on a solid box (top-left x, y; align right = x is the right edge). Returns (box width, box height)."""
    text = _safe(key, text) if key else text
    x0, y0, x1, y1 = _ink(font, text)
    tw, th = font.getlength(text), y1 - y0
    bw, bh = tw + 2 * padx, th + 2 * pady
    if align == "right":
        x -= bw
    d.rectangle([x, y, x + bw, y + bh], fill=bg)
    d.text((x + padx, y + pady - y0), text, font=font, fill=fg)
    return bw, bh


def _barcode(d, x, y, w, h, data: str, u: float) -> None:
    """White block with a Code128 barcode (decorative, but valid) and a tiny caption, like a newsstand cover."""
    d.rectangle([x, y, x + w, y + h], fill=PAPER)
    bits = R.code128b_modules(data)
    pad = w * 0.08
    px = (w - 2 * pad) / len(bits)
    bar_h = h * 0.68
    for i, b in enumerate(bits):
        if b == "1":
            d.rectangle([x + pad + i * px, y + h * 0.09, x + pad + (i + 1) * px - 0.2, y + h * 0.09 + bar_h], fill=INK)
    f = _font("bebas", h * 0.2)
    _text(d, x + w / 2, y + h * 0.80, " ".join(data), f, INK, align="center")


def _burst(d, cx, cy, r, text: str, fill, ink, u: float) -> None:
    """A star-shaped price-tag badge with a short word in it (typographic, like a newsstand sticker)."""
    import math
    n = 18
    pts = []
    for i in range(2 * n):
        rr = r if i % 2 == 0 else r * 0.80
        a = math.pi * i / n - math.pi / 2
        pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))
    d.polygon(pts, fill=fill, outline=ink, width=max(2, int(u * 0.5)))
    words = text.split()
    lines = [" ".join(words[: max(1, len(words) // 2)]), " ".join(words[max(1, len(words) // 2):])] if len(words) > 1 else [text]
    lines = [ln for ln in lines if ln]
    room = r * 1.25
    f = min((_fit("anton", ln, room, r * 0.7 / len(lines)) for ln in lines), key=lambda f: f.size)
    lh = f.size * 0.98
    y = cy - lh * len(lines) / 2 + lh * 0.12
    for ln in lines:
        _text(d, cx, y, ln, f, ink, align="center")
        y += lh


def _rotated(layer: Image.Image, draw_fn, size: tuple[int, int], at: tuple[float, float], angle: float) -> None:
    """Draw something on its own small picture, turn it, and lay it on `layer` with its top-left near `at`."""
    tile = Image.new("RGBA", size, (0, 0, 0, 0))
    draw_fn(ImageDraw.Draw(tile))
    tile = tile.rotate(angle, resample=Image.BICUBIC, expand=True)
    layer.alpha_composite(tile, (int(at[0]), int(at[1])))


# -- the looks -----------------------------------------------------------------------------------------------------
def _issue_row(d, W, u, y, t, *, ink=PAPER, stroke=True, left_x=None, right_x=None):
    f = _font("bebas", u * 4.4)
    sw = _stroke(f.size) if stroke else 0
    _text(d, left_x if left_x is not None else u * 4, y, t["issue"], f, ink, sw=sw, key="bebas")
    fp = _font("anton", u * 3.6)
    _text(d, right_x if right_x is not None else W - u * 4, y, t["price"], fp, ink, sw=_stroke(fp.size) if stroke else 0,
          align="right", key="anton")


def _lines_column(d, x, y, col_w, lines, u, *, align="left", fill=PAPER, bar=None, max_y=None, boxed=None, size=6.0):
    """Cover lines stacked in a column. boxed = (fg, bg) draws each on a solid box instead of outlined letters."""
    for i, ln in enumerate(lines):
        f, rows = _wrap("bebas", ln.upper(), int(u * size), col_w, 2, int(u * 4.2))
        lh = f.size * 0.92
        need = len(rows) * (f.size * 1.05 + (u * 1.9 if boxed else 0))
        if max_y is not None and y + need > max_y:              # no room left above the headline: stop here
            break
        for row in rows:
            if boxed:
                bw, bh = _box(d, x if align == "left" else x + col_w, y, row, f, boxed[0], boxed[1], u * 1.1, u * 0.7,
                              align=align)
                y += bh + u * 0.5
            else:
                _text(d, x if align == "left" else x + col_w, y, row, f, fill, sw=_stroke(f.size), align=align)
                y += lh
        if bar and i < len(lines) - 1:
            bx = x if align == "left" else x + col_w - u * 9
            d.rectangle([bx, y + u * 0.9, bx + u * 9, y + u * 1.6], fill=bar)
            y += u * 2.8
        else:
            y += u * 1.6
    return y


def _headline(d, W, H, u, t, c, *, bottom, x=None, width=None, ink=PAPER, kicker_colors=None, stroke=True):
    """Kicker label (on a small box) and the big headline, sitting with its bottom at `bottom`."""
    x = u * 4 if x is None else x
    width = (W - u * 8) if width is None else width
    key = c["head_font"]
    f = _fit(key, t["headline"], width, u * (13 if key != "abril" else 12))
    hx0, hy0, hx1, hy1 = _ink(f, _safe(key, t["headline"]))
    hh = hy1 - hy0
    top = bottom - hh
    fk = _font("bebas", u * 4.2)
    kfg, kbg = kicker_colors or (INK, c["light"])
    kx0, ky0, kx1, ky1 = _ink(fk, t["kicker"])
    kh = ky1 - ky0 + u * 1.2
    _box(d, x, top - kh - u * 1.6, t["kicker"], fk, kfg, kbg, u * 1.0, u * 0.6)
    _text(d, x, top, t["headline"], f, ink, sw=_stroke(f.size) if stroke else 0, key=key)
    return top - kh - u * 1.6


def _masthead(d, W, u, t, c, y, *, max_h, fill=PAPER, stroke=True, track_em=0.0, width=None) -> float:
    key = c["mast_font"]
    text = t["masthead"] if key == "pacifico" else t["masthead"].upper()
    width = width or (W - u * 6)
    f = _fit(key, text, width, max_h, track_em=track_em)
    w, h = _text(d, W / 2, y, text, f, fill, sw=_stroke(f.size) if stroke else 0, track=track_em * f.size,
                 align="center", key=key)
    return y + h


def _draw_classic(back, front, W, H, u, t, c):
    db, df = ImageDraw.Draw(back), ImageDraw.Draw(front)
    _issue_row(df, W, u, u * 2.2, t)
    mast_bottom = _masthead(db, W, u, t, c, u * 7.2, max_h=u * (22 if c["mast_font"] != "pacifico" else 26))
    fs = _font("bebas", u * 4.6)
    _text(df, W - u * 4, mast_bottom + u * 1.6, t["strap"], fs, c["light"], sw=_stroke(fs.size), align="right", key="bebas")
    bc_w, bc_h = u * 19, u * 10.5
    head_top = _headline(df, W, H, u, t, c, bottom=H - bc_h - u * 5.5)
    _lines_column(df, u * 4, mast_bottom + u * 9, W * 0.42, t["lines"], u, bar=c["light"], max_y=head_top - u * 10)
    _barcode(df, W - bc_w - u * 3, H - bc_h - u * 2.4, bc_w, bc_h, t["barcode"], u)


def _draw_tabloid(back, front, W, H, u, t, c):
    df = ImageDraw.Draw(front)
    band = H * 0.2
    df.rectangle([0, 0, W, band], fill=c["accent"])
    _masthead(df, W, u, t, c, band * 0.12, max_h=band * 0.76, stroke=False)
    strip = u * 5.6
    df.rectangle([0, band, W, band + strip], fill=c["light"])
    fs = _font("bebas", u * 4.4)
    _text(df, u * 3, band + strip * 0.22, t["strap"], fs, INK, key="bebas")
    fp = _font("anton", u * 3.6)
    _text(df, W - u * 3, band + strip * 0.24, t["price"], fp, INK, align="right", key="anton")
    if t.get("burst"):
        _burst(df, W - u * 15, band + strip + u * 14, u * 12, t["burst"], c["light"], INK, u)
    bc_w, bc_h = u * 19, u * 10.5
    head_top = _headline(df, W, H, u, t, c, bottom=H - bc_h - u * 5.5, kicker_colors=(PAPER, c["accent"]))
    _lines_column(df, u * 3, band + strip + u * 4, W * 0.5, t["lines"], u, boxed=(PAPER, INK), max_y=head_top - u * 9,
                  size=5.2)
    _barcode(df, W - bc_w - u * 3, H - bc_h - u * 2.4, bc_w, bc_h, t["barcode"], u)
    fi = _font("bebas", u * 4.0)
    _text(df, u * 3, H - u * 6.2, t["issue"], fi, PAPER, sw=_stroke(fi.size), key="bebas")


def _draw_sports(back, front, W, H, u, t, c):
    df = ImageDraw.Draw(front)
    key = c["mast_font"]
    text = t["masthead"].upper()
    big = Image.new("RGBA", (int(W * 1.2), int(u * 30)), (0, 0, 0, 0))
    f = _fit(key, text, W - u * 10, u * 22)
    _text(ImageDraw.Draw(big), big.width / 2, u * 3, text, f, PAPER, sw=_stroke(f.size), align="center", key=key)
    lean = 0.2                                                     # forward lean, like a sports title in motion
    big = big.transform(big.size, Image.AFFINE, (1, lean, -lean * big.height / 2, 0, 1, 0), resample=Image.BICUBIC)
    bb = big.getbbox() or (0, 0, big.width, big.height)
    big = big.crop(bb)
    back.alpha_composite(big, (int((W - big.width) / 2), int(u * 6.4)))
    mast_bottom = u * 6.4 + big.height
    _issue_row(df, W, u, u * 2.0, t)
    fs = _font("bebas", u * 4.6)
    _text(df, u * 4, mast_bottom + u * 1.4, t["strap"], fs, c["light"], sw=_stroke(fs.size), key="bebas")
    # a slanted band across the bottom with the headline in it
    band_top, band_bot = H - u * 27, H - u * 13
    slant = u * 6
    df.polygon([(0, band_top + slant), (W * 0.86, band_top), (W * 0.80, band_bot), (0, band_bot)], fill=c["accent"])
    fk = _font("bebas", u * 4.2)
    _box(df, u * 4, band_top - u * 4.2, t["kicker"], fk, INK, c["light"], u * 1.0, u * 0.6)
    fh = _fit(c["head_font"], t["headline"], W * 0.72, (band_bot - band_top - slant) * 0.72)
    hx0, hy0, hx1, hy1 = _ink(fh, t["headline"])
    _text(df, u * 4, band_top + slant + ((band_bot - band_top - slant) - (hy1 - hy0)) / 2, t["headline"], fh, PAPER,
          key=c["head_font"])
    _lines_column(df, W * 0.55, mast_bottom + u * 8, W * 0.41, t["lines"], u, align="right", bar=c["light"],
                  max_y=band_top - u * 14, size=5.4)
    bc_w, bc_h = u * 19, u * 10.5
    _barcode(df, W - bc_w - u * 3, H - bc_h - u * 1.8, bc_w, bc_h, t["barcode"], u)


def _draw_business(back, front, W, H, u, t, c):
    df = ImageDraw.Draw(front)
    band = H * 0.19
    df.rectangle([0, 0, W, band], fill=PAPER)
    df.rectangle([0, band, W, band + u * 1.1], fill=c["accent"])
    key = c["mast_font"]
    f = _fit(key, t["masthead"].upper(), W - u * 8, band * 0.56)
    _text(df, W / 2, band * 0.10, t["masthead"].upper(), f, INK, align="center", key=key)
    fs = _font("bebas", u * 4.0)
    _text(df, u * 4, band * 0.78, t["strap"], fs, INK, key="bebas")
    fp = _font("anton", u * 3.2)
    _text(df, W - u * 4, band * 0.78, t["issue"] + " · " + t["price"], fp, INK, align="right", key="anton")
    bot = H - u * 21
    df.rectangle([0, bot, W, H], fill=INK)
    df.rectangle([0, bot - u * 1.1, W, bot], fill=c["accent"])
    bc_w, bc_h = u * 17, u * 10
    _headline(df, W, H, u, t, c, bottom=H - u * 4.5, width=W - bc_w - u * 11, kicker_colors=(PAPER, c["accent"]),
              stroke=False)
    _barcode(df, W - bc_w - u * 3, H - bc_h - u * 4.2, bc_w, bc_h, t["barcode"], u)
    _lines_column(df, W * 0.52, band + u * 6, W * 0.44, t["lines"], u, align="right", boxed=(INK, PAPER),
                  max_y=bot - u * 12, size=4.8)


def _draw_travel(back, front, W, H, u, t, c):
    db, df = ImageDraw.Draw(back), ImageDraw.Draw(front)
    mast_bottom = _masthead(db, W, u, t, c, u * 4.0, max_h=u * 20, track_em=0.12)
    fs = _font("bebas", u * 4.6)
    _text(df, W / 2, mast_bottom + u * 1.8, t["strap"], fs, PAPER, sw=_stroke(fs.size), align="center", track=u * 0.5,
          key="bebas")
    fi = _font("bebas", u * 4.0)
    _text(df, W / 2, mast_bottom + u * 7.2, t["issue"] + "  ·  " + t["price"], fi, c["light"], sw=_stroke(fi.size),
          align="center", key="bebas")
    bot = H - u * 23
    df.rectangle([0, bot, W, H], fill=c["accent"])
    bc_w, bc_h = u * 17, u * 10
    _headline(df, W, H, u, t, c, bottom=H - u * 4.5, width=W - bc_w - u * 11, stroke=False)
    _barcode(df, W - bc_w - u * 3, H - bc_h - u * 4.2, bc_w, bc_h, t["barcode"], u)
    _lines_column(df, u * 4, mast_bottom + u * 16, W * 0.42, t["lines"], u, bar=c["light"], max_y=bot - u * 12, size=5.4)


def _draw_pinoy(back, front, W, H, u, t, c):
    df = ImageDraw.Draw(front)
    key = c["mast_font"]
    text = t["masthead"].upper()
    f = _fit(key, text, W * 0.62, u * 17)
    x0, y0, x1, y1 = _ink(f, text)
    pw, ph = int(f.getlength(text) + u * 6), int((y1 - y0) + u * 5)

    def mast(d):
        d.rectangle([0, 0, pw, ph], fill=c["accent"])
        _text(d, u * 3, u * 2.5, text, f, PAPER, key=key)
    _rotated(front, mast, (pw, ph), (u * 1.5, u * 4.5), 5)
    fi = _font("bebas", u * 4.2)
    _text(df, W - u * 3.5, u * 3.0, t["issue"], fi, PAPER, sw=_stroke(fi.size), align="right", key="bebas")
    fp = _font("anton", u * 3.6)
    _text(df, W - u * 3.5, u * 8.2, t["price"], fp, c["light"], sw=_stroke(fp.size), align="right", key="anton")
    fs = _font("bebas", u * 4.4)
    _text(df, u * 4, ph + u * 9.5, t["strap"], fs, PAPER, sw=_stroke(fs.size), key="bebas")
    if t.get("burst"):
        _burst(df, W - u * 14, ph + u * 14, u * 10, t["burst"], c["light"], INK, u)
    bc_w, bc_h = u * 19, u * 10.5
    head_top = _headline(df, W, H, u, t, c, bottom=H - bc_h - u * 5.5, kicker_colors=(PAPER, c["accent"]))
    y = ph + u * 16
    styles = [(INK, c["light"]), (PAPER, INK), (PAPER, c["accent"])]
    for i, ln in enumerate(t["lines"]):
        if y > head_top - u * 10:
            break
        fl, rows = _wrap("bebas", ln.upper(), int(u * 5.2), W * 0.52, 2, int(u * 4.2))
        fg, bg = styles[i % len(styles)]
        lh = fl.size * 1.0
        bw = int(max(fl.getlength(r) for r in rows) + u * 3)
        bh = int(lh * len(rows) + u * 2)

        def one(d, rows=rows, fl=fl, fg=fg, bg=bg, bw=bw, bh=bh, lh=lh):
            d.rectangle([0, 0, bw, bh], fill=bg)
            yy = u * 1.0
            for r in rows:
                _text(d, u * 1.5, yy, r, fl, fg, key="bebas")
                yy += lh
        _rotated(front, one, (bw, bh), (u * 3, y), 2.5 if i % 2 == 0 else -2.5)
        y += bh + u * 3
    _barcode(df, W - bc_w - u * 3, H - bc_h - u * 2.4, bc_w, bc_h, t["barcode"], u)


LOOKS = {"classic": _draw_classic, "tabloid": _draw_tabloid, "sports": _draw_sports, "business": _draw_business,
         "travel": _draw_travel, "pinoy": _draw_pinoy}


def layers(texts: dict, w: int, h: int) -> tuple[Image.Image, Image.Image]:
    """(back, front) see-through RGBA pictures of size w x h. BACK = the masthead the person may stand in front of."""
    c = get(texts["cover"])
    W, H = w * SS, h * SS
    u = W / 100.0
    back = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    front = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    LOOKS[c["look"]](back, front, W, H, u, texts, c)
    return back.resize((w, h), Image.LANCZOS), front.resize((w, h), Image.LANCZOS)


def _fit_alpha(person: Image.Image | None, w: int, h: int) -> Image.Image | None:
    if person is None:
        return None
    return person.convert("L").resize((w, h), Image.BILINEAR) if person.size != (w, h) else person.convert("L")


def overlay(texts: dict, w: int, h: int, person: Image.Image | None = None) -> Image.Image:
    """One RGBA picture with all the words; where the person stands in front of the masthead, the masthead is cut away."""
    back, front = layers(texts, w, h)
    p = _fit_alpha(person, w, h)
    if p is not None:
        a = ImageChops.multiply(back.getchannel("A"), ImageOps.invert(p))
        back.putalpha(a)
    out = back
    out.alpha_composite(front)
    return out


def cover_color(photo: Image.Image, texts: dict, w: int, person: Image.Image | None = None) -> Image.Image:
    """The colour cover: photo fitted to the cover shape (w wide) with the words on top."""
    h = round(w * RATIO)
    base = ImageOps.fit(photo.convert("RGB"), (w, h), Image.LANCZOS, centering=(0.5, 0.4)).convert("RGBA")
    if person is not None:
        person = ImageOps.fit(person.convert("L"), (w, h), Image.BILINEAR, centering=(0.5, 0.4))
    base.alpha_composite(overlay(texts, w, h, person))
    return base.convert("RGB")


def mono(over: Image.Image) -> tuple[Image.Image, Image.Image]:
    """(ink, mask) for the 1-bit printer: dark colours print black, light colours white; mostly see-through = no ink."""
    ink = over.convert("RGB").convert("L").point(lambda v: 255 if v >= 128 else 0)
    mask = over.getchannel("A").point(lambda v: 255 if v >= 120 else 0)
    return ink, mask


def cover_mono(tile: Image.Image, texts: dict, person: Image.Image | None = None) -> Image.Image:
    """The dithered photo tile (1-bit, already the cover size) with the words in pure black and white."""
    w, h = tile.size
    over = overlay(texts, w, h, person)
    ink, mask = mono(over)
    base = tile.convert("L")
    base.paste(ink, (0, 0), mask)
    return base.point(lambda v: 255 if v >= 128 else 0).convert("1")


def thumb_texts(cid: str, custom: dict | None = None) -> dict:
    return pick_texts(cid, custom, random.Random(1), first=True, when=dt.datetime(2026, 1, 1, 12, 0))


def sample_photo() -> Image.Image:
    """A plain stand-in picture (soft background, grey head-and-shoulders shape) for the Admin preview."""
    w, h = 600, 800
    img = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(img)
    for y in range(h):
        v = int(150 + 70 * y / h)
        d.line([(0, y), (w, y)], fill=(v - 20, v - 5, v + 10))
    d.ellipse([w * 0.33, h * 0.16, w * 0.67, h * 0.48], fill=(92, 92, 100))
    d.rounded_rectangle([w * 0.16, h * 0.50, w * 0.84, h * 1.1], radius=int(w * 0.18), fill=(70, 72, 84))
    return img
