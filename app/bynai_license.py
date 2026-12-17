"""BynAI license check: offline, tied to one computer, standard library only.

How it works
  * The buyer types a license key once, while online. The app sends the key and this computer's
    machine ID to the BynAI license server. The server answers with the license details and an
    ECDSA (P-256, SHA-256) signature over them, made with a private key that never leaves the server.
  * The answer is saved in a small file. Every later check is offline: the app verifies the signature
    with the PUBLIC key built into the app, checks that the machine ID is this computer's and that the
    license has not expired. Editing the file, copying it to another computer or moving the clock back
    makes the check fail.
  * The app can check a license but can never make one.

This file is the same in every BynAI app that uses it. Each app passes its own LicenseConfig."""
from __future__ import annotations

import base64
import binascii
import datetime as _dt
import hashlib
import json
import os
import platform
import re
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

VERSION = "1"
ALLOW_LOCAL_HTTP = False    # tests only (code, not a setting): lets the simulation use a local test server

# --------------------------------------------------------------------------------------------
# ECDSA P-256 signature check (pure Python, verify only). Curve constants from FIPS 186-4.
# --------------------------------------------------------------------------------------------
_P = 0xFFFFFFFF00000001000000000000000000000000FFFFFFFFFFFFFFFFFFFFFFFF
_A = _P - 3
_B = 0x5AC635D8AA3A93E7B3EBBD55769886BC651D06B0CC53B0F63BCE3C3E27D2604B
_N = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
_GX = 0x6B17D1F2E12C4247F8BCE6E563A440F277037D812DEB33A0F4A13945D898C296
_GY = 0x4FE342E2FE1A7F9B8EE7EB4A7C0F9E162BCE33576B315ECECBB6406837BF51F5


def _on_curve(x: int, y: int) -> bool:
    return 0 <= x < _P and 0 <= y < _P and (y * y - (x * x * x + _A * x + _B)) % _P == 0


def _jdouble(p):
    x, y, z = p
    if y == 0 or z == 0:
        return (0, 1, 0)
    ysq = y * y % _P
    s = 4 * x * ysq % _P
    zz = z * z % _P
    m = 3 * (x - zz) * (x + zz) % _P          # a = -3
    nx = (m * m - 2 * s) % _P
    ny = (m * (s - nx) - 8 * ysq * ysq) % _P
    nz = 2 * y * z % _P
    return (nx, ny, nz)


def _jadd(p, q):
    if p[2] == 0:
        return q
    if q[2] == 0:
        return p
    x1, y1, z1 = p
    x2, y2, z2 = q
    z1z1 = z1 * z1 % _P
    z2z2 = z2 * z2 % _P
    u1 = x1 * z2z2 % _P
    u2 = x2 * z1z1 % _P
    s1 = y1 * z2 * z2z2 % _P
    s2 = y2 * z1 * z1z1 % _P
    if u1 == u2:
        return _jdouble(p) if s1 == s2 else (0, 1, 0)
    h = (u2 - u1) % _P
    r = (s2 - s1) % _P
    hh = h * h % _P
    hhh = h * hh % _P
    v = u1 * hh % _P
    nx = (r * r - hhh - 2 * v) % _P
    ny = (r * (v - nx) - s1 * hhh) % _P
    nz = h * z1 * z2 % _P
    return (nx, ny, nz)


def _jmul(k: int, pt):
    res = (0, 1, 0)
    add = (pt[0], pt[1], 1)
    while k:
        if k & 1:
            res = _jadd(res, add)
        add = _jdouble(add)
        k >>= 1
    return res


def _affine_x(p):
    if p[2] == 0:
        return None
    zinv = pow(p[2], _P - 2, _P)
    return p[0] * zinv * zinv % _P


_SPKI_P256 = bytes.fromhex("3059301306072a8648ce3d020106082a8648ce3d030107034200")


