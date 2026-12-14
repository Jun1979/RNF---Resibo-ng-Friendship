#!/usr/bin/env python3
"""Credit server for booths that buy online pictures from the booth seller (reference version, Python stdlib + Pillow).

The booth seller runs this on an always-on computer with HTTPS in front of it (see docs/ONLINE_CREDITS.md). It holds
the seller's own AI key, so booths never see it. Each booth gets a booth code; the server keeps only a SHA-256 hash
of the code, the credits left and how many were used. One picture = one credit, given back when the picture fails.
No photo or picture is written to disk or to the log.

Commands (run from the project folder):
  python relay/rnf_credit_relay.py add-booth "Booth 1" --credits 100   # prints the booth code ONCE
  python relay/rnf_credit_relay.py add-credits "Booth 1" 50
  python relay/rnf_credit_relay.py list
  python relay/rnf_credit_relay.py new-code "Booth 1"                    # lost code: a new one, the old one stops
  GEMINI_API_KEY=... python relay/rnf_credit_relay.py serve --port 8787   # listens on 127.0.0.1 only

Environment for serve: GEMINI_API_KEY (or OPENAI_API_KEY with RNF_PROVIDER=openai), RNF_MODEL (optional),
RNF_SIZE (Gemini 3.1 Flash Image: 512 or 1K, default 1K), RNF_PROVIDER=mock for a free test with no internet.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import collections
import datetime as dt
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import aifun as A  # noqa: E402

from PIL import Image  # noqa: E402

DATA = Path(os.environ.get("RNF_CREDITS_FILE", Path(__file__).resolve().parent / "credits.json"))
MAX_BODY = 6_000_000            # the booth sends a shrunk JPEG (about 0.2-0.5 MB) in base64
MAX_PROMPT = 4000
PER_MINUTE = 20                 # pictures one booth may ask for per minute
BUSY_MAX = 8                    # pictures made at the same time (all booths)
KINDS = ("background", "frame", "cover")
NAME_RE = re.compile(r"^[A-Za-z0-9 ._\-]{1,40}$")

_lock = threading.Lock()
_busy = threading.BoundedSemaphore(BUSY_MAX)
_recent = collections.defaultdict(collections.deque)


# --------------------------------------------------------------------------
# Booth codes and credits (credits.json, never the codes themselves)
# --------------------------------------------------------------------------
def _hash(code: str) -> str:
    return hashlib.sha256(code.encode()).hexdigest()


def load(path: Path = None) -> dict:
    path = path or DATA
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d.get("booths"), dict) else {"booths": {}}
    except (OSError, ValueError):
        return {"booths": {}}


def save(d: dict, path: Path = None) -> None:
    path = path or DATA
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(d, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def add_booth(name: str, credits: int = 0, path: Path = None) -> str:
    if not NAME_RE.match(name):
        raise ValueError("booth name: 1-40 letters, digits, spaces, . _ -")
    with _lock:
        d = load(path)
        if name in d["booths"]:
            raise ValueError("there is already a booth with that name")
        code = secrets.token_urlsafe(32)
        d["booths"][name] = {"hash": _hash(code), "credits": max(0, int(credits)), "used": 0,
                             "added": dt.date.today().isoformat()}
        save(d, path)
    return code


def new_code(name: str, path: Path = None) -> str:
    with _lock:
        d = load(path)
        if name not in d["booths"]:
            raise ValueError("no booth with that name")
        code = secrets.token_urlsafe(32)
        d["booths"][name]["hash"] = _hash(code)
        save(d, path)
    return code


def add_credits(name: str, n: int, path: Path = None) -> int:
    with _lock:
        d = load(path)
        if name not in d["booths"]:
            raise ValueError("no booth with that name")
        b = d["booths"][name]
        b["credits"] = max(0, int(b["credits"]) + int(n))
        save(d, path)
        return b["credits"]


def find_booth(code: str, path: Path = None):
    """(name, record) for a booth code, or (None, None). Compared by hash in constant time."""
    if not code or len(code) > 200:
        return None, None
    h = _hash(code)
    found = (None, None)
    for name, b in load(path)["booths"].items():
        if hmac.compare_digest(str(b.get("hash", "")), h):
            found = (name, b)
    return found


def take_credit(name: str, path: Path = None) -> int | None:
    """Reserve one credit; None when there is none left."""
    with _lock:
        d = load(path)
        b = d["booths"].get(name)
        if not b or int(b["credits"]) <= 0:
            return None
        b["credits"] = int(b["credits"]) - 1
        b["used"] = int(b.get("used", 0)) + 1
        save(d, path)
        return b["credits"]


def give_back(name: str, path: Path = None) -> int:
    with _lock:
        d = load(path)
        b = d["booths"].get(name)
        if not b:
            return 0
        b["credits"] = int(b["credits"]) + 1
        b["used"] = max(0, int(b.get("used", 0)) - 1)
        save(d, path)
        return b["credits"]


def rate_ok(name: str, now: float | None = None) -> bool:
    now = time.monotonic() if now is None else now
    with _lock:
        q = _recent[name]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= PER_MINUTE:
            return False
        q.append(now)
        return True


# --------------------------------------------------------------------------
# Making a picture with the seller's key
# --------------------------------------------------------------------------
def make_picture(jpeg: bytes, prompt: str, env=os.environ, base_url=None, aspect: float = 1.0) -> bytes:
    """JPEG bytes of the picture, or raises A.AiFunError."""
    provider = env.get("RNF_PROVIDER", "gemini")
    key = env.get("OPENAI_API_KEY" if provider == "openai" else "GEMINI_API_KEY", "")
    if provider != "mock" and not key:
        raise A.AiFunError("the credit server has no AI key set")
    try:
        photo = Image.open(io.BytesIO(jpeg))
        photo.load()
        photo = photo.convert("RGB")
    except Exception:      # noqa: BLE001
        raise A.AiFunError("the photo is not a picture") from None
    res = A.generate(photo, prompt, provider=provider, key=key, model=env.get("RNF_MODEL", ""),
                     timeout=float(env.get("RNF_TIMEOUT", "120")), base_url=base_url,
                     quality=env.get("RNF_QUALITY", "medium"), size=env.get("RNF_SIZE", "1K"), aspect=aspect)
    if res.image is None:
        raise A.AiFunError(res.error or "no picture")
    buf = io.BytesIO()
    res.image.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def log(line: str) -> None:
    print(dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S ") + line, flush=True)


class Handler(BaseHTTPRequestHandler):
    server_version = "RNFCredit"
    sys_version = ""
    data_path: Path = None
    env = os.environ
    ai_base_url = None

    def log_message(self, *a):      # no request lines with addresses in the log
        pass

    def _json(self, code: int, obj: dict):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _booth(self):
        auth = self.headers.get("Authorization", "")
        code = auth[7:].strip() if auth.startswith("Bearer ") else ""
        return find_booth(code, self.data_path)

    def do_GET(self):
        if self.path != "/v1/balance":
            return self._json(404, {"error": "not found"})
        name, b = self._booth()
        if not name:
            return self._json(401, {"error": "unknown booth code"})
        return self._json(200, {"credits": int(b["credits"]), "booth": name})

    def do_POST(self):
        if self.path != "/v1/picture":
            return self._json(404, {"error": "not found"})
        name, b = self._booth()
        if not name:
            return self._json(401, {"error": "unknown booth code"})
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            n = -1
        if not 0 < n <= MAX_BODY:
            return self._json(413, {"error": "the request is too large"})
        try:
            body = json.loads(self.rfile.read(n))
            prompt = body["prompt"]
            kind = body.get("kind", "background")
            jpeg = base64.b64decode(body["image_b64"], validate=True)
            aspect = float(body.get("aspect", 1.0))
            if not 0.25 <= aspect <= 4.0:
                raise ValueError("aspect")
        except (ValueError, KeyError, TypeError, binascii.Error):
            return self._json(400, {"error": "bad request"})
        if not isinstance(prompt, str) or not 20 <= len(prompt) <= MAX_PROMPT or kind not in KINDS:
            return self._json(400, {"error": "bad prompt"})
        if A._UNSAFE.search(prompt.split("\n\nRules:", 1)[0]):     # the booth's fixed safety rules name what is not allowed
            return self._json(400, {"error": "the description is not allowed"})
        if not rate_ok(name):
            return self._json(429, {"error": "too many pictures this minute"})
        left = take_credit(name, self.data_path)
        if left is None:
            return self._json(402, {"error": "no credits left"})
        t0 = time.monotonic()
        if not _busy.acquire(timeout=30):
            left = give_back(name, self.data_path)
            return self._json(429, {"error": "the server is busy", "credits": left})
        try:
            pic = make_picture(jpeg, prompt, self.env, self.ai_base_url, aspect)
        except A.AiFunError as e:
            left = give_back(name, self.data_path)
            log(f"{name}: no picture ({A.redact(str(e))[:120]}), credit given back, {left} left")
            return self._json(502, {"error": "the AI could not make the picture", "credits": left})
        except Exception as e:      # noqa: BLE001
            left = give_back(name, self.data_path)
            log(f"{name}: unexpected problem ({type(e).__name__}), credit given back")
            return self._json(500, {"error": "unexpected problem", "credits": left})
        finally:
            _busy.release()
        log(f"{name}: picture made in {time.monotonic() - t0:.1f} s, {left} credit(s) left")
        return self._json(200, {"image_b64": base64.b64encode(pic).decode(), "credits": left})


def serve(port: int, host: str = "127.0.0.1"):
    srv = ThreadingHTTPServer((host, port), Handler)
    log(f"credit server on http://{host}:{port} (put HTTPS in front of it), file {DATA}")
    srv.serve_forever()


def main(argv=None):
    ap = argparse.ArgumentParser(description="Credit server for online booth pictures")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add-booth")
    a.add_argument("name")
    a.add_argument("--credits", type=int, default=0)
    c = sub.add_parser("add-credits")
    c.add_argument("name")
    c.add_argument("n", type=int)
    k = sub.add_parser("new-code")
    k.add_argument("name")
    sub.add_parser("list")
    s = sub.add_parser("serve")
    s.add_argument("--port", type=int, default=8787)
    s.add_argument("--host", default="127.0.0.1")
    args = ap.parse_args(argv)
    if args.cmd == "add-booth":
        code = add_booth(args.name, args.credits)
        print(f"Booth \"{args.name}\" added with {args.credits} credit(s).")
        print("Booth code (shown only now; type it in the booth's hidden Credit setup screen):")
        print(code)
    elif args.cmd == "new-code":
        print(new_code(args.name))
    elif args.cmd == "add-credits":
        print(f"{args.name}: {add_credits(args.name, args.n)} credit(s) now")
    elif args.cmd == "list":
        for name, b in load()["booths"].items():
            print(f"{name}: {b['credits']} left, {b.get('used', 0)} used")
    elif args.cmd == "serve":
        serve(args.port, args.host)


if __name__ == "__main__":
    main()
