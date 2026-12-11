"""RNF receipt generator: Resibo ng Friendship.

Picks a store name, 4-6 items, a total, a "hula" (friendship fortune) and a
closing line from the humor pool (content/humor plus the buyer's own lines)
and renders a 1-bit receipt image for an ESC/POS thermal printer.

The picks fit the situation: how many people are in the photo, the time of
day and the weekday, so the receipt feels like it guessed their friendship.

Two layouts:
  short - compact, fits a thermal roll with little paper (default)
  full  - the approved sample layout (meta rows, totals block, barcode)

Width is in printer dots: 576 = 80 mm paper, 384 = 58 mm paper.

No customer photo is ever written to disk here. render() takes a PIL image
and returns a new image; the caller decides what to do with it.

Usage:
  python3 app/receipt.py --seed 7 --people 3 --out /tmp/short.png --text
  python3 app/receipt.py --seed 7 --layout full --width 384 --out /tmp/f.png
  python3 app/receipt.py --custom data/humor_custom.json --out /tmp/mine.png
"""
from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import math
import random
import re
import sys
import textwrap
from dataclasses import dataclass, field
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

sys.path.insert(0, str(Path(__file__).resolve().parent))
from humor import (HUMOR_DIR, Context, CustomStore, Picker, Pool,  # noqa: E402,F401
                   fill, load_pool)

MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
          "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]

# Fixed labels, taken from the approved sample receipt.
LABEL_NO = "MEMORY ID"
LABEL_DATE = "DATE"
LABEL_CUSTOMER = "CUSTOMER"
LABEL_SUKI = "REGULAR SINCE"
VALUE_SUKI = "TODAY"
PESO = "\u20b1"      # peso sign; DejaVu Sans Mono has it (the receipt is drawn as a picture, so any font glyph prints)
LABEL_HULA = "REMINDER:"
LABEL_FEATURING = "Featuring:"
LABEL_QUOTE = "Little Notes to Keep"
DEFAULT_TOTAL = "PRICELESS"

FONT_DIRS = [
    str(Path(__file__).resolve().parent / "fonts"),      # bundled copy (needed on Windows)
    "/usr/share/fonts/truetype/dejavu",
    "/usr/share/fonts/dejavu",
    "/usr/share/fonts/TTF",
]


# --------------------------------------------------------------------------
# Receipt data
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Item:
    qty: int
    name: str
    cents: int  # unit price in centavos; 0 prints the peso sign and 0.00

    @property
    def line_cents(self) -> int:
        return self.qty * self.cents


@dataclass
class Receipt:
    store: str
    number: int
    when: dt.datetime
    items: list[Item]
    closing: str
    customer: str = "REGULAR"
    hula: str | None = None
    people: int | None = None
    quote: str | None = None
    total_label: str | None = None   # creative total, e.g. PRICELESS

    @property
    def total_cents(self) -> int:
        return sum(i.line_cents for i in self.items)

    @property
    def priced(self) -> bool:
        """True only when some item has a real price; otherwise no peso lines print."""
        return self.total_cents > 0

    @property
    def total_text(self) -> str:
        return money(self.total_cents) if self.priced else (self.total_label or DEFAULT_TOTAL)


# An item that already names how many ("Ka-chika (isa)", "Bestfriend (set of 2)",
# "Two people, one brain cell") prints as 1x, so the quantity never contradicts it.
COUNTED = re.compile(r"\b(isa|isang|iisa|dalawa|tatlo|one|two|three|set of \d+|\d+)\b", re.I)


def item_qty(text: str, rng: random.Random) -> int:
    q = rng.choices([1, 2, 3], [6, 3, 1])[0]      # always drawn, so the random sequence stays the same
    return 1 if COUNTED.search(text) else q


