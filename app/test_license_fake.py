"""Test helper: an in-process stand-in for the BynAI license server (servers/generic/index.php).

It signs with a throw-away key using plain Python (no extra packages), so the tests can run on any PC.
It follows the same rules as the real server: 1 key = 1 computer, the term starts at the first
activation, turned-off and expired keys are refused. Used only by tests, never by the app."""
import base64
import datetime as dt
import hashlib
import secrets


def _mods(bl):
    return bl._N, bl._GX, bl._GY


def _der_int(v: int) -> bytes:
    b = v.to_bytes((v.bit_length() + 8) // 8 or 1, "big")
    return b"\x02" + bytes([len(b)]) + b


def make_key(bl):
    """(private int, public PEM)"""
    n, gx, gy = _mods(bl)
    d = secrets.randbelow(n - 1) + 1
    x = bl._jmul(d, (gx, gy))
    zinv = pow(x[2], bl._P - 2, bl._P)
    ax, ay = x[0] * zinv * zinv % bl._P, x[1] * zinv * zinv * zinv % bl._P
    der = bl._SPKI_P256 + b"\x04" + ax.to_bytes(32, "big") + ay.to_bytes(32, "big")
    b64 = base64.b64encode(der).decode()
    pem = "-----BEGIN PUBLIC KEY-----\n" + b64[:64] + "\n" + b64[64:] + "\n-----END PUBLIC KEY-----\n"
    return d, pem


def sign(bl, d: int, msg: bytes) -> str:
    n, gx, gy = _mods(bl)
    e = int.from_bytes(hashlib.sha256(msg).digest(), "big")
    while True:
        k = secrets.randbelow(n - 1) + 1
        r = bl._affine_x(bl._jmul(k, (gx, gy))) % n
        if not r:
            continue
        s = pow(k, n - 2, n) * (e + r * d) % n
        if s:
            break
    body = _der_int(r) + _der_int(s)
    return base64.b64encode(b"\x30" + bytes([len(body)]) + body).decode()


class FakeServer:
    def __init__(self, bl, cfg):
        self.bl, self.cfg = bl, cfg
        self.d, self.pem = make_key(bl)
        self.licenses, self.acts = {}, {}
        self.calls = 0
        self.offline = False

    def add(self, tier, days=365, addons=(), client="Test Venue", active=True, key=None):
        key = key or secrets.token_hex(12).upper()
        self.licenses[key] = {"client_name": client, "tier": tier, "addons": list(addons), "duration_days": days,
                              "expires_at": "never" if days == 0 else "pending", "issued_at": "2026-12-01T00:00:00+08:00",
                              "is_active": active}
        return key

    def post(self, url, body, timeout):
        self.calls += 1
        if self.offline:
            raise self.bl.LicenseError("Could not reach the BynAI license server. Check the internet connection and try again.")
        key, mid = body.get("license_key", ""), body.get("machine_id", "")
        lic = self.licenses.get(key)
        if lic is None:
            return 404, {"valid": False, "message": "Invalid license key."}
        if not lic["is_active"]:
            return 403, {"valid": False, "message": "This license was turned off. Contact BynAI."}
        if self.acts.get(key) not in (None, mid):
            return 403, {"valid": False, "message": "This license is already activated on another computer. Contact BynAI to move it."}
        if lic["expires_at"] == "pending":
            lic["expires_at"] = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=lic["duration_days"])).replace(microsecond=0).isoformat()
        if lic["expires_at"] != "never" and dt.datetime.fromisoformat(lic["expires_at"]) < dt.datetime.now(dt.timezone.utc):
            return 403, {"valid": False, "message": "This license has expired. Renew it, then try again."}
        self.acts[key] = mid
        rec = {"license_key": key, "machine_id": mid, "tier": lic["tier"], "addons": sorted(lic["addons"]),
               "client_name": lic["client_name"], "expires_at": lic["expires_at"], "issued_at": lic["issued_at"]}
        rec["signature"] = sign(self.bl, self.d, self.bl.payload(self.cfg, rec))
        return 200, dict(rec, valid=True)
