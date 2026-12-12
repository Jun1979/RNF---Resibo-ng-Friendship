"""QR Ph payment (cashless) for the booth: the customer scans a QR code with GCash, Maya or any bank app.

Two services:
  * "simulate": no account and no internet. The QR code says TEST ONLY and nothing can really pay it. The owner
    marks it paid with the "Simulate: customer paid" button in the hidden screen (Ctrl+Shift+Alt+S).
  * "paymongo": PayMongo QR Ph (https://docs.paymongo.com/docs/payment-acceptance-qr-ph-api):
      1. POST /v1/payment_intents       amount in centavos, currency PHP, payment_method_allowed ["qrph"]
      2. POST /v1/payment_methods       type "qrph", expiry_seconds (60 to 9000)
      3. POST /v1/payment_intents/{id}/attach   -> next_action.code.image_url = the QR picture (base64)
      4. GET  /v1/payment_intents/{id}  status "succeeded" = paid. After the code expires unpaid the intent
         goes back to "awaiting_payment_method".
    The booth asks (polls) for the status, so the mini PC needs no public address or webhook.

Money safety:
  * Every QR code made is written to a small ledger file (data/qrpay_ledger.json) BEFORE it is shown.
  * A payment is credited at most once: the ledger entry moves from "pending" to "paid" under a lock, and only
    a "pending" entry can be credited. A payment seen twice (or after a restart) is never credited twice.
  * A QR the customer walked away from is still watched until a little after it expires, so a late payment
    becomes booth credit instead of being lost. Pending entries are watched again after a restart.
  * The paid amount and currency are checked against what the QR was made for.
  * The secret key is only read by the server. It never goes to settings.json, the browser or the logs.
"""
from __future__ import annotations

import base64
import binascii
import datetime as dt
import io
import json
import os
import re
import secrets
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from PIL import Image

API = "https://api.paymongo.com"
HOST = "api.paymongo.com"
PROVIDERS = ("simulate", "paymongo")
PROVIDER_LABEL = {"simulate": "Test mode (no account, nothing is charged)", "paymongo": "PayMongo QR Ph"}
MIN_PESOS = 1                       # PayMongo: QR Ph minimum is PHP 1.00
MAX_PESOS = 1000                    # the booth's own price limit
LEDGER_KEEP = 300                   # how many old entries the ledger keeps
GRACE = 180                         # seconds a QR is still watched after it expired (a payment can land late)
FAST, SLOW = 3.0, 15.0              # seconds between checks: QR on the screen / QR the customer left
_KEY_RE = re.compile(r"^sk_(test|live)_[A-Za-z0-9]{10,120}$")


class PayError(Exception):
    """Safe to show to the owner (never holds the key)."""


# ---------------------------------------------------------------------------- key store
def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
            f.flush()
            os.fsync(f.fileno())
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


def _has_keys(d: dict) -> bool:
    k = d.get("keys")
    return isinstance(k, dict) and any(isinstance(v, str) and v for v in k.values())


def check_key(key: str) -> str:
    """The cleaned secret key, or ValueError with a message the owner understands."""
    if not isinstance(key, str):
        raise ValueError("key must be text")
    key = key.strip()
    if key.startswith("pk_"):
        raise ValueError("This is the PUBLIC key (pk_...). The booth needs the SECRET key (sk_test_... or sk_live_...).")
    if not _KEY_RE.fullmatch(key):
        raise ValueError("That does not look like a PayMongo secret key. It starts with sk_test_ or sk_live_.")
    return key


class KeyStore:
    """The PayMongo secret key in its own file (plus a spare copy outside the booth folder, like the AI keys)."""

    def __init__(self, path, backup_dir=None):
        import keyvault
        self.path = Path(path)
        self.files = keyvault.Mirrored(self.path, backup_dir, _has_keys, _atomic_write)

    def _read(self) -> dict:
        d = self.files.read()
        return d if isinstance(d.get("keys"), dict) else {"keys": {}}

    def get(self) -> str:
        k = self._read()["keys"].get("paymongo", "")
        return k if isinstance(k, str) else ""

    def has_key(self) -> bool:
        return bool(self.get())

    def is_test(self) -> bool:
        return self.get().startswith("sk_test_")

    def ends_with(self) -> str:
        import keyvault
        return keyvault.ends_with(self.get())

    def set(self, key: str) -> None:
        if isinstance(key, str) and not key.strip():
            self.clear()
            return
        key = check_key(key)
        self.files.write({"keys": {"paymongo": key}})

    def clear(self) -> None:
        self.files.remove()


# ---------------------------------------------------------------------------- services
class Charge:
    def __init__(self, ref: str, png: bytes, amount: int, expiry: int, test: bool):
        self.ref, self.png, self.amount, self.expiry, self.test = ref, png, amount, expiry, test