def make_receipt(pool: Pool, rng: random.Random | None = None, number: int = 1,
                 when: dt.datetime | None = None, n_items: int | None = None,
                 customer: str = "REGULAR", people: int | None = None,
                 picker: Picker | None = None, lead_items=(), kind: str | None = None) -> Receipt:
    """Random receipt: 3-5 distinct items unless n_items is given.

    people: how many are in the photo (the touch UI asks "How many of you?").
    Unknown is fine; lines that need it are skipped.
    picker: keeps a memory so the same lines are not printed again too soon.
    lead_items: extra item lines made for this very photo (Smart roast). They are
    printed together with the random items; the receipt stays at n items.
    """
    rng = rng or random.Random()
    when = when or dt.datetime.now()
    picker = picker or Picker()
    ctx = Context(when, people, kind)
    n = n_items if n_items is not None else rng.randint(3, 5)
    if n < 1:
        raise ValueError("n_items must be at least 1")

    lead = [str(t) for t in lead_items][:3]
    n = max(n - len(lead), 1) if lead else n
    chosen = []
    if pool.theme_items and n > 1:  # occasion theme: guarantee up to 2 themed items
        chosen += picker.pick("items", pool.theme_items, ctx, rng, pool.boost,
                              k=min(2, n))
    taken = frozenset(l.text for l in chosen)
    chosen += picker.pick("items", pool.items, ctx, rng, pool.boost,
                          k=n - len(chosen), exclude=taken)
    if not chosen:
        raise ValueError("no items fit this situation")
    rng.shuffle(chosen)
    items = [Item(item_qty(l.text, rng), l.text, l.cents) for l in chosen]
    items += [Item(1, t, 0) for t in lead]
    rng.shuffle(items)

    store = picker.pick("stores", pool.stores, ctx, rng, pool.boost)[0].text
    closing_src = pool.theme_closings or pool.closings
    closing_line = picker.pick("closings", closing_src, ctx, rng, pool.boost)
    if not closing_line:  # theme lines may all be tagged for another situation
        closing_line = picker.pick("closings", pool.closings, ctx, rng,
                                   pool.boost)
    closing = fill(closing_line[0], ctx, rng)
    hula_line = picker.pick("hulas", pool.hulas, ctx, rng, pool.boost)
    hula = fill(hula_line[0], ctx, rng) if hula_line else None
    quote_line = picker.pick("quotes", pool.quotes, ctx, rng, pool.boost)
    quote = fill(quote_line[0], ctx, rng) if quote_line else None
    total_line = picker.pick("totals", pool.totals, ctx, rng, pool.boost)
    total_label = fill(total_line[0], ctx, rng) if total_line else DEFAULT_TOTAL
    picker.save()
    return Receipt(store, number, when, items, closing, customer, hula, people,
                   quote, total_label)


def money(cents: int) -> str:
    return f"{PESO}{cents / 100:,.2f}"


def _price_text(cents: int) -> str:
    return money(cents)


def _date_text(when: dt.datetime) -> str:
    return f"{when.day:02d} {MONTHS[when.month - 1]} {when.year}"


def receipt_text(r: Receipt, cols: int = 34) -> str:
    """Plain-text preview (terminal / tests). Not what the printer gets."""
    rule = "-" * cols
    out = [r.store.upper().center(cols), rule,
           f"No. {r.number:04d}   {_date_text(r.when)} {r.when:%H:%M}".center(cols),
           rule]
    for it in r.items:
        lines = wrap_item(it.name, cols - 4 - 8, cols - 4) or [""]
        for i, ln in enumerate(lines):
            left = (f"{it.qty}x  " if i == 0 else "    ") + ln
            right = _price_text(it.cents) if (i == 0 and r.priced) else ""
            out.append(left.ljust(cols - 8) + right.rjust(8))
    out += [rule, f"TOTAL: {r.total_text}".center(cols), ""]
    if r.hula:
        out += [ln.center(cols)
                for ln in wrap_text(f"{LABEL_HULA} {r.hula}", cols, True)]
        out.append("")
    out += [ln.center(cols) for ln in wrap_text(r.closing, cols, True)]
    if r.quote:
        out.append("")
        out.append(LABEL_QUOTE.center(cols))
        out += [ln.center(cols) for ln in wrap_text(r.quote, cols, True)]
    return "\n".join(out)


