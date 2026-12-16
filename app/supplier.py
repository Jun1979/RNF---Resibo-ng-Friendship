"""Supplier-server mode: the booth sends its AI calls to the booth seller's server instead of using its own keys.

The server (server/, Phase 1) keeps the real AI keys, the prices and this booth's load. The booth sends each AI call
to POST <server>/api/v1/ai as a small envelope with its booth code, and gets the provider's answer back unchanged.
Nothing else in the booth changes: aifun.py and vision.py build the same requests as before and call
supplier.urlopen() where they used to call urllib.request.urlopen(). When supplier mode is off, urlopen() simply
passes through, so own-key mode and the old credits mode are untouched.

The booth code and the server address never go to the browser (the code lives in its own file)."""
from __future__ import annotations

import base64
import contextlib
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

URL_RE = re.compile(r"^(https://[A-Za-z0-9.\-]+|http://(127\.0\.0\.1|localhost))(:[0-9]{2,5})?$")   # http only for this PC itself (tests)
TOKEN_RE = re.compile(r"[A-Za-z0-9_\-]{16,128}")
PLACEHOLDER_KEY = "supplier-server"        # what KeyStore.get() returns in supplier mode; the transport drops it
PROVIDER_OF_HOST = {"generativelanguage.googleapis.com": "gemini", "api.openai.com": "openai",
                    "api.anthropic.com": "anthropic", "api.deepseek.com": "deepseek"}
PROVIDERS = ("gemini", "openai", "anthropic", "deepseek")
PARTS = ("aifun", "look", "test", "roast")
MAX_BODY = 12_000_000
CONFIG_TTL = 20.0

_CTX = threading.local()
ACTIVE: "Supplier | None" = None


@contextlib.contextmanager
def part(name: str):
    """Say which booth part is calling (aifun, look, roast, test) so the server can tell its calls apart."""
    prev = getattr(_CTX, "part", None)
    _CTX.part = name if name in PARTS else None
    try:
        yield
    finally:
        _CTX.part = prev


def check_url(v) -> str:
    v = v.strip() if isinstance(v, str) else v
    if v == "":
        return ""
    if not isinstance(v, str) or len(v) > 200 or not URL_RE.match(v.rstrip("/")):
        raise ValueError("supplier_url: the server address must look like https://booth.example.com (no path, no spaces)")
    return v.rstrip("/")


class SupplierError(Exception):
    """A problem the owner may read (never holds the booth code)."""


