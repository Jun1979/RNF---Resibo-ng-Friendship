"""RNF receipt generator: Resibo ng Friendship.

Picks a store name, 4-6 items, a total and a closing line from content/humor
and renders a 1-bit receipt image for an ESC/POS thermal printer.

Two layouts:
  short - compact, fits a thermal roll with little paper (default)
  full  - the approved sample layout (meta rows, totals block, barcode)

Width is in printer dots: 576 = 80 mm paper, 384 = 58 mm paper.

No customer photo is ever written to disk here. render() takes a PIL image
and returns a new image; the caller decides what to do with it.

Usage:
  python3 app/receipt.py --seed 7 --layout short --out /tmp/short.png
  python3 app/receipt.py --seed 7 --layout full --width 384 --text
"""
from __future__ import annotations

import argparse
import datetime as dt
import random
import re
import textwrap
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

HUMOR_DIR = Path(__file__).resolve().parent.parent / "content" / "humor"
MONTHS = ["ENE", "FEB", "MAR", "ABR", "MAY", "HUN",
          "HUL", "AGO", "SET", "OKT", "NOB", "DIS"]

# Fixed labels, taken from the approved sample receipt.
LABEL_NO = "RESIBO NO."
LABEL_DATE = "PETSA"
LABEL_CUSTOMER = "CUSTOMER"
LABEL_SUKI = "SUKI SINCE"
VALUE_SUKI = "NGAYON LANG"
LABEL_FREE = "LIBRE"
NOTE_PAYMENT = "(Bayad: pagkakaibigan)"

FONT_DIRS = [
    "/usr/share/fonts/truetype/dejavu",
    "/usr/share/fonts/dejavu",
    "/usr/share/fonts/TTF",
]


# --------------------------------------------------------------------------
# Humor pool
# --------------------------------------------------------------------------
_QTY_PREFIX = re.compile(r"^\d+\s*x\s+", re.IGNORECASE)


@dataclass(frozen=True)
class Item:
    qty: int
    name: str
    cents: int  # unit price in centavos; 0 = LIBRE

    @property
    def line_cents(self) -> int:
        return self.qty * self.cents


@dataclass
class Pool:
    store_names: list[str]
    items: list[tuple[str, int]]
    closings: list[str]
    theme: str | None = None
    theme_items: list[tuple[str, int]] = field(default_factory=list)
    theme_closings: list[str] = field(default_factory=list)


def _read_lines(path: Path):
    for n, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        s = raw.strip()
        if s and not s.startswith("#"):
            yield n, s


def parse_item(path: Path, n: int, line: str) -> tuple[str, int]:
    """'Ganda|0' -> ('Ganda', 0). A leading '1x ' in the name is dropped."""
    name, _, price = line.rpartition("|")
    name = _QTY_PREFIX.sub("", name.strip())
    try:
        cents = int((Decimal(price.strip().replace(",", "")) * 100)
                    .to_integral_value())
    except InvalidOperation:
        raise ValueError(f"{path}:{n}: bad price in {line!r}") from None
    if not name or cents < 0:
        raise ValueError(f"{path}:{n}: bad item {line!r}")
    return name, cents


def load_pool(humor_dir: Path = HUMOR_DIR, theme: str | None = None) -> Pool:
    humor_dir = Path(humor_dir)
    stores = [s for _, s in _read_lines(humor_dir / "store_names.txt")]
    closings = [s for _, s in _read_lines(humor_dir / "closing.txt")]
    path = humor_dir / "items.txt"
    items = [parse_item(path, n, s) for n, s in _read_lines(path)]
    if not (stores and closings and len(items) >= 6):
        raise ValueError("humor pool too small (need stores, closings, 6+ items)")

    pool = Pool(stores, items, closings)
    if theme:
        tpath = humor_dir / "themes" / f"{theme}.txt"
        if not tpath.is_file():
            have = sorted(p.stem for p in (humor_dir / "themes").glob("*.txt"))
            raise ValueError(f"unknown theme {theme!r}; available: {have}")
        pool.theme = theme
        for n, s in _read_lines(tpath):
            if "|" in s:
                pool.theme_items.append(parse_item(tpath, n, s))
            else:
                pool.theme_closings.append(s)
    return pool