# --------------------------------------------------------------------------
# Code128-B (decorative-but-valid barcode, no external dependency)
# --------------------------------------------------------------------------
_C128 = (
    "212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 "
    "221312 231212 112232 122132 122231 113222 123122 123221 223211 221132 "
    "221231 213212 223112 312131 311222 321122 321221 312212 322112 322211 "
    "212123 212321 232121 111323 131123 131321 112313 132113 132311 211313 "
    "231113 231311 112133 112331 132131 113123 113321 133121 313121 211331 "
    "231131 213113 213311 213131 311123 311321 331121 312113 312311 332111 "
    "314111 221411 431111 111224 111422 121124 121421 141122 141221 112214 "
    "112412 122114 122411 142112 142211 241211 221114 413111 241112 134111 "
    "111242 121142 121241 114212 124112 124211 411212 421112 421211 212141 "
    "214121 412121 111143 111341 131141 114113 114311 411113 411311 113141 "
    "114131 311141 411131 211412 211214 211232 2331112"
).split()
_START_B = 104
_STOP = 106


def code128b_modules(data: str) -> str:
    """Return the barcode as a string of '1' (bar) / '0' (space) modules."""
    if not data or any(not 32 <= ord(c) <= 126 for c in data):
        raise ValueError("Code128-B needs printable ASCII")
    values = [ord(c) - 32 for c in data]
    check = (_START_B + sum(i * v for i, v in enumerate(values, 1))) % 103
    symbols = [_START_B, *values, check, _STOP]
    bits, bar = "", True
    for s in symbols:
        for w in _C128[s]:
            bits += ("1" if bar else "0") * int(w)
            bar = not bar
    return bits


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------
FACES = {   # id -> (label, regular, bold, italic); every face has the peso sign
    "dejavu": ("DejaVu Sans Mono", "DejaVuSansMono.ttf",
               "DejaVuSansMono-Bold.ttf", "DejaVuSansMono-Oblique.ttf"),
    "liberation": ("Liberation Mono (typewriter look)", "LiberationMono-Regular.ttf",
                   "LiberationMono-Bold.ttf", "LiberationMono-Italic.ttf"),
}
DEFAULT_FACE = "dejavu"


def _find_fonts(face: str = DEFAULT_FACE) -> tuple[str, str, str]:
    """(regular, bold, italic) paths for a face. An unknown or missing face
    falls back to DejaVu Sans Mono so the booth always prints."""
    for fid in ((face, DEFAULT_FACE) if face in FACES else (DEFAULT_FACE,)):
        _, r, b, i = FACES[fid]
        for d in FONT_DIRS:
            reg, bold, obl = Path(d) / r, Path(d) / b, Path(d) / i
            if reg.is_file() and bold.is_file():
                return str(reg), str(bold), str(obl if obl.is_file() else reg)
    raise FileNotFoundError(
        "DejaVu Sans Mono not found; install fonts-dejavu-core or bundle the "
        "font in the repo (it is free to redistribute).")


