"""Supplier server link: the booth asks the AI through the supplier's own server instead of using keys on this PC.

When the link is on, every AI call the booth makes (AI Photo Fun, online strip looks, AI tests, Smart roast) goes to
the supplier server (for example https://booth.bynai.xyz) with this booth's code. The server adds the AI key, takes
the real cost from this booth's AI load, and sends the AI's answer back unchanged. So the keys, the prices, the
model choices and the load are all kept in one place, and a price change needs no visit to the booth.

How it fits in: the AI modules open their web requests through `urlopen` below. When the link is off, or the
request is not for an AI service (for example a test's local fake server), the request goes out as before. Pictures
made with the hidden Art maker are the supplier's own and keep using a key on this PC.

Stored in data/supplier_link.json (address, booth code, on/off), with a copy outside the booth folder like the API
keys. The booth code is never sent to the browser; Admin only sees its last 4 characters.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path

DEFAULT_URL = "https://booth.bynai.xyz"
HOST_PROVIDER = {"generativelanguage.googleapis.com": "gemini", "api.openai.com": "openai",
                 "api.anthropic.com": "anthropic", "api.deepseek.com": "deepseek"}
PARTS = ("aifun", "look", "test", "roast")
LOCAL_PARTS = ("art",)            # the supplier's own pictures: never sent through the server, never taken from the load
SECRET_HEADERS = ("authorization", "x-goog-api-key", "x-api-key")
CONFIG_EVERY = 60.0               # seconds between load / choices checks
CONFIG_TIMEOUT = 12.0
MAX_REPLY = 30_000_000
CODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9\-]{9,59}")
URL_RE = re.compile(r"https://[A-Za-z0-9.\-]{3,120}(:\d{2,5})?/?")
LOCAL_URL_RE = re.compile(r"http://(127\.0\.0\.1|localhost)(:\d{2,5})?/?")      # a local test server only


class SupplierError(Exception):
    """A problem with the supplier server itself (shown to the owner)."""


class Refused(urllib.error.HTTPError):
    """The supplier server (not the AI service) said no: unknown booth code, load used up, booth off and the like.
    `plain` is the server's own words for the owner; `server_code` its short code (e.g. load_used_up)."""

    def __init__(self, url, code, plain, server_code, headers, body: bytes):
        super().__init__(url, code, plain, headers, io.BytesIO(body))
        self.plain = plain
        self.server_code = server_code


# ---------------------------------------------------------------- checks
def check_url(v) -> str:
    v = (v or "").strip() if isinstance(v, str) else v
    if not isinstance(v, str) or not (URL_RE.fullmatch(v) or LOCAL_URL_RE.fullmatch(v)):
        raise ValueError("Supplier server address must start with https:// and have no path, e.g. " + DEFAULT_URL)
    return v.rstrip("/")


def check_code(v) -> str:
    v = re.sub(r"\s+", "", v) if isinstance(v, str) else v
    if not isinstance(v, str) or not CODE_RE.fullmatch(v):
        raise ValueError("That does not look like a booth code (letters, digits and dashes, from the supplier page).")
    return v.upper()


def host_of(url: str) -> str:
    try:
        return urllib.parse.urlsplit(url).hostname or ""
    except ValueError:
        return ""


def ends_with(code: str) -> str:
    return code[-4:] if code and len(code) >= 8 else ""


# ---------------------------------------------------------------- which booth part pays
_PART = threading.local()


@contextmanager
def part(name: str):
    """Mark the AI calls made inside this block as one booth part (aifun, look, test, roast, art)."""
    prev = getattr(_PART, "name", None)
    _PART.name = name
    try:
        yield
    finally:
        _PART.name = prev


def current_part() -> str | None:
    return getattr(_PART, "name", None)


def guess_part(method: str, path: str) -> str:
    if method == "GET":
        return "test"
    if path.endswith("/chat/completions") or path.endswith("/messages"):
        return "roast"
    return "aifun"


# ---------------------------------------------------------------- saved link
def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".supplier-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _has_code(d: dict) -> bool:
    return isinstance(d.get("code"), str) and bool(d["code"])


class Store:
    """data/supplier_link.json: {"url", "code", "on"}. get() is for the booth only; Admin sees code_ends."""

    def __init__(self, path, backup_dir=None):
        import keyvault
        self.path = Path(path)
        self.files = keyvault.Mirrored(self.path, backup_dir, _has_code, _write)

    def get(self) -> dict:
        d = self.files.read()
        url = d.get("url") if isinstance(d.get("url"), str) else ""
        code = d.get("code") if isinstance(d.get("code"), str) else ""
        try:
            url = check_url(url) if url else DEFAULT_URL
        except ValueError:
            url = DEFAULT_URL
        return {"url": url, "code": code, "on": bool(d.get("on")) and bool(code)}

    def save(self, url=None, code=None, on=None) -> dict:
        d = self.get()
        if url is not None:
            d["url"] = check_url(url) if str(url).strip() else DEFAULT_URL
        if code is not None and str(code).strip():
            d["code"] = check_code(code)
        if on is not None:
            if not isinstance(on, bool):
                raise ValueError("on must be true or false")
            if on and not d["code"]:
                raise ValueError("Type the booth code from the supplier page first.")
            d["on"] = on
        self.files.write({"url": d["url"], "code": d["code"], "on": d["on"]})
        return self.get()

    def forget(self) -> None:
        self.files.remove()