def public_point(pem: str | bytes):
    """(x, y) from a P-256 public key in PEM (SubjectPublicKeyInfo) form. Raises ValueError."""
    if isinstance(pem, bytes):
        pem = pem.decode("ascii", "strict")
    body = "".join(l.strip() for l in pem.strip().splitlines() if l and not l.startswith("-----"))
    try:
        der = base64.b64decode(body, validate=True)
    except (binascii.Error, ValueError) as e:
        raise ValueError("public key is not valid base64") from e
    if len(der) != 91 or not der.startswith(_SPKI_P256) or der[26] != 4:
        raise ValueError("public key is not an uncompressed P-256 key")
    x = int.from_bytes(der[27:59], "big")
    y = int.from_bytes(der[59:91], "big")
    if not _on_curve(x, y):
        raise ValueError("public key is not on the curve")
    return (x, y)


def _der_sig(sig: bytes):
    """(r, s) from a DER ECDSA signature, strict. Raises ValueError."""
    def need(cond):
        if not cond:
            raise ValueError("bad signature encoding")
    need(len(sig) >= 8 and sig[0] == 0x30 and sig[1] == len(sig) - 2)
    i = 2
    out = []
    for _ in range(2):
        need(i + 2 <= len(sig) and sig[i] == 0x02)
        ln = sig[i + 1]
        i += 2
        need(1 <= ln <= 33 and i + ln <= len(sig))
        v = sig[i:i + ln]
        need(not (v[0] & 0x80))                               # no negative numbers
        need(not (ln > 1 and v[0] == 0 and not (v[1] & 0x80)))  # minimal length
        out.append(int.from_bytes(v, "big"))
        i += ln
    need(i == len(sig))
    return out[0], out[1]


def verify(pem: str | bytes, message: bytes, sig_b64: str) -> bool:
    """True when sig_b64 (base64 DER) is a valid ECDSA P-256/SHA-256 signature of message."""
    try:
        q = public_point(pem)
        raw = base64.b64decode(_pad_b64(sig_b64), validate=True)
        r, s = _der_sig(raw)
    except (ValueError, binascii.Error, TypeError):
        return False
    if not (1 <= r < _N and 1 <= s < _N):
        return False
    e = int.from_bytes(hashlib.sha256(message).digest(), "big")
    w = pow(s, _N - 2, _N)
    u1 = e * w % _N
    u2 = r * w % _N
    pt = _jadd(_jmul(u1, (_GX, _GY)), _jmul(u2, q))
    x = _affine_x(pt)
    return x is not None and x % _N == r


def _pad_b64(s: str) -> str:
    s = str(s).strip().replace("-", "+").replace("_", "/")
    return s + "=" * (-len(s) % 4)


# --------------------------------------------------------------------------------------------
# Machine ID
# --------------------------------------------------------------------------------------------
def _windows_guid() -> str:
    try:
        import winreg  # type: ignore
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography",
                            0, winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0)) as k:
            return str(winreg.QueryValueEx(k, "MachineGuid")[0]).strip()
    except Exception:
        return ""


def _mac_uuid() -> str:
    try:
        out = subprocess.run(["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"], capture_output=True,
                             text=True, timeout=5).stdout
        m = re.search(r'"IOPlatformUUID"\s*=\s*"([^"]+)"', out)
        return m.group(1) if m else ""
    except Exception:
        return ""


def machine_id(app_tag: str) -> str:
    """64 hex characters that stay the same on this computer. Different apps get different IDs."""
    system = platform.system()
    hw = ""
    if system == "Windows":
        hw = _windows_guid()
    elif system == "Darwin":
        hw = _mac_uuid()
    else:
        for path in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
            try:
                with open(path, encoding="ascii", errors="ignore") as f:
                    hw = f.read().strip()
                if hw:
                    break
            except OSError:
                continue
    parts = ["bynai-machine-v1", app_tag, system, platform.machine(), hw or platform.node()]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def short_machine_id(mid: str) -> str:
    """The form shown on screen: 4 groups of 4, enough for support to find the PC."""
    return "-".join(mid[i:i + 4] for i in range(0, 16, 4)).upper()


