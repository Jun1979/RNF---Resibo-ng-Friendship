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
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from PIL import Image, ImageEnhance, ImageOps

MAX_SIDE = 1280
MAX_BYTES = 2_000_000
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


class CopyStore:
    def __init__(self, ttl_minutes: int = 10, max_downloads: int = 5,
                 max_items: int = 20, clock=time.monotonic):
        self.ttl = ttl_minutes * 60
        self.max_downloads = max_downloads
        self.max_items = max_items
        self.clock = clock
        self.lock = threading.Lock()
        self.items: dict[str, dict] = {}

    def set_limits(self, ttl_minutes: int, max_downloads: int) -> None:
        with self.lock:
            self.ttl, self.max_downloads = ttl_minutes * 60, max_downloads

    def _purge(self) -> None:
        now = self.clock()
        for t in [t for t, v in self.items.items()
                  if v["exp"] < now or v["n"] >= self.max_downloads]:
            del self.items[t]

    def add(self, jpeg: bytes, gif: bytes | None = None) -> str:
        if not jpeg or len(jpeg) > MAX_BYTES or (gif is not None and (not gif.startswith(b"GIF8") or len(gif) > MAX_BYTES)):
            raise ValueError("bad picture")
        with self.lock:
            self._purge()
            while len(self.items) >= self.max_items:      # drop the oldest
                del self.items[min(self.items, key=lambda t: self.items[t]["exp"])]
            token = secrets.token_urlsafe(12)
            self.items[token] = {"jpg": jpeg, "gif": gif, "exp": self.clock() + self.ttl, "n": 0}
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

    def get(self, token: str, count: bool = True, kind: str = "jpg"):
        """JPEG (or GIF) bytes, or None. Only the main picture counts as a download: the GIF when there is one."""
        with self.lock:
            self._purge()
            v = self.items.get(token)
            if v is None or (kind == "gif" and not v.get("gif")):
                return None
            if count and (kind == "gif" or not v.get("gif")):
                v["n"] += 1
            return v["gif"] if kind == "gif" else v["jpg"]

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
img{{max-width:100%;height:auto;display:block;margin:0 auto}}
a.b{{display:inline-block;margin:14px;padding:14px 22px;border-radius:12px;background:#ffd23f;color:#111;
font-weight:700;text-decoration:none}}p{{margin:10px 16px;opacity:.8}}</style></head><body>
{body}
<p>{note}</p></body></html>"""


def make_handler(store: CopyStore, note: str = "Link expires in a few minutes."):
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
                             "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            m = re.match(r"^/c/([A-Za-z0-9_-]+?)(\.jpg|\.gif)?$", path)
            if not m or not _TOKEN.match(m.group(1)):
                return self._send(404, b"Not found", "text/plain; charset=utf-8")
            token, ext = m.group(1), m.group(2)
            if ext:
                kind = ext[1:]
                data = store.get(token, kind=kind)
                if data is None:
                    return self._send(404, b"Link expired", "text/plain; charset=utf-8")
                return self._send(200, data, "image/gif" if kind == "gif" else "image/jpeg")
            if not store.exists(token):
                return self._send(404, b"Link expired", "text/plain; charset=utf-8")
            if store.has_gif(token):
                body = (f'<img src="/c/{token}.gif" alt="Your animated photos">'
                        f'<a class="b" href="/c/{token}.gif" download="photos.gif">Save GIF</a>'
                        f'<a class="b" href="/c/{token}.jpg" download="photo.jpg">Save first photo</a>')
            else:
                body = (f'<img src="/c/{token}.jpg" alt="Your photo">'
                        f'<a class="b" href="/c/{token}.jpg" download="photo.jpg">Save photo</a>')
            page = PAGE.format(body=body, note=html.escape(note))
            self._send(200, page.encode(), "text/html; charset=utf-8")

        do_HEAD = do_GET

        def _no(self):
            self._send(405, b"Not allowed", "text/plain; charset=utf-8")
        do_POST = do_PUT = do_DELETE = do_PATCH = _no

    return H


def create_copy_server(store: CopyStore, host: str = "0.0.0.0", port: int = 8080):
    srv = ThreadingHTTPServer((host, port), make_handler(store))
    srv.daemon_threads = True
    return srv
