"""Small dependency-free QR code encoder (byte mode, versions 1-10, ECC L/M).

Used for the Wi-Fi join QR, the photo-copy link QR and the buyer's promo QR.
Verified by decoding the output with OpenCV's QR detector (see test_qr.py).

    from qr import make_qr, qr_image
    img = qr_image("https://example.com", scale=4)     # PIL "1" image
"""
from __future__ import annotations

from PIL import Image

# ECC level -> (format bits, {version: (ecc per block, blocks1, data1, blocks2, data2)})
_ECC_BITS = {"L": 1, "M": 0}
_TABLE = {
    "L": {1: (7, 1, 19, 0, 0), 2: (10, 1, 34, 0, 0), 3: (15, 1, 55, 0, 0),
          4: (20, 1, 80, 0, 0), 5: (26, 1, 108, 0, 0), 6: (18, 2, 68, 0, 0),
          7: (20, 2, 78, 0, 0), 8: (24, 2, 97, 0, 0), 9: (30, 2, 116, 0, 0),
          10: (18, 2, 68, 2, 69)},
    "M": {1: (10, 1, 16, 0, 0), 2: (16, 1, 28, 0, 0), 3: (26, 1, 44, 0, 0),
          4: (18, 2, 32, 0, 0), 5: (24, 2, 43, 0, 0), 6: (16, 4, 27, 0, 0),
          7: (18, 4, 31, 0, 0), 8: (22, 2, 38, 2, 39), 9: (22, 3, 36, 2, 37),
          10: (26, 4, 43, 1, 44)},
}
_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30], 6: [6, 34],
          7: [6, 22, 38], 8: [6, 24, 42], 9: [6, 26, 46], 10: [6, 28, 50]}
MAX_VERSION = 10


def _total_codewords(version: int) -> int:
    size = 17 + 4 * version
    n = size * size
    n -= 3 * 64 + 2 * 15 + 1 + 2 * (size - 16)          # finders, format, dark, timing
    na = len(_ALIGN[version])
    if na:
        n -= (na * na - 3) * 25 - (na - 2) * 2 * 5      # alignment minus timing overlap
    if version >= 7:
        n -= 36
    return n // 8


def capacity(version: int, ecc: str = "M") -> int:
    """Max bytes that fit in this version (byte mode)."""
    ecc_cw, b1, d1, b2, d2 = _TABLE[ecc][version]
    data_cw = b1 * d1 + b2 * d2
    header = 4 + (8 if version < 10 else 16)
    return (data_cw * 8 - header) // 8


# ---- Reed-Solomon over GF(256) --------------------------------------------
def _gf_mul(x: int, y: int) -> int:
    z = 0
    for i in range(7, -1, -1):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree: int) -> list[int]:
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(len(result)):
            result[j] = _gf_mul(result[j], root)
            if j + 1 < len(result):
                result[j] ^= result[j + 1]
        root = _gf_mul(root, 2)
    return result


def _rs_remainder(data: list[int], divisor: list[int]) -> list[int]:
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _gf_mul(coef, factor)
    return result


# ---- encoding --------------------------------------------------------------
def _pick_version(n_bytes: int, ecc: str, min_version: int) -> int:
    for v in range(max(1, min_version), MAX_VERSION + 1):
        if n_bytes <= capacity(v, ecc):
            return v
    raise ValueError(f"text too long for a QR code ({n_bytes} bytes; "
                     f"max {capacity(MAX_VERSION, ecc)})")