class Supplier:
    def __init__(self, get_settings, token_store, clock=time.monotonic):
        self.get_settings = get_settings          # () -> the settings dict
        self.tokens = token_store                 # object with get() / has() (ailook.TokenStore)
        self.clock = clock
        self.lock = threading.Lock()
        self.wallet: dict | None = None           # the server's view of this booth (from X-RNF-Wallet / config)
        self.cfg: dict | None = None              # last /api/v1/config answer
        self.cfg_t = -1e9
        self.error = ""
        self.busy = False
        self.last_ok = 0.0
        self.base_override = None                 # tests: a plain http://127.0.0.1:port stand-in

    # -- state -------------------------------------------------------------
    def base(self) -> str:
        return self.base_override or (self.get_settings().get("supplier_url") or "")

    def active(self) -> bool:
        s = self.get_settings()
        return bool(s.get("supplier_on") and self.base() and self.tokens.has())

    def ready(self, provider: str) -> bool:
        """The server holds a key for this provider (from the last config check)."""
        self.refresh_soon()
        c = self.cfg
        return bool(c and (c.get("providers_ready") or {}).get(provider))

    def choices(self) -> dict:
        c = self.cfg
        return dict((c or {}).get("choices") or {})

    def blocked(self, pictures: bool = True) -> bool:
        """True when the server says the booth must stop asking the AI (load used up, or the booth is switched off)."""
        self.refresh_soon()
        w = self.wallet
        if not w:
            return False                           # unknown yet: the server itself answers 402 if it is really empty
        return bool(w.get("pictures_blocked" if pictures else "blocked"))

    def public(self) -> dict:
        """The client's AI expense view, in the same shape as aiwallet.Wallet.public()."""
        w = self.wallet or {}
        return {"on": bool(w.get("active", True)) and self.wallet is not None, "balance_php": w.get("balance_php", 0),
                "stop_when_empty": True, "empty": bool(w.get("empty")), "low": bool(w.get("low")),
                "blocked": bool(w.get("blocked") or w.get("pictures_blocked")), "pictures_left": w.get("pictures_left"),
                "since": "", "loads": list(w.get("loads") or []), "server": True,
                "rates": dict(w.get("rates") or {})}

    # -- talking to the server --------------------------------------------
    def _open(self, method: str, path: str, body: dict | None, timeout: float):
        url = self.base() + path
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": "Bearer " + self.tokens.get(), "Content-Type": "application/json",
            "User-Agent": "RNF-Booth", "Accept": "application/json"})
        return urllib.request.urlopen(req, timeout=timeout)

    def note_wallet(self, headers) -> None:
        try:
            raw = headers.get("X-RNF-Wallet") if headers is not None else None
            if raw:
                w = json.loads(raw)
                if isinstance(w, dict):
                    with self.lock:
                        self.wallet = w
        except (ValueError, TypeError, AttributeError):
            pass

    def fetch_config(self, timeout: float = 8.0) -> dict:
        """GET /api/v1/config. Raises SupplierError with words the owner can read."""
        if not self.base():
            raise SupplierError("the server address is not set")
        if not self.tokens.has():
            raise SupplierError("this booth's code is not saved")
        try:
            with self._open("GET", "/api/v1/config", None, timeout) as resp:
                raw = resp.read(200_000)
        except urllib.error.HTTPError as e:
            raise SupplierError(self._explain(e)) from None
        except (TimeoutError, OSError):
            raise SupplierError("the server cannot be reached (no internet?)") from None
        try:
            c = json.loads(raw.decode("utf-8"))
        except ValueError:
            raise SupplierError("the server sent something that is not JSON: check the server address") from None
        if not isinstance(c, dict) or "wallet" not in c:
            raise SupplierError("this is not a booth supplier server: check the server address")
        with self.lock:
            self.cfg, self.cfg_t, self.error, self.last_ok = c, self.clock(), "", self.clock()
            if isinstance(c.get("wallet"), dict):
                self.wallet = c["wallet"]
        return c

    @staticmethod
    def _explain(e: urllib.error.HTTPError) -> str:
        try:
            info = (json.loads(e.read(4000) or b"{}").get("error") or {})
            code = str(info.get("code", "")) if isinstance(info, dict) else ""
        except (ValueError, AttributeError, OSError):
            code = ""
        if e.code == 401 or code == "bad_code":
            return "the server does not know this booth code (401). Check the booth code."
        if e.code == 403:
            return "the server has switched this booth's AI off (403). Ask your booth supplier."
        return f"the server refused ({e.code})"

    def refresh_soon(self) -> None:
        """Refresh the config in the background when it is older than CONFIG_TTL. Never blocks a screen."""
        if not self.active() or self.busy or self.clock() - self.cfg_t < CONFIG_TTL:
            return
        self.busy = True

        def run():
            try:
                self.fetch_config()
            except SupplierError as e:
                self.error = str(e)
                self.cfg_t = self.clock()
            except Exception as e:      # noqa: BLE001 - the booth must keep going
                self.error = f"unexpected problem ({type(e).__name__})"
                self.cfg_t = self.clock()
            finally:
                self.busy = False
        threading.Thread(target=run, daemon=True).start()

    def forget(self) -> None:
        with self.lock:
            self.cfg, self.wallet, self.cfg_t, self.error = None, None, -1e9, ""

    # -- the transport -----------------------------------------------------
    def wrap(self, req: urllib.request.Request):
        """Turn one provider request into the server's envelope. Returns the request to send, or None to pass through."""
        parts = urllib.parse.urlsplit(req.full_url)
        provider = PROVIDER_OF_HOST.get(parts.hostname or "")
        if provider is None:
            return None
        if parts.query:
            raise SupplierError("this AI request has a query string, which the server does not allow")
        body = req.data or b""
        if len(body) > MAX_BODY:
            raise SupplierError("this AI request is too large for the server")
        hdr = {k.lower(): v for k, v in req.header_items()}
        env = {"provider": provider, "method": req.get_method(), "path": parts.path,
               "part": getattr(_CTX, "part", None) or "aifun",
               "content_type": hdr.get("content-type", ""), "body_b64": base64.b64encode(body).decode("ascii")}
        if hdr.get("anthropic-version"):
            env["anthropic_version"] = hdr["anthropic-version"]
        return urllib.request.Request(self.base() + "/api/v1/ai", data=json.dumps(env).encode(), method="POST", headers={
            "Authorization": "Bearer " + self.tokens.get(), "Content-Type": "application/json", "User-Agent": "RNF-Booth"})


class _Resp:
    """Wraps the server's answer so the wallet header is noticed, whatever the booth does with the body."""

    def __init__(self, resp, sup):
        self._r, self._s = resp, sup
        sup.note_wallet(resp.headers)

    def __enter__(self):
        self._r.__enter__()
        return self

    def __exit__(self, *a):
        return self._r.__exit__(*a)

    def read(self, *a, **k):
        return self._r.read(*a, **k)

    def __getattr__(self, name):
        return getattr(self._r, name)


def urlopen(req, timeout=None):
    """Drop-in for urllib.request.urlopen() for the AI calls. Passes through when supplier mode is off."""
    sup = ACTIVE
    if sup is None or not isinstance(req, urllib.request.Request) or not sup.active():
        return urllib.request.urlopen(req, timeout=timeout)
    try:
        wrapped = sup.wrap(req)
    except SupplierError as e:
        raise urllib.error.URLError(str(e)) from None
    if wrapped is None:
        return urllib.request.urlopen(req, timeout=timeout)
    try:
        resp = urllib.request.urlopen(wrapped, timeout=timeout)
    except urllib.error.HTTPError as e:
        sup.note_wallet(e.headers)
        raise
    return _Resp(resp, sup)
