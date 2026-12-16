"""Optional soft-colour digital copy of the photo, shared over the booth's own Wi-Fi.

Privacy rules (by design):
  * opt-in only: a copy exists only after the customer taps the button
  * RAM only: nothing is written to disk, a restart wipes everything
  * each link is a long random token, expires after a few minutes and after
    a few downloads
  * the share server serves ONLY /c/<token> pages; no admin, no other files
  * it is a separate server from the kiosk (which stays on 127.0.0.1)
"""
from __future__ import annotations

import html
import io
import math
import re
import secrets
import threading
import time
import zipfile
from urllib.parse import parse_qs
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image, ImageEnhance, ImageOps

import filters
import videoshare

MAX_SIDE = 1280
MAX_BYTES = 2_000_000
CAL_MAX_BYTES = 3_000_000          # a calendar page is bigger than a photo: it is meant to be printed large
_TOKEN = re.compile(r"^[A-Za-z0-9_-]{16,32}$")


def soften(photo: Image.Image) -> bytes:
    """Colour JPEG for the customer: gentle contrast, slightly richer colour. No text, no humor."""
    img = photo.convert("RGB")
    img.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
    img = ImageOps.autocontrast(img, cutoff=1)
    img = ImageEnhance.Color(img).enhance(1.08)
    img = ImageEnhance.Contrast(img).enhance(0.96)
    for q in (88, 80, 70, 60):
        b = io.BytesIO()
        img.save(b, "JPEG", quality=q, optimize=True)      # re-encoded: no EXIF/metadata
        if b.tell() <= MAX_BYTES:
            return b.getvalue()
    raise ValueError("picture too large")


GIF_SIDE = 480
GIF_MS = 700


def make_gif(photos: list, ms: int = GIF_MS) -> bytes:
    """Colour animated GIF that loops through the pictures of one turn (the frames of an event strip).
    Same gentle colour as the single copy; no text, no metadata. Shrinks until it fits MAX_BYTES."""
    frames = [p.convert("RGB") for p in photos if p is not None]
    if not frames:
        raise ValueError("no pictures")
    for side in (GIF_SIDE, 400, 320, 240):
        out = []
        for im in frames:
            im = im.copy()
            im.thumbnail((side, side), Image.LANCZOS)
            im = ImageOps.autocontrast(im, cutoff=1)
            im = ImageEnhance.Color(im).enhance(1.08)
            out.append(im.quantize(colors=128, method=Image.MEDIANCUT, dither=Image.FLOYDSTEINBERG))
        b = io.BytesIO()
        out[0].save(b, "GIF", save_all=True, append_images=out[1:], duration=ms, loop=0, optimize=False, disposal=1)
        if b.tell() <= MAX_BYTES:
            return b.getvalue()
    raise ValueError("animation too large")


def _soft(img: Image.Image) -> Image.Image:
    img = ImageOps.autocontrast(img.convert("RGB"), cutoff=1)
    return ImageEnhance.Color(img).enhance(1.08)


def _tile_color(photo: Image.Image, w: int, h: int, mode: str) -> Image.Image:
    """The colour version of a tile, cut the same way as the printed one."""
    rgb = photo.convert("RGB")
    if mode == "pad":                                # receipt: the whole picture, white bars
        return _soft(ImageOps.pad(rgb, (w, h), Image.LANCZOS, color=(255, 255, 255)))
    return _soft(ImageOps.fit(rgb, (w, h), Image.LANCZOS, centering=(0.5, 0.4)))


def color_receipt(printed: Image.Image, slots: list, photos: list, shift: int = 0, scale: int = 1) -> Image.Image:
    """The printed receipt/strip (1-bit) with the colour photos put back where the dots were.
    `shift` rotates which picture each frame shows (used for the animated version)."""
    base = printed.convert("RGB")
    if scale > 1:                                          # photo-paper print: bigger canvas, smooth text edges
        base = base.resize((base.width * scale, base.height * scale), Image.LANCZOS)
    usable = [p for p in photos if p is not None]
    if not usable:
        return base
    for slot in slots:
        x, y, w, h, idx, mode = slot[:6]
        mask = slot[6] if len(slot) > 6 else None          # e.g. the arch window: the corners stay printed
        if scale > 1:
            x, y, w, h = x * scale, y * scale, w * scale, h * scale
            mask = mask.resize((w, h), Image.LANCZOS) if mask is not None else None
        photo = usable[(idx + shift) % len(usable)]
        base.paste(_tile_color(photo, w, h, mode), (x, y), mask)
    return base