def _clean_png(raw: bytes) -> bytes:
    """Re-draw the QR picture so only a plain PNG ever reaches the screen."""
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except Exception:      # noqa: BLE001
        raise PayError("PayMongo sent a QR picture the booth cannot read") from None
    if not (60 <= img.width <= 3000 and 60 <= img.height <= 3000):
        raise PayError("PayMongo sent a QR picture of an odd size")
    img = img.convert("RGB")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def decode_image_url(v) -> bytes:
    """next_action.code.image_url: base64, with or without a data:image/...;base64, prefix."""
    if not isinstance(v, str) or not v:
        raise PayError("PayMongo did not send a QR picture")
    if v.startswith("data:"):
        if ";base64," not in v[:64]:
            raise PayError("PayMongo sent a QR picture in an unknown form")
        v = v.split(",", 1)[1]
    if len(v) > 4_000_000:
        raise PayError("PayMongo sent a QR picture that is too big")
    try:
        raw = base64.b64decode(v, validate=False)
    except (binascii.Error, ValueError):
        raise PayError("PayMongo sent a QR picture the booth cannot read") from None
    return _clean_png(raw)


class Simulated:
    """No account, no internet. Nothing can pay these codes for real; the owner marks one paid by hand."""
    name = "simulate"

    def __init__(self):
        self.paid: set = set()
        self.lock = threading.Lock()

    def create(self, amount: int, description: str, expiry: int) -> Charge:
        import qr as qr_mod
        ref = "sim_" + secrets.token_hex(8)
        img = qr_mod.qr_image("RNF BOOTH TEST PAYMENT - NOT A REAL QR - P" + str(amount) + " - " + ref, scale=8, border=3, ecc="M")
        buf = io.BytesIO()
        img.convert("RGB").save(buf, "PNG")
        return Charge(ref, buf.getvalue(), amount, expiry, True)

    def mark_paid(self, ref: str) -> None:
        with self.lock:
            self.paid.add(ref)

    def status(self, ref: str, amount: int) -> str:
        with self.lock:
            return "paid" if ref in self.paid else "pending"


class PayMongo:
    name = "paymongo"

    def __init__(self, key: str, base_url: str | None = None, timeout: float = 10.0):
        self.key = key
        self.base = (base_url or API).rstrip("/")
        self.timeout = timeout

    def _call(self, method: str, path: str, attrs: dict | None = None) -> dict:
        auth = base64.b64encode((self.key + ":").encode()).decode()
        data = json.dumps({"data": {"attributes": attrs}}).encode() if attrs is not None else None
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Authorization": "Basic " + auth, "Accept": "application/json",
                                              "Content-Type": "application/json", "User-Agent": "RNF-booth"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                body = r.read(6_000_000)
        except urllib.error.HTTPError as e:
            raise PayError(self._why(e)) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise PayError("cannot reach PayMongo (no internet?)") from None
        try:
            d = json.loads(body)
        except ValueError:
            raise PayError("PayMongo sent an answer the booth cannot read") from None
        if not isinstance(d, dict) or not isinstance(d.get("data"), dict):
            raise PayError("PayMongo sent an answer the booth cannot read")
        return d["data"]

    def _why(self, e: urllib.error.HTTPError) -> str:
        detail = ""
        try:
            errs = json.loads(e.read(20000)).get("errors") or []
            if errs and isinstance(errs[0], dict):
                detail = str(errs[0].get("detail") or errs[0].get("code") or "")
        except Exception:      # noqa: BLE001
            pass
        detail = detail.replace(self.key, "***")[:200] if detail else ""
        if e.code == 401:
            return "PayMongo did not accept the secret key (401). Check that you pasted the whole secret key."
        if e.code in (403,):
            return "PayMongo refused (403). QR Ph may not be turned on for your account yet. " + detail
        return f"PayMongo answered {e.code}" + (": " + detail if detail else "")

    def check(self) -> tuple:
        """Is the key accepted? Asks for a payment number that does not exist: 404 = key OK, 401 = key refused.
        Makes nothing and charges nothing."""
        auth = base64.b64encode((self.key + ":").encode()).decode()
        req = urllib.request.Request(self.base + "/v1/payment_intents/pi_00000000rnfkeycheck", method="GET",
                                     headers={"Authorization": "Basic " + auth, "Accept": "application/json", "User-Agent": "RNF-booth"})
        kind = "TEST key: QR codes can be made but nobody can pay them. Use the LIVE key to sell." if self.key.startswith("sk_test_") \
            else "LIVE key: real money."
        try:
            with urllib.request.urlopen(req, timeout=self.timeout):
                return True, "PayMongo accepted the key. " + kind
        except urllib.error.HTTPError as e:
            if e.code in (404, 400):
                return True, "PayMongo accepted the key. " + kind
            if e.code == 401:
                return False, "PayMongo did not accept the key (401). Paste the whole secret key again."
            return False, f"PayMongo answered {e.code}. Try again later."
        except (urllib.error.URLError, TimeoutError, OSError):
            return False, "Cannot reach PayMongo (no internet?)"

    def create(self, amount: int, description: str, expiry: int) -> Charge:
        pi = self._call("POST", "/v1/payment_intents", {
            "amount": int(amount) * 100, "currency": "PHP", "payment_method_allowed": ["qrph"],
            "description": description[:200], "capture_type": "automatic"})
        pid = pi.get("id")
        a = pi.get("attributes") or {}
        if not isinstance(pid, str) or not pid.startswith("pi_"):
            raise PayError("PayMongo did not give a payment number")
        pm = self._call("POST", "/v1/payment_methods", {"type": "qrph", "expiry_seconds": int(expiry)})
        pmid = pm.get("id")
        if not isinstance(pmid, str) or not pmid:
            raise PayError("PayMongo did not make the QR payment method")
        att = {"payment_method": pmid}
        if isinstance(a.get("client_key"), str):
            att["client_key"] = a["client_key"]
        done = self._call("POST", f"/v1/payment_intents/{pid}/attach", att)
        na = (done.get("attributes") or {}).get("next_action") or {}
        code = na.get("code") if isinstance(na, dict) else None
        png = decode_image_url((code or {}).get("image_url") if isinstance(code, dict) else None)
        return Charge(pid, png, int(amount), int(expiry), self.key.startswith("sk_test_"))

    def status(self, ref: str, amount: int) -> str:
        """"paid" | "pending" | "expired" | "mismatch" (paid, but not the amount the QR was made for)."""
        if not re.fullmatch(r"pi_[A-Za-z0-9]{6,64}", ref or ""):
            raise PayError("bad payment number")
        pi = self._call("GET", f"/v1/payment_intents/{ref}")
        a = pi.get("attributes") or {}
        st = a.get("status")
        if st == "succeeded":
            if a.get("amount") != int(amount) * 100 or str(a.get("currency", "PHP")).upper() != "PHP":
                return "mismatch"
            return "paid"
        if st == "awaiting_payment_method" and a.get("last_payment_error"):
            return "expired"
        return "pending"