# ---------------------------------------------------------------- the live link
class Link:
    """One booth's connection to the supplier server. Thread-safe; never raises from the read helpers."""

    def __init__(self, url: str, code: str, opener=None, clock=time.monotonic):
        self.url = url.rstrip("/")
        self.code = code
        self.host = host_of(self.url)
        self.opener = opener or urllib.request.urlopen
        self.clock = clock
        self.lock = threading.Lock()
        self.cfg: dict | None = None      # last answer of /api/v1/config
        self.checked = 0.0                # clock() of the last check (good or bad)
        self.ok_at = 0.0                  # clock() of the last good answer
        self.error = ""
        self.last_charged = None          # pesos the server took for the last AI answer
        self.busy = False
        self.on_config = None             # callback(cfg) after each good check (the booth copies the choices)

    # -- talking to the server --------------------------------------------
    def _request(self, method: str, path: str, body: dict | None, timeout: float):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(self.url + path, data=data, method=method, headers={
            "Authorization": "Bearer " + self.code, "Content-Type": "application/json", "User-Agent": "RNF-Booth",
            "Accept": "application/json"})
        return self.opener(req, timeout=timeout)

    @staticmethod
    def _server_error(e: urllib.error.HTTPError) -> tuple[str, str, bytes]:
        try:
            raw = e.read(20_000) or b""
        except OSError:
            raw = b""
        code, msg = "", ""
        try:
            info = (json.loads(raw.decode("utf-8", "replace")) or {}).get("error") or {}
            code, msg = str(info.get("code", ""))[:40], str(info.get("message", ""))[:200]
        except (ValueError, AttributeError):
            pass
        return code, msg, raw

    def refresh(self, timeout: float = CONFIG_TIMEOUT) -> dict:
        """Ask for this booth's load and the supplier's choices. Raises SupplierError with plain words."""
        try:
            with self._request("GET", "/api/v1/config", None, timeout) as resp:
                raw = resp.read(200_001)
        except urllib.error.HTTPError as e:
            code, msg, _ = self._server_error(e)
            text = msg or f"the supplier server answered {e.code}"
            self._failed(text, blocked=(e.code in (401, 403)))
            raise SupplierError(text) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            self._failed("the supplier server cannot be reached (no internet?)")
            raise SupplierError("the supplier server cannot be reached (no internet?)") from None
        try:
            cfg = json.loads(raw.decode("utf-8"))
            if not isinstance(cfg, dict) or not isinstance(cfg.get("wallet"), dict):
                raise ValueError
        except ValueError:
            self._failed("the supplier server sent an unreadable answer")
            raise SupplierError("the supplier server sent an unreadable answer") from None
        with self.lock:
            self.cfg = cfg
            self.checked = self.ok_at = self.clock()
            self.error = ""
        cb = self.on_config
        if cb:
            try:
                cb(cfg)
            except Exception:      # noqa: BLE001 - copying the choices never breaks the link
                pass
        return cfg

    def _failed(self, text: str, blocked: bool = False) -> None:
        with self.lock:
            self.checked = self.clock()
            self.error = text
            if blocked and self.cfg:
                self.cfg = dict(self.cfg, wallet=dict(self.cfg["wallet"], blocked=True, pictures_blocked=True))

    def maybe_refresh(self) -> None:
        """Check again in the background when the last check is old. Cheap to call often."""
        with self.lock:
            if self.busy or (self.checked and self.clock() - self.checked < CONFIG_EVERY):
                return
            self.busy = True

        def run():
            try:
                self.refresh()
            except SupplierError:
                pass
            finally:
                with self.lock:
                    self.busy = False
        threading.Thread(target=run, daemon=True).start()

    def relay(self, req: urllib.request.Request, provider: str, timeout: float, part_name: str | None):
        """Send one AI request through the supplier server; returns the AI's answer as a response object."""
        sp = urllib.parse.urlsplit(req.full_url)
        method = req.get_method()
        body = req.data if isinstance(req.data, (bytes, bytearray)) else b""
        name = part_name if part_name in PARTS else guess_part(method, sp.path)
        wrap = {"provider": provider, "method": method, "path": sp.path, "part": name,
                "content_type": req.get_header("Content-type") or "application/json",
                "body_b64": base64.b64encode(bytes(body)).decode("ascii")}
        av = req.get_header("Anthropic-version")
        if av:
            wrap["anthropic_version"] = av
        try:
            resp = self._request("POST", "/api/v1/ai", wrap, timeout)
        except urllib.error.HTTPError as e:
            if e.headers is not None and e.headers.get("X-RNF-Server-Error") == "1":
                code, msg, raw = self._server_error(e)
                if e.code == 402 or code in ("booth_off", "bad_code"):
                    self._failed(msg or "the supplier server refused", blocked=True)
                raise Refused(e.url, e.code, msg or f"the supplier server answered {e.code}", code, e.headers, raw) from None
            self._note_wallet(e.headers)
            raise
        self._note_wallet(resp.headers)
        return resp

    def _note_wallet(self, headers) -> None:
        if headers is None:
            return
        w = headers.get("X-RNF-Wallet")
        charged = headers.get("X-RNF-Charged")
        with self.lock:
            if charged:
                try:
                    self.last_charged = round(float(charged), 2)
                except ValueError:
                    pass
            if not w:
                return
            try:
                wallet = json.loads(w)
            except ValueError:
                return
            if isinstance(wallet, dict):
                self.cfg = dict(self.cfg or {}, wallet={**((self.cfg or {}).get("wallet") or {}), **wallet})

    # -- what the booth asks ----------------------------------------------
    def wallet(self) -> dict | None:
        with self.lock:
            return dict(self.cfg["wallet"]) if self.cfg and isinstance(self.cfg.get("wallet"), dict) else None

    def provider_ready(self, provider: str) -> bool:
        with self.lock:
            ready = (self.cfg or {}).get("providers_ready") or {}
            return bool(ready.get(provider)) if isinstance(ready, dict) else False

    def choices(self) -> dict:
        with self.lock:
            c = (self.cfg or {}).get("choices")
            return dict(c) if isinstance(c, dict) else {}

    def load_ok(self, picture: bool = False) -> bool:
        """False until the server has answered once, and when the load is used up (or the booth is off there)."""
        self.maybe_refresh()
        w = self.wallet()
        if w is None:
            return False
        if not w.get("active", True):
            return False
        return not (w.get("pictures_blocked") if picture else w.get("blocked"))

    def info(self) -> dict:
        """For the supplier's screen (no code, only its last 4 characters)."""
        w = self.wallet()
        with self.lock:
            cfg = self.cfg or {}
            age = round(self.clock() - self.ok_at) if self.ok_at else None
            return {"url": self.url, "connected": bool(self.ok_at) and not self.error, "error": self.error,
                    "seconds_ago": age, "wallet": w, "choices": dict(cfg.get("choices") or {}),
                    "providers_ready": dict(cfg.get("providers_ready") or {}), "last_charged": self.last_charged}

    def client_wallet(self) -> dict | None:
        """The load in the shape of the booth's own aiwallet.public(), for the client's AI expense screen."""
        w = self.wallet()
        if w is None:
            return None
        return {"on": True, "balance_php": float(w.get("balance_php") or 0.0), "stop_when_empty": True,
                "empty": bool(w.get("empty")), "low": bool(w.get("low")), "blocked": bool(w.get("blocked")),
                "pictures_left": w.get("pictures_left"), "since": "", "loads": list(w.get("loads") or [])[:10],
                "supplier_server": True}