def receipt_jpeg(printed: Image.Image, slots: list, photos: list) -> bytes:
    img = color_receipt(printed, slots, photos)
    for q in (90, 82, 72, 60):
        b = io.BytesIO()
        img.save(b, "JPEG", quality=q, optimize=True, subsampling=0)
        if b.tell() <= MAX_BYTES:
            return b.getvalue()
    raise ValueError("receipt picture too large")


def receipt_gif(printed: Image.Image, slots: list, photos: list, ms: int = GIF_MS) -> bytes:
    """Animated GIF of the full receipt/strip look: the photos swap in the same frames, one step per GIF frame."""
    n = len([p for p in photos if p is not None])
    if n < 2:
        raise ValueError("need at least 2 pictures")
    for side in (560, 440, 340, 260):
        frames = []
        for k in range(n):
            im = color_receipt(printed, slots, photos, shift=k)
            if im.width > side:
                im = im.resize((side, max(1, round(im.height * side / im.width))), Image.LANCZOS)
            frames.append(im.quantize(colors=96, method=Image.MEDIANCUT, dither=Image.FLOYDSTEINBERG))
        b = io.BytesIO()
        frames[0].save(b, "GIF", save_all=True, append_images=frames[1:], duration=ms, loop=0,
                       optimize=False, disposal=1)
        if b.tell() <= MAX_BYTES * 2:
            return b.getvalue()
    raise ValueError("receipt animation too large")


# What a visitor can pick on the share page: id -> (file name, content type, label, hint)
KINDS = {
    "jpg": ("photo.jpg", "image/jpeg", "Colored photo", "Just your picture, in color"),
    "gif": ("photos.gif", "image/gif", "Animated photos", "Your pictures one after another"),
    "rjpg": ("receipt.jpg", "image/jpeg", "Receipt, in color", "The full receipt look with your colored photo"),
    "rgif": ("receipt.gif", "image/gif", "Receipt, animated", "The full receipt look, the pictures swap frame by frame"),
    "cal": ("calendar.jpg", "image/jpeg", "Calendar, in color", "Your calendar page with your colored photo, big enough to print"),
}
_KIND_ORDER = ("jpg", "gif", "rjpg", "rgif", "cal")


def filter_bytes(data: bytes, kind: str, fid: str, side: int | None = None, limit: int = MAX_BYTES) -> bytes:
    """The stored copy with a colour filter applied (JPEG or GIF in, same type out). side = shrink to that many pixels
    on the long edge (used for the small filter chips on the page)."""
    import filters
    im = Image.open(io.BytesIO(data))
    if kind in ("gif", "rgif"):
        from PIL import ImageSequence
        frames = []
        for fr in ImageSequence.Iterator(im):
            rgb = fr.convert("RGB")
            if side:
                rgb.thumbnail((side, side))
            frames.append(filters.apply(rgb, fid).quantize(colors=96, method=Image.MEDIANCUT, dither=Image.FLOYDSTEINBERG))
        b = io.BytesIO()
        frames[0].save(b, "GIF", save_all=True, append_images=frames[1:], duration=im.info.get("duration", GIF_MS),
                       loop=0, optimize=False, disposal=1)
        return b.getvalue()
    rgb = im.convert("RGB")
    if side:
        rgb.thumbnail((side, side))
    out = filters.apply(rgb, fid)
    for q in (90, 82, 72, 60):
        b = io.BytesIO()
        out.save(b, "JPEG", quality=q, optimize=True, subsampling=0)
        if b.tell() <= limit:
            return b.getvalue()
    raise ValueError("picture too large")


def make_zip(files: list[tuple[str, bytes]]) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_STORED) as z:       # images are compressed already
        for name, data in files:
            z.writestr(zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0)), data)   # no real timestamp stored
    return b.getvalue()