# ---------------------------------------------------------------------------- ledger + watcher
def _now_text() -> str:
    return dt.datetime.now().strftime("%d %b %H:%M:%S")


class Manager:
    """Makes QR codes, keeps the ledger and watches unpaid codes. on_paid(ref, pesos) is called once per payment."""

    def __init__(self, path, on_paid, *, clock=time.time, sync=False):
        self.path = Path(path)
        self.on_paid = on_paid
        self.clock = clock
        self.sync = sync                    # tests: check inline instead of in a thread
        self.lock = threading.Lock()
        self.busy = False
        self.gateways: dict = {}            # ref -> service object (simulated codes live only in RAM)
        self.sim = Simulated()
        self.last_error = ""
        self.d = {"entries": []}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(raw, dict) and isinstance(raw.get("entries"), list):
                self.d["entries"] = [e for e in raw["entries"] if isinstance(e, dict) and isinstance(e.get("ref"), str)]
        except (OSError, ValueError):
            pass
        for e in self.d["entries"]:          # after a restart: simulated codes cannot be paid any more
            if e.get("status") == "pending" and e.get("service") == "simulate":
                e["status"] = "expired"
        self._next: dict = {}               # ref -> when to check it next (clock)
        self.focus = None                   # the ref on the customer's screen (checked more often)

    def _save(self):
        self.d["entries"] = self.d["entries"][-LEDGER_KEEP:]
        try:
            _atomic_write(self.path, self.d)
        except OSError as e:
            self.last_error = f"cannot save the payment list: {e.strerror}"

    def _entry(self, ref):
        for e in self.d["entries"]:
            if e["ref"] == ref:
                return e
        return None

    def create(self, gateway, amount: int, description: str, expiry: int) -> Charge:
        """Make a QR code (may take a few seconds: call WITHOUT the booth lock)."""
        if isinstance(amount, bool) or not isinstance(amount, int) or not MIN_PESOS <= amount <= MAX_PESOS:
            raise PayError(f"amount must be P{MIN_PESOS} to P{MAX_PESOS}")
        ch = gateway.create(amount, description, expiry)
        now = self.clock()
        with self.lock:
            self.d["entries"].append({"ref": ch.ref, "service": gateway.name, "test": ch.test, "pesos": amount,
                                      "made": _now_text(), "made_t": now, "expires_t": now + ch.expiry,
                                      "status": "pending", "paid_at": ""})
            self.gateways[ch.ref] = gateway
            self._next[ch.ref] = now + FAST
            self._save()
        return ch

    def pending_refs(self) -> list:
        with self.lock:
            return [e["ref"] for e in self.d["entries"] if e["status"] == "pending"]

    def _credit(self, ref: str, why: str = "") -> int:
        """Move ONE pending entry to paid. Returns the pesos credited (0 if it was not pending)."""
        with self.lock:
            e = self._entry(ref)
            if e is None or e["status"] != "pending":
                return 0
            e["status"] = "paid"
            e["paid_at"] = _now_text()
            if why:
                e["note"] = why
            self._save()
            pesos = int(e["pesos"])
        self.on_paid(ref, pesos)
        return pesos

    def _set(self, ref: str, status: str, note: str = "") -> None:
        with self.lock:
            e = self._entry(ref)
            if e is not None and e["status"] == "pending":
                e["status"] = status
                if note:
                    e["note"] = note
                self._save()

    def simulate_paid(self, ref: str) -> int:
        """Owner's test button: only for a code made in test mode or with a PayMongo TEST key. Never a live code."""
        with self.lock:
            e = self._entry(ref)
            if e is None or e["status"] != "pending":
                raise PayError("there is no unpaid test QR code to mark as paid")
            if not e.get("test"):
                raise PayError("this is a LIVE PayMongo code: only a real payment can pay it")
        if e.get("service") == "simulate":
            self.sim.mark_paid(ref)
        return self._credit(ref, "marked paid with the test button")

    def check_due(self, gateway_for, force: str | None = None) -> None:
        """Called about once a second. Checks the codes that are due, in a background thread (never blocks)."""
        now = self.clock()
        with self.lock:
            if self.busy:
                return
            due = []
            for e in self.d["entries"]:
                if e["status"] != "pending":
                    continue
                ref = e["ref"]
                if now > e.get("expires_t", 0) + GRACE:
                    due.append((ref, e["pesos"], e.get("service"), True))      # one last look, then expired
                elif ref == force or now >= self._next.get(ref, 0):
                    due.append((ref, e["pesos"], e.get("service"), False))
            if not due:
                return
            for ref, *_ in due:
                self._next[ref] = now + (FAST if ref == self.focus else SLOW)
            self.busy = True

        def work():
            try:
                for ref, pesos, service, last in due:
                    gw = self.gateways.get(ref) or gateway_for(service)
                    if gw is None:
                        if last:
                            self._set(ref, "expired", "not checked (service no longer set up)")
                        continue
                    try:
                        st = gw.status(ref, int(pesos))
                        self.last_error = ""
                    except PayError as e:
                        self.last_error = str(e)
                        if last and now > self._entry_expiry(ref) + GRACE * 20:
                            self._set(ref, "expired", "could not be checked for a long time: look in the PayMongo dashboard")
                        continue
                    if st == "paid":
                        self._credit(ref)
                    elif st == "mismatch":
                        self._set(ref, "check", "PayMongo shows a different amount: look in the PayMongo dashboard")
                    elif st == "expired" or last:
                        self._set(ref, "expired")
            finally:
                with self.lock:
                    self.busy = False
        if self.sync:
            work()
        else:
            threading.Thread(target=work, daemon=True).start()

    def _entry_expiry(self, ref) -> float:
        with self.lock:
            e = self._entry(ref)
            return e.get("expires_t", 0) if e else 0

    def status_of(self, ref) -> str:
        with self.lock:
            e = self._entry(ref)
            return e["status"] if e else ""

    def cancel(self, ref) -> None:
        """The customer left the QR screen. The code is still watched until it expires (a late payment = credit)."""
        with self.lock:
            if self.focus == ref:
                self.focus = None

    def recent(self, n: int = 15) -> list:
        with self.lock:
            out = []
            for e in reversed(self.d["entries"][-n:]):
                out.append({"made": e.get("made", ""), "pesos": e.get("pesos", 0), "status": e.get("status", ""),
                            "paid_at": e.get("paid_at", ""), "test": bool(e.get("test")),
                            "ref_end": e["ref"][-6:], "note": e.get("note", "")})
            return out

    def totals(self) -> dict:
        with self.lock:
            live = sum(int(e["pesos"]) for e in self.d["entries"] if e["status"] == "paid" and not e.get("test"))
            test = sum(int(e["pesos"]) for e in self.d["entries"] if e["status"] == "paid" and e.get("test"))
            return {"live_pesos": live, "test_pesos": test}