def _codewords(data: bytes, version: int, ecc: str) -> list[int]:
    ecc_cw, b1, d1, b2, d2 = _TABLE[ecc][version]
    data_cw = b1 * d1 + b2 * d2
    bits = "0100" + format(len(data), "08b" if version < 10 else "016b")
    bits += "".join(format(b, "08b") for b in data)
    bits += "0" * min(4, data_cw * 8 - len(bits))
    bits += "0" * (-len(bits) % 8)
    cw = [int(bits[i:i + 8], 2) for i in range(0, len(bits), 8)]
    pad = (0xEC, 0x11)
    while len(cw) < data_cw:
        cw.append(pad[(len(cw) - len(bits) // 8) % 2])
    blocks, pos, divisor = [], 0, _rs_divisor(ecc_cw)
    for count, size in ((b1, d1), (b2, d2)):
        for _ in range(count):
            blk = cw[pos:pos + size]
            pos += size
            blocks.append((blk, _rs_remainder(blk, divisor)))
    out = []
    for i in range(max(d1, d2)):
        out += [blk[i] for blk, _ in blocks if i < len(blk)]
    for i in range(ecc_cw):
        out += [ec[i] for _, ec in blocks]
    return out


# ---- matrix ---------------------------------------------------------------
class _Grid:
    def __init__(self, version: int):
        self.v = version
        self.n = 17 + 4 * version
        self.m = [[False] * self.n for _ in range(self.n)]
        self.fn = [[False] * self.n for _ in range(self.n)]

    def put(self, x: int, y: int, dark: bool) -> None:
        self.m[y][x] = dark
        self.fn[y][x] = True

    def draw_function_patterns(self) -> None:
        n = self.n
        for i in range(n):
            self.put(6, i, i % 2 == 0)
            self.put(i, 6, i % 2 == 0)
        for cx, cy in ((3, 3), (n - 4, 3), (3, n - 4)):
            for dy in range(-4, 5):
                for dx in range(-4, 5):
                    x, y = cx + dx, cy + dy
                    if 0 <= x < n and 0 <= y < n:
                        self.put(x, y, max(abs(dx), abs(dy)) not in (2, 4))
        pos = _ALIGN[self.v]
        for i, cx in enumerate(pos):
            for j, cy in enumerate(pos):
                if (i == 0 and j == 0) or (i == 0 and j == len(pos) - 1) \
                        or (i == len(pos) - 1 and j == 0):
                    continue
                for dy in range(-2, 3):
                    for dx in range(-2, 3):
                        self.put(cx + dx, cy + dy, max(abs(dx), abs(dy)) != 1)
        self.draw_format(0, "M")        # reserve the area; redrawn later
        if self.v >= 7:
            rem = self.v
            for _ in range(12):
                rem = (rem << 1) ^ ((rem >> 11) * 0x1F25)
            bits = self.v << 12 | rem
            for i in range(18):
                b = (bits >> i) & 1 == 1
                a, c = n - 11 + i % 3, i // 3
                self.put(a, c, b)
                self.put(c, a, b)

    def draw_format(self, mask: int, ecc: str) -> None:
        n = self.n
        data = _ECC_BITS[ecc] << 3 | mask
        rem = data
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        bits = (data << 10 | rem) ^ 0x5412
        bit = lambda i: (bits >> i) & 1 == 1  # noqa: E731
        for i in range(0, 6):
            self.put(8, i, bit(i))
        self.put(8, 7, bit(6))
        self.put(8, 8, bit(7))
        self.put(7, 8, bit(8))
        for i in range(9, 15):
            self.put(14 - i, 8, bit(i))
        for i in range(0, 8):
            self.put(n - 1 - i, 8, bit(i))
        for i in range(8, 15):
            self.put(8, n - 15 + i, bit(i))
        self.put(8, n - 8, True)

    def draw_data(self, codewords: list[int]) -> None:
        bits = [(cw >> (7 - i)) & 1 for cw in codewords for i in range(8)]
        n, i = self.n, 0
        for right in range(n - 1, 0, -2):
            if right <= 6:          # skip the vertical timing column
                right -= 1
            upward = ((right + 1) & 2) == 0
            for vert in range(n):
                for j in range(2):
                    x = right - j
                    y = n - 1 - vert if upward else vert
                    if not self.fn[y][x] and i < len(bits):
                        self.m[y][x] = bits[i] == 1
                        i += 1

    def apply_mask(self, mask: int) -> None:
        for y in range(self.n):
            for x in range(self.n):
                if self.fn[y][x]:
                    continue
                inv = (
                    (x + y) % 2 == 0, y % 2 == 0, x % 3 == 0, (x + y) % 3 == 0,
                    (x // 3 + y // 2) % 2 == 0, x * y % 2 + x * y % 3 == 0,
                    (x * y % 2 + x * y % 3) % 2 == 0,
                    ((x + y) % 2 + x * y % 3) % 2 == 0)[mask]
                self.m[y][x] ^= inv

    def penalty(self) -> int:
        n, m, score = self.n, self.m, 0
        lines = [row for row in m] + [[m[y][x] for y in range(n)] for x in range(n)]
        for line in lines:
            run = 1
            for a, b in zip(line, line[1:]):
                run = run + 1 if a == b else 1
                if run == 5:
                    score += 3
                elif run > 5:
                    score += 1
            s = "".join("1" if c else "0" for c in line)
            score += 40 * (s.count("000010111010") + s.count("010111010000"))
        for y in range(n - 1):
            for x in range(n - 1):
                if m[y][x] == m[y][x + 1] == m[y + 1][x] == m[y + 1][x + 1]:
                    score += 3
        dark = sum(c for row in m for c in row)
        score += 10 * (abs(dark * 20 - n * n * 10) // (n * n))
        return score


def make_qr(text: str, ecc: str = "M", min_version: int = 1) -> list[list[bool]]:
    """Return the QR matrix (True = dark module) for text (UTF-8)."""
    if ecc not in _ECC_BITS:
        raise ValueError("ecc must be 'L' or 'M'")
    data = text.encode("utf-8")
    if not data:
        raise ValueError("empty text")
    version = _pick_version(len(data), ecc, min_version)
    codewords = _codewords(data, version, ecc)
    best = None
    for mask in range(8):
        g = _Grid(version)
        g.draw_function_patterns()
        g.draw_data(codewords)
        g.apply_mask(mask)
        g.draw_format(mask, ecc)
        pen = g.penalty()
        if best is None or pen < best[0]:
            best = (pen, g.m)
    return best[1]


def qr_image(text: str, scale: int = 4, border: int = 4, ecc: str = "M",
             max_px: int | None = None) -> Image.Image:
    """1-bit PIL image of the QR code with a quiet zone (border modules).

    If max_px is given, the scale is reduced (never below 1) to fit.
    """
    m = make_qr(text, ecc)
    n = len(m)
    if max_px:
        scale = max(1, min(scale, max_px // (n + 2 * border)))
    size = (n + 2 * border) * scale
    img = Image.new("1", (size, size), 1)
    px = img.load()
    for y in range(n):
        for x in range(n):
            if m[y][x]:
                for dy in range(scale):
                    for dx in range(scale):
                        px[(x + border) * scale + dx, (y + border) * scale + dy] = 0
    return img


def wifi_payload(ssid: str, password: str, security: str = "WPA") -> str:
    """Text for a 'join this Wi-Fi' QR (phones join after scanning)."""
    def esc(s: str) -> str:
        return "".join("\\" + c if c in '\\;,:"' else c for c in s)
    if security == "nopass":
        return f"WIFI:T:nopass;S:{esc(ssid)};;"
    return f"WIFI:T:{security};S:{esc(ssid)};P:{esc(password)};;"