class CopyStore:
    def __init__(self, ttl_minutes: int = 10, max_downloads: int = 5,
                 max_items: int = 20, clock=time.monotonic):
        self.ttl = ttl_minutes * 60
        self.max_downloads = max_downloads
        self.max_items = max_items
        self.clock = clock
        self.lock = threading.Lock()
        self.items: dict[str, dict] = {}
        self.fcache: dict[tuple, bytes] = {}                  # (token, kind, filter, side) -> picture; RAM only, small

    def set_limits(self, ttl_minutes: int, max_downloads: int) -> None:
        with self.lock:
            self.ttl, self.max_downloads = ttl_minutes * 60, max_downloads

    def _purge(self) -> None:
        now = self.clock()
        for t in [t for t, v in self.items.items()
                  if v["exp"] < now or v["n"] >= self.max_downloads]:
            del self.items[t]
        if self.fcache:
            for k in [k for k in self.fcache if k[0] not in self.items]:
                del self.fcache[k]

    def add(self, jpeg: bytes | None = None, gif: bytes | None = None, rjpg: bytes | None = None,
            rgif: bytes | None = None, cal: bytes | None = None) -> str:
        if not (jpeg or gif or rjpg or rgif or cal):
            raise ValueError("bad picture")
        if cal is not None and (not cal.startswith(b"\xff\xd8") or len(cal) > CAL_MAX_BYTES):
            raise ValueError("bad picture")
        if (jpeg is not None and (not jpeg or len(jpeg) > MAX_BYTES)) or \
           (gif is not None and (not gif.startswith(b"GIF8") or len(gif) > MAX_BYTES)):
            raise ValueError("bad picture")
        if (rjpg is not None and (not rjpg.startswith(b"\xff\xd8") or len(rjpg) > MAX_BYTES)) or \
           (rgif is not None and (not rgif.startswith(b"GIF8") or len(rgif) > MAX_BYTES * 2)):
            raise ValueError("bad picture")
        with self.lock:
            self._purge()
            while len(self.items) >= self.max_items:      # drop the oldest
                del self.items[min(self.items, key=lambda t: self.items[t]["exp"])]
            token = secrets.token_urlsafe(12)
            self.items[token] = {"jpg": jpeg, "gif": gif, "rjpg": rjpg, "rgif": rgif, "cal": cal,
                                 "exp": self.clock() + self.ttl, "n": 0}
            return token

    def exists(self, token: str) -> bool:
        with self.lock:
            self._purge()
            return token in self.items

    def has_gif(self, token: str) -> bool:
        with self.lock:
            self._purge()
            v = self.items.get(token)
            return bool(v and v.get("gif"))

    def kinds(self, token: str) -> list[str]:
        """Which pictures this link offers, in page order."""
        with self.lock:
            self._purge()
            v = self.items.get(token)
            return [k for k in _KIND_ORDER if v and v.get(k)] if v else []

    def set_window(self, token: str, seconds: float) -> None:
        """The link works for at most this many seconds from now (the kiosk does not wait longer)."""
        with self.lock:
            v = self.items.get(token)
            if v is not None:
                v["exp"] = min(v["exp"], self.clock() + seconds)

    def remaining(self, token: str) -> int:
        with self.lock:
            self._purge()
            v = self.items.get(token)
            return max(0, math.ceil(v["exp"] - self.clock())) if v else 0

    def _filtered(self, token: str, v: dict, kind: str, fid: str, side: int | None = None) -> bytes:
        """Caller holds the lock. Filtered picture, kept for a short time so the preview and the download match."""
        if not fid or fid == "original":
            if side is None:
                return v[kind]
        key = (token, kind, fid, side)
        if key not in self.fcache:
            if len(self.fcache) >= 40:
                del self.fcache[next(iter(self.fcache))]
            self.fcache[key] = filter_bytes(v[kind], kind, fid or "original", side,
                                            CAL_MAX_BYTES if kind == "cal" else MAX_BYTES)
        return self.fcache[key]

    def get(self, token: str, count: bool = True, kind: str = "jpg", fid: str = "original", side: int | None = None):
        """Picture bytes, or None. count=False is for the preview pictures on the page.
        fid = a preset filter (see filters.py); side = shrink to this size (filter chips)."""
        with self.lock:
            self._purge()
            v = self.items.get(token)
            if v is None or kind not in KINDS or not v.get(kind):
                return None
            others = any(v.get(k) for k in _KIND_ORDER if k != "jpg")
            if count and not (kind == "jpg" and others):     # the plain photo is free while richer copies exist
                v["n"] += 1
            return self._filtered(token, v, kind, fid, side)

    def get_many(self, token: str, kinds: list[str], fid: str = "original"):
        """(files, ) for a multi-pick: counts as ONE download. None if the link is gone."""
        with self.lock:
            self._purge()
            v = self.items.get(token)
            if v is None:
                return None
            out = [(KINDS[k][0], self._filtered(token, v, k, fid)) for k in _KIND_ORDER if k in kinds and v.get(k)]
            if out:
                v["n"] += 1
            return out

    def revoke(self, token: str) -> None:
        with self.lock:
            self.items.pop(token, None)

    def clear(self) -> None:
        with self.lock:
            self.items.clear()

    def count(self) -> int:
        with self.lock:
            self._purge()
            return len(self.items)


PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Your photo</title>
<style>body{{margin:0;background:#111;color:#fff;font:16px system-ui,sans-serif;text-align:center}}
h1{{font-size:20px;margin:18px 12px 6px}}
form{{display:flex;flex-direction:column;gap:12px;padding:8px 14px}}
label.o{{display:grid;grid-template-columns:28px 1fr;gap:4px 10px;align-items:center;text-align:left;background:#1d1d1d;
border-radius:14px;padding:12px}}
label.o input{{grid-row:1/4;width:22px;height:22px}}
label.o img{{grid-column:2;max-width:100%;max-height:260px;height:auto;border-radius:8px;background:#fff;justify-self:start}}
label.o span{{opacity:.7;font-size:14px}}
.bar{{height:6px;background:#333;margin:0}}.bar i{{display:block;height:100%;background:#ffd23f;width:100%;
animation:drain linear forwards}}@keyframes drain{{to{{width:0}}}}
.up{{position:fixed;inset:0;background:#111e;display:flex;align-items:center;justify-content:center;padding:24px;
font-size:20px;font-weight:700;opacity:0;pointer-events:none;animation:show 0.3s forwards}}
@keyframes show{{to{{opacity:1;pointer-events:auto}}}}
.fl{{display:flex;flex-wrap:wrap;justify-content:center;gap:8px 6px;padding:4px 10px 10px}}
.fl a{{flex:0 0 64px;text-decoration:none;color:#fff;font-size:11px;opacity:.75}}
.fl a img{{width:64px;height:64px;object-fit:cover;border-radius:12px;display:block;border:3px solid transparent;background:#222}}
.fl a.on{{opacity:1}}.fl a.on img{{border-color:#ffd23f}}
button.b{{margin:10px auto;padding:14px 22px;border-radius:12px;border:0;background:#ffd23f;color:#111;
font-weight:700;font-size:16px}}p{{margin:10px 16px;opacity:.8}}</style></style></head><body>
{body}
<p>{note}</p>{timer}</body></html>"""


VIDEO_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Your video</title>
<style>body{{margin:0;background:#111;color:#fff;font:16px system-ui,sans-serif;text-align:center}}
h1{{font-size:20px;margin:18px 12px 10px}}
video{{display:block;width:calc(100% - 24px);max-width:720px;max-height:62vh;margin:0 auto;border-radius:12px;background:#000}}
a.b{{display:inline-block;margin:16px auto 6px;padding:14px 26px;border-radius:12px;background:#ffd23f;color:#111;
font-weight:700;font-size:17px;text-decoration:none}}
p{{margin:10px 16px;opacity:.8}}
.bar{{height:6px;background:#333;margin:0}}.bar i{{display:block;height:100%;background:#ffd23f;width:100%;
animation:drain linear forwards}}@keyframes drain{{to{{width:0}}}}
.up{{position:fixed;inset:0;background:#111e;display:flex;align-items:center;justify-content:center;padding:24px;
font-size:20px;font-weight:700;opacity:0;pointer-events:none;animation:show 0.3s forwards}}
@keyframes show{{to{{opacity:1;pointer-events:auto}}}}</style></head><body>
{bar}<h1>Your video greeting</h1>
<video src="{play}" controls playsinline preload="metadata"></video>
<a class="b" href="{save}">Save video</a>
<p>{size}</p>
<p>iPhone: tap Save video, then open it from Downloads (Files app) and tap Share &gt; Save Video.
Android: tap Save video; it goes to your Downloads or Gallery.</p>
<p>{note}</p>{timer}</body></html>"""


def make_handler(store: CopyStore, note: str = "Link expires in a few minutes.", videos=None):
    class H(BaseHTTPRequestHandler):
        server_version = "RNFCopy"
        sys_version = ""

        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; form-action 'self'")
            self.end_headers()
            self.wfile.write(body)

        def _file(self, data, ctype, name):
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", f'attachment; filename="{name}"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(data)

        def _video(self, path):
            """Video guestbook: /v/<token> page, /v/<token>/play (the page's player, any number of times, with
            byte ranges so iPhones can play it) and /v/<token>/save (download, counts toward the limit)."""
            m = re.match(r"^/v/([A-Za-z0-9_-]+?)(/play|/save)?$", path)
            if videos is None or not m or not _TOKEN.match(m.group(1)):
                return self._send(404, b"Not found", "text/plain; charset=utf-8")
            token, part = m.group(1), m.group(2)
            info = videos.info(token)
            if info is None:
                return self._send(404, b"Link expired", "text/plain; charset=utf-8")
            size, kind = info
            if part is None:
                rem = videos.remaining(token)
                mb = f"{size / 1_000_000:.1f} MB" if size >= 100_000 else f"{max(1, size // 1000)} KB"
                page = VIDEO_PAGE.format(
                    bar=f'<div class="bar"><i style="animation-duration:{rem}s"></i></div>',
                    play=f"/v/{token}/play", save=f"/v/{token}/save", size=html.escape(f"{kind.upper()} video, {mb}"),
                    note=html.escape(note),
                    timer=(f'<div class="up" style="animation-delay:{rem}s">Time is up. The booth has cleared your video. '
                           f'Please scan again if you were still saving.</div>'))
                body = page.encode()
                self.send_response(200)
                for k, v in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(body))),
                             ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                             ("Referrer-Policy", "no-referrer"),
                             ("Content-Security-Policy", "default-src 'none'; media-src 'self'; style-src 'unsafe-inline'")):
                    self.send_header(k, v)
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)
                return None
            rng = videoshare.parse_range(self.headers.get("Range"), size)
            if rng == "bad":
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return None
            start, end = rng if rng else (0, size - 1)
            # a download counts once, when it starts from the first byte (a phone may fetch the rest in pieces)
            got = videos.get(token, count=(part == "/save" and start == 0 and self.command != "HEAD"))
            if got is None:
                if part == "/save" and videos.info(token) is not None:
                    return self._send(410, b"Download limit reached for this video", "text/plain; charset=utf-8")
                return self._send(404, b"Link expired", "text/plain; charset=utf-8")
            data, kind = got
            self.send_response(206 if rng else 200)
            self.send_header("Content-Type", videoshare.CTYPE[kind])
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            if rng:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            if part == "/save":
                self.send_header("Content-Disposition", f'attachment; filename="video-greeting.{kind}"')
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            if self.command != "HEAD":
                view = memoryview(data)[start:end + 1]
                for i in range(0, len(view), 256 * 1024):
                    self.wfile.write(view[i:i + 256 * 1024])
            return None

        def do_GET(self):
            path, _, query = self.path.partition("?")
            q = parse_qs(query)
            if path.startswith("/v/"):
                try:
                    return self._video(path)
                except (BrokenPipeError, ConnectionResetError):
                    return None
            m = re.match(r"^/c/([A-Za-z0-9_-]+?)(\.jpg|\.gif|-receipt\.jpg|-receipt\.gif|-calendar\.jpg|/get|/th)?$", path)
            if not m or not _TOKEN.match(m.group(1)):
                return self._send(404, b"Not found", "text/plain; charset=utf-8")
            token, ext = m.group(1), m.group(2)
            gone = (b"Link expired", "text/plain; charset=utf-8")
            fid = q.get("f", ["original"])[0]
            if fid not in filters.IDS or not getattr(store, "filters_on", True):
                fid = "original"
            if ext == "/th":                                  # small picture for a filter chip: first picture of the copy, filtered
                have = store.kinds(token)
                if not have:
                    return self._send(404, *gone)
                data = store.get(token, count=False, kind=have[0], fid=fid, side=160)
                if data is None:
                    return self._send(404, *gone)
                return self._send(200, data, "image/jpeg" if have[0] in ("jpg", "rjpg", "cal") else "image/gif")
            if ext == "/get":                                 # the form: one pick = that file, several = one zip
                picked = [k for k in q.get("k", []) if k in KINDS][:4]
                if self.command == "HEAD":
                    return self._send(200, b"", "text/plain; charset=utf-8")
                files = store.get_many(token, picked, fid)
                if files is None:
                    return self._send(404, *gone)
                if not files:
                    return self._send(400, b"Pick at least one", "text/plain; charset=utf-8")
                if len(files) == 1:
                    kind = next(k for k in KINDS if KINDS[k][0] == files[0][0])
                    return self._file(files[0][1], KINDS[kind][1], files[0][0])
                return self._file(make_zip(files), "application/zip", "photos.zip")
            if ext:
                kind = {".jpg": "jpg", ".gif": "gif", "-receipt.jpg": "rjpg", "-receipt.gif": "rgif",
                        "-calendar.jpg": "cal"}[ext]
                preview = "p" in q
                data = store.get(token, count=not preview, kind=kind, fid=fid)
                if data is None:
                    return self._send(404, *gone)
                return self._send(200, data, KINDS[kind][1])
            have = store.kinds(token)
            if not have:
                return self._send(404, *gone)
            url = {"jpg": f"/c/{token}.jpg", "gif": f"/c/{token}.gif",
                   "rjpg": f"/c/{token}-receipt.jpg", "rgif": f"/c/{token}-receipt.gif",
                   "cal": f"/c/{token}-calendar.jpg"}
            fq = "" if fid == "original" else f"&f={fid}"
            cards = []
            for k in have:
                _, _, label, hint = KINDS[k]
                cards.append(
                    f'<label class="o"><input type="checkbox" name="k" value="{k}" checked>'
                    f'<img src="{url[k]}?p=1{fq}" alt="{html.escape(label)}">'
                    f'<b>{html.escape(label)}</b><span>{html.escape(hint)}</span></label>')
            chips = ""
            if getattr(store, "filters_on", True):
                chips = '<div class="fl">' + "".join(
                    f'<a href="/c/{token}?f={i}" class="{"on" if i == fid else ""}">'
                    f'<img src="/c/{token}/th?f={i}" alt="">{html.escape(lab)}</a>' for i, lab in filters.FILTERS) + '</div>'
            rem = store.remaining(token)
            bar = f'<div class="bar"><i style="animation-duration:{rem}s"></i></div>'
            up = (f'<div class="up" style="animation-delay:{rem}s">Time is up. The booth has cleared your photo. '
                  f'Please scan again if you were still saving.</div>')
            hidden = f'<input type="hidden" name="f" value="{fid}">' if fid != "original" else ""
            body = (bar + '<h1>Your photos</h1>' + chips + f'<form method="get" action="/c/{token}/get">' + hidden + "".join(cards)
                    + '<button class="b" type="submit">Save what is ticked</button></form>'
                    + '<p>Pick a look above, then tick one, two or all. One pick saves that file; more than one comes as a ZIP.</p>')
            page = PAGE.format(body=body, note=html.escape(note), timer=up)
            self._send(200, page.encode(), "text/html; charset=utf-8")

        do_HEAD = do_GET

        def _no(self):
            self._send(405, b"Not allowed", "text/plain; charset=utf-8")
        do_POST = do_PUT = do_DELETE = do_PATCH = _no

    return H


def create_copy_server(store: CopyStore, host: str = "0.0.0.0", port: int = 8080, videos=None):
    srv = ThreadingHTTPServer((host, port), make_handler(store, videos=videos))
    srv.daemon_threads = True
    srv.handle_error = lambda *a: None      # phones hanging up mid-request are not errors (no scary traceback in the window)
    return srv