# --------------------------------------------------------------------------
# Receipt data
# --------------------------------------------------------------------------
@dataclass
class Receipt:
    store: str
    number: int
    when: dt.datetime
    items: list[Item]
    closing: str
    customer: str = "SUKI"

    @property
    def total_cents(self) -> int:
        return sum(i.line_cents for i in self.items)


def make_receipt(pool: Pool, rng: random.Random | None = None, number: int = 1,
                 when: dt.datetime | None = None, n_items: int | None = None,
                 customer: str = "SUKI") -> Receipt:
    """Random receipt: 4-6 distinct items unless n_items is given."""
    rng = rng or random.Random()
    when = when or dt.datetime.now()
    n = n_items if n_items is not None else rng.randint(4, 6)
    if not 1 <= n <= len(pool.items):
        raise ValueError("n_items out of range for this pool")

    picked: list[tuple[str, int]] = []
    if pool.theme_items:  # occasion theme: guarantee up to 2 themed items
        picked += rng.sample(pool.theme_items, min(2, len(pool.theme_items), n))
    names = {p[0] for p in picked}
    rest = [i for i in pool.items if i[0] not in names]
    picked += rng.sample(rest, n - len(picked))
    rng.shuffle(picked)

    items = [Item(rng.choices([1, 2, 3], [6, 3, 1])[0], name, cents)
             for name, cents in picked]
    closing = rng.choice(pool.theme_closings or pool.closings)
    return Receipt(rng.choice(pool.store_names), number, when, items, closing,
                   customer)


def money(cents: int) -> str:
    return f"P{cents / 100:,.2f}"


def _price_text(cents: int) -> str:
    return LABEL_FREE if cents == 0 else money(cents)


def _date_text(when: dt.datetime) -> str:
    return f"{when.day:02d} {MONTHS[when.month - 1]} {when.year}"


def receipt_text(r: Receipt, cols: int = 34) -> str:
    """Plain-text preview (terminal / tests). Not what the printer gets."""
    rule = "-" * cols
    out = [r.store.upper().center(cols), rule,
           f"{LABEL_NO:<12}{r.number:04d}".ljust(cols),
           f"{_date_text(r.when)}  {r.when:%H:%M}".center(cols), rule]
    for it in r.items:
        lines = wrap_text(it.name, cols - 4 - 8) or [""]
        for i, ln in enumerate(lines):
            left = (f"{it.qty}x  " if i == 0 else "    ") + ln
            right = _price_text(it.cents) if i == 0 else ""
            out.append(left.ljust(cols - 8) + right.rjust(8))
    out += [rule, f"TOTAL: {money(r.total_cents)}".center(cols), rule]
    out += [ln.center(cols) for ln in wrap_text(r.closing, cols, True)]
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
def _find_fonts() -> tuple[str, str]:
    for d in FONT_DIRS:
        reg, bold = Path(d) / "DejaVuSansMono.ttf", Path(d) / "DejaVuSansMono-Bold.ttf"
        if reg.is_file() and bold.is_file():
            return str(reg), str(bold)
    raise FileNotFoundError(
        "DejaVu Sans Mono not found; install fonts-dejavu-core or bundle the "
        "font in the repo (it is free to redistribute).")


def prepare_photo(photo: Image.Image, w: int, h: int) -> Image.Image:
    """Center-crop to w x h, boost contrast, Floyd-Steinberg dither to 1-bit."""
    g = ImageOps.fit(photo.convert("L"), (w, h), Image.LANCZOS)
    return ImageOps.autocontrast(g, cutoff=1).convert("1")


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