# ---------------------------------------------------------------- the switch the AI modules use
ACTIVE: Link | None = None


def urlopen(req: urllib.request.Request, timeout: float):
    """Drop-in for urllib.request.urlopen in the AI modules: through the supplier server when the link is on."""
    link = ACTIVE
    provider = HOST_PROVIDER.get(host_of(req.full_url))
    name = current_part()
    if link is None or provider is None or name in LOCAL_PARTS:
        return urllib.request.urlopen(req, timeout=timeout)
    return link.relay(req, provider, timeout, name)


class KeyView:
    """Wraps a booth KeyStore. With the link on, a service counts as having a key when the supplier server holds
    one, and the key handed to the AI modules is a stand-in (the server adds the real one). Everything else
    (saving, removing, the last 4 characters of a key on this PC) goes to the wrapped store."""

    STAND_IN = "via-supplier-server"

    def __init__(self, inner):
        self.inner = inner

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def has_key(self, *a) -> bool:
        link = ACTIVE
        if link is not None:
            return link.provider_ready(a[0] if a else "anthropic")
        return self.inner.has_key(*a)

    def get(self, *a) -> str:
        if ACTIVE is not None:
            return self.STAND_IN
        return self.inner.get(*a)

    def local_get(self, *a) -> str:
        """The key saved on this PC, whatever the link says (the Art maker uses this)."""
        return self.inner.get(*a)