# --------------------------------------------------------------------------------------------
# Config, saved state, activation, offline check
# --------------------------------------------------------------------------------------------
class LicenseError(Exception):
    """A message that is safe to show to the user."""


@dataclass
class LicenseConfig:
    app: str                      # short id, e.g. "pbss" (also the server folder name)
    app_name: str                 # e.g. "BynAI PBSS"
    key_prefix: str               # shown before the key, e.g. "PBSS-"
    server_url: str               # https://.../license/<app>/index.php
    public_key_pem: str           # the server's public key, built into the app
    tiers: dict = field(default_factory=dict)    # tier id -> label
    addons: dict = field(default_factory=dict)   # add-on id -> label

    @property
    def sig_prefix(self) -> str:
        return f"BYNAI-{self.app.upper()}-LIC-v1|"


REQUIRED = ("license_key", "machine_id", "tier", "addons", "client_name", "expires_at", "issued_at")
CLOCK_SLACK = 2 * 86400            # the clock may be up to 2 days behind the last time we saw


def clean_key(cfg: LicenseConfig, raw: str) -> str:
    k = str(raw or "").strip().upper()
    if k.startswith(cfg.key_prefix.upper()):
        k = k[len(cfg.key_prefix):]
    k = re.sub(r"[\s-]", "", k)
    if not re.fullmatch(r"[A-F0-9]{24}", k):
        raise LicenseError("That does not look like a license key. Check the letters and numbers and try again.")
    return k


def display_key(cfg: LicenseConfig, k: str) -> str:
    return cfg.key_prefix + "-".join(k[i:i + 4] for i in range(0, len(k), 4))


def masked_key(cfg: LicenseConfig, k: str) -> str:
    return cfg.key_prefix + "XXXX-" * 5 + k[-4:] if len(k) >= 4 else ""


def payload(cfg: LicenseConfig, d: dict) -> bytes:
    addons = ",".join(sorted(str(a) for a in (d.get("addons") or [])))
    parts = [str(d["license_key"]), str(d["machine_id"]), str(d["tier"]), addons,
             str(d["client_name"]), str(d["expires_at"]), str(d["issued_at"])]
    return (cfg.sig_prefix + "|".join(parts)).encode("utf-8")


def _parse_time(s: str):
    s = str(s).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    t = _dt.datetime.fromisoformat(s)
    if t.tzinfo is None:
        t = t.replace(tzinfo=_dt.timezone.utc)
    return t.timestamp()


def _check(cfg: LicenseConfig, d: dict, mid: str, now: float) -> tuple[bool, str]:
    if not isinstance(d, dict) or any(k not in d for k in REQUIRED) or not isinstance(d.get("addons"), list):
        return False, "The saved license is incomplete. Activate the key again."
    if not verify(cfg.public_key_pem, payload(cfg, d), str(d.get("signature", ""))):
        return False, "The saved license is not genuine (it was changed). Activate the key again."
    if d["machine_id"] != mid:
        return False, "This license belongs to another computer."
    if cfg.tiers and d["tier"] not in cfg.tiers:
        return False, "The license is for a plan this version does not know. Update the app."
    if d["expires_at"] != "never":
        try:
            exp = _parse_time(d["expires_at"])
        except ValueError:
            return False, "The saved license has a bad expiry date. Activate the key again."
        if now > exp:
            return False, "The license expired on " + str(d["expires_at"])[:10] + ". Renew it, then press Refresh."
    seen = d.get("_last_seen")
    if isinstance(seen, (int, float)) and now + CLOCK_SLACK < seen:
        return False, "The computer clock is set earlier than before. Fix the date and time."
    return True, ""