class _Page:
    """Top-to-bottom 1-bit canvas with a y cursor. Cropped in finish()."""

    def __init__(self, width: int):
        self.w = width
        self.pad = 24 if width >= 576 else 16
        self.avail = width - 2 * self.pad
        size = 26 if width >= 576 else 22
        reg, bold = _find_fonts()
        self.f = ImageFont.truetype(reg, size)
        self.fb = ImageFont.truetype(bold, size)
        self.fh = ImageFont.truetype(bold, int(size * 1.5))   # store name
        self.ft = ImageFont.truetype(bold, int(size * 1.7))   # total
        self.img = Image.new("1", (width, 4000), 1)
        self.d = ImageDraw.Draw(self.img)
        self.d.fontmode = "1"  # no anti-aliasing: pure black/white dots
        self.y = self.pad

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

    def item_row(self, it: Item) -> None:
        cols, price_w = self.cols(self.f), 7
        name_w = max(8, cols - 4 - price_w - 1)
        lines = wrap_text(it.name, name_w) or [""]
        cw = self.f.getlength("M")
        for i, line in enumerate(lines):
            qty = f"{it.qty}x" if i == 0 else ""
            self.d.text((self.pad, self.y), qty, font=self.f, fill=0)
            self.d.text((self.pad + 4 * cw, self.y), line, font=self.f, fill=0)
            if i == 0:
                price = _price_text(it.cents)
                x = self.w - self.pad - self.f.getlength(price)
                self.d.text((x, self.y), price, font=self.f, fill=0)
            self.y += self.lh(self.f)

    def photo(self, photo: Image.Image, w: int) -> None:
        h = (w * 3) // 4
        tile = prepare_photo(photo, w, h)
        x = (self.w - w) // 2
        self.img.paste(tile, (x, self.y))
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

    def finish(self) -> Image.Image:
        return self.img.crop((0, 0, self.w, self.y + self.pad))


def render(r: Receipt, photo: Image.Image, layout: str = "short",
           width: int = 576) -> Image.Image:
    """Render a receipt to a 1-bit PIL image `width` dots wide."""
    if layout not in ("short", "full"):
        raise ValueError("layout must be 'short' or 'full'")
    p = _Page(width)
    full = layout == "full"

    name = r.store.upper()
    starred = f"* {name} *"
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

    photo_w = p.avail if full else (int(p.avail * 0.62) // 8) * 8
    p.gap(6)
    p.photo(photo, photo_w)
    p.rule()

    if full:
        p.left_right("QTY  ITEM", "HALAGA", p.fb)
    for it in r.items:
        p.item_row(it)
    p.rule()

    total = r.total_cents
    if full:
        p.left_right("SUBTOTAL", money(total), p.f)
        p.left_right("DISKUWENTO (BFF)", f"-{money(0)}", p.f)
        p.left_right("UTANG", money(0), p.fb)
        p.gap(6)
    p.center(f"TOTAL:  {money(total)}", p.ft)
    if full:
        p.center(NOTE_PAYMENT, p.f)
    p.gap(4)
    if full:
        p.rule()
    p.center(r.closing, p.fb)
    if full:
        p.gap(8)
        stamp = f"{r.number:04d}{r.when:%d%m%Y}"
        p.barcode(stamp, f"{r.number:04d} {r.when:%d%m} {r.when:%Y}")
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
    ap = argparse.ArgumentParser(description="RNF receipt generator")
    ap.add_argument("--layout", choices=("short", "full"), default="short")
    ap.add_argument("--width", type=int, default=576,
                    help="dots: 576 = 80 mm paper, 384 = 58 mm paper")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--number", type=int, default=1, help="receipt number")
    ap.add_argument("--theme", default=None,
                    help="birthday, kasal, debut, barkada, graduation")
    ap.add_argument("--photo", type=Path, default=None,
                    help="photo file; omitted = synthetic demo photo")
    ap.add_argument("--out", type=Path, default=None, help="PNG output path")
    ap.add_argument("--text", action="store_true", help="print text preview")
    a = ap.parse_args(argv)

    pool = load_pool(theme=a.theme)
    r = make_receipt(pool, random.Random(a.seed), number=a.number)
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