def tile_height(photo: Image.Image, w: int) -> int:
    """Height of the printed photo for width w. It follows the real picture shape so
    nothing the customer saw on the review screen (faces, stickers) is cropped away."""
    pw, ph = photo.size
    if pw <= 0 or ph <= 0:
        return (w * 3) // 4
    return max(w // 2, min(round(w * 1.34), round(w * ph / pw)))


@dataclass(frozen=True)
class PhotoTune:
    """Owner's photo controls. The defaults print exactly like before the controls existed."""
    brightness: int = 20       # -50..50 (default tuned on the real printer)
    contrast: int = -10        # -50..50 (extra, on top of the automatic stretch)
    local: int = 100           # 0..100 local contrast (CLAHE); 0 = off
    sharpen: int = 70          # 0..100 (UnsharpMask percent)
    lift: bool = True          # automatically brighten dark photos
    dither: str = "floyd"      # floyd / atkinson / ordered / threshold

    @staticmethod
    def from_settings(s: dict) -> "PhotoTune":
        d = PhotoTune()
        return PhotoTune(brightness=int(s.get("photo_brightness", d.brightness)),
                         contrast=int(s.get("photo_contrast", d.contrast)),
                         local=int(s.get("photo_local", d.local)),
                         sharpen=int(s.get("photo_sharpen", d.sharpen)),
                         lift=bool(s.get("photo_lift", d.lift)),
                         dither=str(s.get("photo_dither", d.dither)))


DITHERS = ("floyd", "atkinson", "ordered", "threshold")


def _bayer8():
    import numpy as np
    m = np.array([[0, 2], [3, 1]])
    for _ in range(2):
        m = np.block([[4 * m, 4 * m + 2], [4 * m + 3, 4 * m + 1]])
    return (m + 0.5) / 64.0


def dither_1bit(g: Image.Image, method: str = "floyd") -> Image.Image:
    """8-bit grey -> 1-bit for the thermal head."""
    if method == "threshold":
        return g.point([0 if i < 128 else 255 for i in range(256)]).convert("1")
    if method == "ordered":
        try:
            import numpy as np
            a = np.asarray(g, dtype=np.float32) / 255.0
            t = _bayer8()
            h, w = a.shape
            tile = np.tile(t, (-(-h // 8), -(-w // 8)))[:h, :w]
            return Image.fromarray(((a > tile) * 255).astype("uint8"), "L").convert("1")
        except ImportError:
            return g.convert("1")
    if method == "atkinson":
        w, h = g.size
        px = list(g.getdata())
        for y in range(h):
            row = y * w
            for x in range(w):
                old = px[row + x]
                new = 255 if old >= 128 else 0
                px[row + x] = new
                err = (old - new) >> 3          # 1/8 of the error to six neighbours (a quarter is dropped: crisper, lighter)
                if not err:
                    continue
                if x + 1 < w:
                    px[row + x + 1] += err
                    if x + 2 < w:
                        px[row + x + 2] += err
                if y + 1 < h:
                    n = row + w + x
                    px[n] += err
                    if x > 0:
                        px[n - 1] += err
                    if x + 1 < w:
                        px[n + 1] += err
                    if y + 2 < h:
                        px[n + w] += err
        out = Image.new("L", (w, h))
        out.putdata(px)
        return out.convert("1")
    return g.convert("1")                      # Floyd-Steinberg (Pillow default)


def prepare_photo(photo: Image.Image, w: int, h: int, tune: PhotoTune | None = None) -> Image.Image:
    """Fit the WHOLE picture into w x h (white bars if the shape differs, never a crop),
    lift dark photos, add a little crispness, then dither to 1-bit for the thermal head."""
    tune = tune or PhotoTune()
    g = ImageOps.pad(photo.convert("L"), (w, h), Image.LANCZOS, color=255)
    g = ImageOps.autocontrast(g, cutoff=1)
    if tune.local > 0:
        try:                                 # local contrast: a dark face against a bright wall keeps its features
            import cv2
            import numpy as np
            clip = 2.5 * tune.local / 100.0
            g = Image.fromarray(cv2.createCLAHE(clipLimit=max(0.1, clip), tileGridSize=(4, 4)).apply(np.array(g)))
        except Exception:                    # noqa: BLE001  (opencv is optional)
            pass
    if tune.lift:
        hist = g.histogram()
        mean = sum(i * c for i, c in enumerate(hist)) / max(1, sum(hist))
        if 8 < mean < 125:                   # dark picture: thermal paper prints it as a black blob
            gamma = max(0.4, min(1.0, math.log(125 / 255) / math.log(mean / 255)))
            g = g.point([round(255 * (i / 255) ** gamma) for i in range(256)])
    if tune.brightness or tune.contrast:
        k = 1 + tune.contrast / 50.0
        off = tune.brightness * 2.55
        g = g.point([max(0, min(255, round((i - 128) * k + 128 + off))) for i in range(256)])
    if tune.sharpen > 0:
        g = g.filter(ImageFilter.UnsharpMask(radius=1.2, percent=tune.sharpen, threshold=2))
    return dither_1bit(g, tune.dither if tune.dither in DITHERS else "floyd")


def wrap_text(text: str, cols: int, balance: bool = False) -> list[str]:
    """Word-wrap for the receipt. Never splits on hyphens ('pang-isang' stays
    whole). balance=True evens out the lines so no one-word orphan is left."""
    kw = dict(break_on_hyphens=False)
    lines = textwrap.wrap(text, cols, **kw)
    if balance and len(lines) > 1:
        for w in range(max(1, -(-len(text) // len(lines))), cols):
            tight = textwrap.wrap(text, w, **kw)
            if len(tight) == len(lines):
                return tight
    return lines


def wrap_item(text: str, first_w: int, rest_w: int) -> list[str]:
    """Item description wrap: the first line leaves room for the price, the next
    lines use the full width, so a long joke still fits in 3 lines."""
    kw = dict(break_on_hyphens=False)
    first = textwrap.wrap(text, max(1, first_w), **kw)
    if not first:
        return []
    rest = text[len(first[0]):].strip() if text.startswith(first[0]) else ""
    return [first[0]] + (textwrap.wrap(rest, max(1, rest_w), **kw) if rest else [])


@dataclass
class Brand:
    """Per-buyer branding printed on every receipt (all parts optional)."""
    logo: Image.Image | None = None   # any mode; gets dithered to 1-bit
    promo_text: str = ""
    promo_url: str = ""               # printed as a QR code


FONT_FACTORS = {"small": 0.85, "normal": 1.0, "large": 1.2}


@dataclass
class Look:
    """How the receipt is drawn (owner settings). Defaults = the original compact look."""
    margin: int | None = None         # blank dots left and right; None = automatic
    font: str = "normal"              # small / normal / large
    face: str = DEFAULT_FACE          # see FACES
    pct: int = 100                    # fine size, 70..150 percent on top of `font`
    cut_line: bool = True             # sticker sheets: dotted cut line around each sticker
    title_font: str = "mono"          # business name / event title: "mono" (receipt font) or a script font id (decor.TITLE_FONTS)
    photo_scale: float = 0.62         # photo width as a share of the space between the margins
    one_line_items: bool = False      # shrink or cut an item name so name + price fit on one line
    tune: PhotoTune = field(default_factory=PhotoTune)

    @staticmethod
    def from_settings(s: dict) -> "Look":
        sizes = {"small": 0.62, "medium": 0.8, "large": 1.0}
        return Look(margin=s.get("receipt_margin"), font=s.get("receipt_font", "normal"),
                    face=s.get("receipt_face", DEFAULT_FACE), pct=int(s.get("receipt_scale", 100)),
                    title_font=str(s.get("title_font", "mono")),
                    cut_line=bool(s.get("sticker_cut_line", True)),
                    photo_scale=sizes.get(s.get("photo_size", "small"), 0.62),
                    one_line_items=bool(s.get("item_one_line", False)),
                    tune=PhotoTune.from_settings(s))


class _Page:
    """Top-to-bottom 1-bit canvas with a y cursor. Cropped in finish()."""

    def __init__(self, width: int, look: Look | None = None):
        look = look or Look()
        self.look = look
        self.w = width
        self.pad = look.margin if look.margin is not None else (24 if width >= 576 else 16)
        self.pad = max(8, min(self.pad, width // 4))
        self.avail = width - 2 * self.pad
        base = 26 if width >= 576 else 22
        size = max(12, round(base * FONT_FACTORS.get(look.font, 1.0) * look.pct / 100))
        self._size = size
        reg, bold, obl = _find_fonts(look.face)
        self._reg = reg
        self.f = ImageFont.truetype(reg, size)
        self.fi = ImageFont.truetype(obl, size)
        self.fb = ImageFont.truetype(bold, size)
        self.fh = ImageFont.truetype(bold, int(size * 1.5))   # store name
        self.ft = ImageFont.truetype(bold, int(size * 1.7))   # total
        self.img = Image.new("1", (width, 4000), 1)
        self.d = ImageDraw.Draw(self.img)
        self.d.fontmode = "1"  # no anti-aliasing: pure black/white dots
        self.y = self.pad
        self.slots: list[tuple] = []   # (x, y, w, h, photo index, "pad"|"fit") for the colour copy

    def cols(self, font: ImageFont.FreeTypeFont) -> int:
        return max(1, int(self.avail // font.getlength("M")))

    def lh(self, font: ImageFont.FreeTypeFont) -> int:
        a, b = font.getmetrics()
        return int((a + b) * 1.02)

    def gap(self, px: int) -> None:
        self.y += px

    def center(self, text: str, font) -> None:
        for line in wrap_text(text, self.cols(font), balance=True) or [""]:
            x = (self.w - font.getlength(line)) / 2
            self.d.text((x, self.y), line, font=font, fill=0)
            self.y += self.lh(font)

    def title(self, text: str, font, scale: float = 1.0) -> None:
        """The big name line. In the owner's script/handwriting font when one is chosen, otherwise the receipt font."""
        if self.look.title_font != "mono":
            import decor
            img = decor.script(text, self.look.title_font, self.avail, int(self._size * 2.3 * scale))
            if img is not None:
                self.img.paste(img, ((self.w - img.width) // 2, self.y))
                self.y += img.height + 2
                return
        self.center(text, font)

    def left_right(self, left: str, right: str, font) -> None:
        self.d.text((self.pad, self.y), left, font=font, fill=0)
        x = self.w - self.pad - font.getlength(right)
        self.d.text((x, self.y), right, font=font, fill=0)
        self.y += self.lh(font)

    def rule(self) -> None:
        cw = self.f.getlength("M")
        n = int(self.avail // cw)
        x0 = (self.w - n * cw) / 2
        self.d.text((x0, self.y), "-" * n, font=self.f, fill=0)
        self.y += self.lh(self.f)

    def _one_line_item(self, it: Item, show_price: bool = True) -> None:
        """qty, name and price on a single line when it fits at the normal size. Otherwise it is wrapped
        on 2-3 lines at the SAME size (all items look alike; a joke never loses its punchline)."""
        cw = self.f.getlength("M")
        price = _price_text(it.cents) if show_price else ""
        price_px = self.f.getlength(price) if show_price else 0
        x_name = self.pad + 4 * cw
        room = self.w - self.pad - price_px - 0.8 * cw - x_name
        name, font = it.name, self.f                       # one size for every item: never shrink, wrap instead
        if font.getlength(name) > room:
            return self._wrapped_item(it, show_price)
        qty = f"{it.qty}x"
        self.d.text((self.pad, self.y), qty, font=self.f, fill=0)
        dy = (self.f.getmetrics()[0] - font.getmetrics()[0])        # keep baselines level
        self.d.text((x_name, self.y + dy), name, font=font, fill=0)
        if show_price:
            self.d.text((self.w - self.pad - price_px, self.y), price, font=self.f, fill=0)
        self.y += self.lh(self.f)

    def item_row(self, it: Item, show_price: bool = True) -> None:
        if self.look.one_line_items:
            return self._one_line_item(it, show_price)
        self._wrapped_item(it, show_price)

    def _wrapped_item(self, it: Item, show_price: bool = True) -> None:
        cols, price_w = self.cols(self.f), (7 if show_price else 0)
        name_w = max(8, cols - 4 - price_w - 1)
        lines = wrap_item(it.name, name_w, cols - 4) or [""]
        cw = self.f.getlength("M")
        for i, line in enumerate(lines):
            qty = f"{it.qty}x" if i == 0 else ""
            self.d.text((self.pad, self.y), qty, font=self.f, fill=0)
            self.d.text((self.pad + 4 * cw, self.y), line, font=self.f, fill=0)
            if i == 0 and show_price:
                price = _price_text(it.cents)
                x = self.w - self.pad - self.f.getlength(price)
                self.d.text((x, self.y), price, font=self.f, fill=0)
            self.y += self.lh(self.f)

    def photo(self, photo: Image.Image, w: int) -> None:
        h = tile_height(photo, w)
        tile = prepare_photo(photo, w, h, self.look.tune)
        x = (self.w - w) // 2
        self.img.paste(tile, (x, self.y))
        self.slots.append((x, self.y, w, h, 0, "pad"))
        self.d.rectangle([x - 2, self.y - 2, x + w + 1, self.y + h + 1],
                         outline=0, width=2)
        self.y += h + 6

    def barcode(self, data: str, caption: str) -> None:
        bits = code128b_modules(data)
        px = max(1, min(3, self.w // (len(bits) + 22)))
        x0 = (self.w - len(bits) * px) // 2
        bar_h = 56
        for i, b in enumerate(bits):
            if b == "1":
                self.d.rectangle([x0 + i * px, self.y,
                                  x0 + (i + 1) * px - 1, self.y + bar_h - 1],
                                 fill=0)
        self.y += bar_h + 4
        self.center(caption, self.f)

    def logo(self, logo: Image.Image) -> None:
        maxw = min(self.avail, 360 if self.w >= 576 else 280)
        g = logo.convert("L")
        scale = min(maxw / g.width, 140 / g.height, 1.0)
        g = g.resize((max(1, int(g.width * scale)), max(1, int(g.height * scale))),
                     Image.LANCZOS)
        g = ImageOps.autocontrast(g)
        tile = g.convert("1", dither=Image.FLOYDSTEINBERG)
        self.img.paste(tile, ((self.w - tile.width) // 2, self.y))
        self.y += tile.height + 8

    def promo(self, text: str, url: str) -> None:
        if url:
            from qr import qr_image
            max_px = min(self.avail, 232 if self.w >= 576 else 200)
            try:
                code = qr_image(url, scale=4, border=2, ecc="M", max_px=max_px)
            except ValueError:
                code = qr_image(url, scale=3, border=2, ecc="L", max_px=max_px)
            self.img.paste(code, ((self.w - code.width) // 2, self.y))
            self.y += code.height + 4
        if text:
            self.center(text, self.fb)

    def finish(self) -> Image.Image:
        return self.img.crop((0, 0, self.w, self.y + self.pad))


def render(r: Receipt, photo: Image.Image, layout: str = "short",
           width: int = 576, brand: Brand | None = None,
           photo_scale: float | None = None, look: Look | None = None,
           companion: str | None = None, slots: list | None = None) -> Image.Image:
    """Render a receipt to a 1-bit PIL image `width` dots wide.
    If `slots` is a list it is filled with where the photo went (see _Page.slots)."""
    if layout not in ("short", "full"):
        raise ValueError("layout must be 'short' or 'full'")
    legacy = look is None and photo_scale is None
    if look is None:
        look = Look(photo_scale=0.62 if photo_scale is None else photo_scale)
    elif photo_scale is not None:
        look = dataclasses.replace(look, photo_scale=photo_scale)
    p = _Page(width, look)
    full = layout == "full"

    if brand and brand.logo is not None:
        p.logo(brand.logo)
    name = r.store.upper()
    starred = f"* {name} *"
    if p.look.title_font != "mono":
        p.title(r.store, p.fh)          # script fonts read best in normal capitals, no stars
    else:
        p.center(starred if len(starred) <= p.cols(p.fh) else name, p.fh)
    if full:
        p.gap(4)
        p.rule()
        p.left_right(LABEL_NO, f"{r.number:04d}", p.f)
        p.left_right(LABEL_DATE, f"{_date_text(r.when)}  {r.when:%H:%M}", p.f)
        p.left_right(LABEL_CUSTOMER, r.customer.upper(), p.f)
        p.left_right(LABEL_SUKI, VALUE_SUKI, p.f)
    else:
        when = f"{_date_text(r.when)} {r.when:%H:%M}"
        meta = f"No. {r.number:04d}   {when}"
        if len(meta) <= p.cols(p.f):
            p.center(meta, p.f)
        else:  # narrow paper: two tidy lines instead of an orphan time
            p.center(f"No. {r.number:04d}", p.f)
            p.center(when, p.f)
    p.rule()

    photo_w = p.avail if (full and legacy) else (int(p.avail * min(1.0, max(0.3, look.photo_scale))) // 8) * 8
    p.gap(6)
    p.photo(photo, photo_w)
    if companion:
        p.center(f"{LABEL_FEATURING} {companion}", p.fi)
    p.rule()

    if full and r.priced:
        p.left_right("QTY  ITEM", "AMOUNT", p.fb)
    for it in r.items:
        p.item_row(it, r.priced)
    p.rule()

    total = r.total_cents
    if full and r.priced:
        p.left_right("SUBTOTAL", money(total), p.f)
        p.gap(6)
    p.center(f"TOTAL:  {r.total_text}" if r.priced else r.total_text, p.ft)
    p.gap(6)
    if full:
        p.rule()
    if r.hula:
        p.center(f"{LABEL_HULA} {r.hula}", p.fi)
        p.gap(6)
        if full:
            p.rule()
    p.center(r.closing, p.fb)
    if r.quote:
        p.gap(6)
        p.center(LABEL_QUOTE, p.fb)
        p.center(r.quote, p.fi)
    if brand and (brand.promo_url or brand.promo_text):
        p.gap(8)
        p.rule()
        p.promo(brand.promo_text, brand.promo_url)
    if full:
        p.gap(8)
        stamp = f"{r.number:04d}{r.when:%d%m%Y}"
        p.barcode(stamp, f"{r.number:04d} {r.when:%d%m} {r.when:%Y}")
    if slots is not None:
        slots.extend(p.slots)
    return p.finish()


# --------------------------------------------------------------------------
# Demo photo (synthetic, for tests and demos only; never a real customer)
# --------------------------------------------------------------------------
def demo_photo(w: int = 640, h: int = 480) -> Image.Image:
    img = Image.new("L", (w, h))
    px = img.load()
    for y in range(h):
        for x in range(w):
            px[x, y] = int(90 + 120 * (x / w) * 0.6 + 60 * (y / h))
    d = ImageDraw.Draw(img)
    for cx, shade in ((w * 0.36, 175), (w * 0.64, 235)):
        r = h * 0.26
        d.ellipse([cx - r, h * 0.2, cx + r, h * 0.2 + 2 * r], fill=shade)
        d.pieslice([cx - r, h * 0.16, cx + r, h * 0.16 + 2 * r], 180, 360, fill=40)
        for ex in (-0.35, 0.35):
            d.ellipse([cx + ex * r - 7, h * 0.42, cx + ex * r + 7, h * 0.42 + 14],
                      fill=20)
        d.arc([cx - r * 0.45, h * 0.46, cx + r * 0.45, h * 0.46 + r * 0.6],
              20, 160, fill=30, width=5)
    d.rounded_rectangle([w * 0.12, h * 0.72, w * 0.88, h + 40], 30, fill=110)
    return img


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):      # the peso sign must not crash a non-UTF-8 console
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="RNF receipt generator")
    ap.add_argument("--layout", choices=("short", "full"), default="short")
    ap.add_argument("--width", type=int, default=576,
                    help="dots: 576 = 80 mm paper, 384 = 58 mm paper")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--number", type=int, default=1, help="receipt number")
    ap.add_argument("--people", type=int, default=None,
                    help="how many are in the photo (1, 2, 3, 4+); omit if unknown")
    ap.add_argument("--when", type=dt.datetime.fromisoformat, default=None,
                    help='fake the clock, e.g. "2026-12-12 21:00" (for demos/tests)')
    ap.add_argument("--custom", type=Path, default=None,
                    help="buyer's humor file (data/humor_custom.json)")
    ap.add_argument("--history", type=Path, default=None,
                    help="file that remembers recent picks (no quick repeats)")
    ap.add_argument("--theme", default=None,
                    help="birthday, kasal, debut, barkada, graduation")
    ap.add_argument("--photo", type=Path, default=None,
                    help="photo file; omitted = synthetic demo photo")
    ap.add_argument("--out", type=Path, default=None, help="PNG output path")
    ap.add_argument("--text", action="store_true", help="print text preview")
    a = ap.parse_args(argv)

    custom = CustomStore(a.custom) if a.custom else None
    pool = load_pool(theme=a.theme, custom=custom)
    r = make_receipt(pool, random.Random(a.seed), number=a.number,
                     people=a.people, picker=Picker(a.history), when=a.when)
    if a.text:
        print(receipt_text(r))
    if a.out:
        photo = Image.open(a.photo) if a.photo else demo_photo()
        img = render(r, photo, a.layout, a.width)
        img.save(a.out)
        print(f"{a.out}: {img.width}x{img.height}px "
              f"({img.height / 8:.0f} mm at 203 dpi)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