def _read(path: str) -> dict | None:
    try:
        with open(path, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


def _write(path: str, d: dict) -> None:
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".license-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=1, sort_keys=True)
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


def status(cfg: LicenseConfig, path: str, now: float | None = None, touch: bool = True) -> dict:
    """The license as checked right now, fully offline. Never raises.

    Returns dict: licensed (bool), tier, tier_label, addons (list), client_name, expires_at,
    days_left (int|None), key (masked), machine (short ID), message."""
    now = time.time() if now is None else now
    mid = machine_id(cfg.app)
    out = {"licensed": False, "tier": "", "tier_label": "", "addons": [], "client_name": "", "expires_at": "",
           "days_left": None, "key": "", "machine": short_machine_id(mid), "message": "No license yet."}
    d = _read(path)
    if d is None:
        return out
    ok, why = _check(cfg, d, mid, now)
    out["message"] = why
    if not ok:
        return out
    days = None
    if d["expires_at"] != "never":
        days = int((_parse_time(d["expires_at"]) - now) // 86400)
    out.update(licensed=True, tier=d["tier"], tier_label=cfg.tiers.get(d["tier"], d["tier"]),
               addons=[a for a in d["addons"] if isinstance(a, str)], client_name=str(d["client_name"]),
               expires_at=str(d["expires_at"]), days_left=days, key=masked_key(cfg, str(d["license_key"])),
               message="Licensed.")
    seen = d.get("_last_seen")
    if touch and (not isinstance(seen, (int, float)) or now - seen > 3600):
        d["_last_seen"] = max(now, seen if isinstance(seen, (int, float)) else 0)
        try:
            _write(path, d)
        except OSError:
            pass
    return out


def _post(url: str, body: dict, timeout: float) -> tuple[int, dict]:
    if not url.startswith("https://") and not (ALLOW_LOCAL_HTTP and url.startswith("http://127.0.0.1:")):
        raise LicenseError("The license server address must start with https://.")
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                 headers={"Content-Type": "application/json", "Accept": "application/json",
                                          "User-Agent": "BynAI-License/" + VERSION})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            code, raw = r.status, r.read(65536)
    except urllib.error.HTTPError as e:
        code, raw = e.code, e.read(65536)
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise LicenseError("Could not reach the BynAI license server. Check the internet connection and try again.") from e
    try:
        d = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise LicenseError("The license server gave an answer this app cannot read. Try again later.") from None
    return code, d if isinstance(d, dict) else {}


def activate(cfg: LicenseConfig, path: str, raw_key: str, app_version: str = "", timeout: float = 20.0) -> dict:
    """Activate (or refresh) a key on this computer, online. Saves the signed answer. Raises LicenseError."""
    key = clean_key(cfg, raw_key)
    mid = machine_id(cfg.app)
    ver = re.sub(r"[^0-9A-Za-z._-]", "", str(app_version))[:20]
    code, d = _post(cfg.server_url + "?action=activate", {"license_key": key, "machine_id": mid, "app_version": ver}, timeout)
    if code != 200 or d.get("valid") is not True:
        msg = str(d.get("message") or "The license server refused the key.")
        raise LicenseError(re.sub(r"[\x00-\x1f\x7f]", " ", msg)[:240])
    rec = {k: d.get(k) for k in REQUIRED}
    rec["signature"] = d.get("signature", "")
    if rec["license_key"] != key or rec["machine_id"] != mid:
        raise LicenseError("The license server answered for a different key or computer. Nothing was saved.")
    if not isinstance(rec["addons"], list):
        raise LicenseError("The license server answer is incomplete. Nothing was saved.")
    ok, why = _check(cfg, rec, mid, time.time())
    if not ok:
        raise LicenseError("The license server answer did not pass the check (" + why + ") Nothing was saved.")
    rec["_last_seen"] = time.time()
    _write(path, rec)
    return status(cfg, path, touch=False)


def refresh(cfg: LicenseConfig, path: str, app_version: str = "", timeout: float = 20.0) -> dict:
    """Ask the server again for the saved key (after a renewal). Keeps the old file if it fails."""
    d = _read(path)
    if not d or not isinstance(d.get("license_key"), str):
        raise LicenseError("There is no saved license to refresh. Type the key first.")
    return activate(cfg, path, d["license_key"], app_version, timeout)


def remove(path: str) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
