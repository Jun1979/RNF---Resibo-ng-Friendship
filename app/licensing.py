"""RNF license key (offline, tied to one booth computer).

The owner types the key once in Admin > System > License while the booth is online. After that the license is
checked offline with the public key below. The license sets the booth type (Friendship Receipt, Photo Strip, or
both), the same way an installer's edition.lock does; the license wins when both are present because it is signed.
Without a license the booth works as before."""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import bynai_license as bl

PUBLIC_KEY_PEM = (
    "-----BEGIN PUBLIC KEY-----\n"
    "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAEqGTY18DvrEMwj6vayKnJjt5Q/zXf\n"
    "b4IwK67L7FKrjLWJzO7vH8qvb33aSEez/3Zz3TqDh7XmSe4jndwKJGG/KQ==\n"
    "-----END PUBLIC KEY-----\n"
)

CFG = bl.LicenseConfig(
    app="rnf", app_name="Resibo ng Friendship", key_prefix="RNF-",
    server_url="https://bynai.xyz/license/rnf/index.php",
    public_key_pem=PUBLIC_KEY_PEM,
    tiers={"friendship": "Friendship Receipt", "event": "Photo Strip", "both": "Friendship Receipt and Photo Strip"},
    addons={},
)

LicenseError = bl.LicenseError
_cache: dict = {}
_lock = threading.Lock()


def path(data_dir) -> str:
    return str(Path(data_dir) / "license.json")


def _sig(p: str):
    try:
        st = os.stat(p)
        return st.st_mtime_ns, st.st_size
    except OSError:
        return None


def current(data_dir) -> dict:
    """The license, checked offline. Cached per file change and per hour: the kiosk asks for settings often."""
    p = path(data_dir)
    sig, hour = _sig(p), int(time.time() // 3600)
    with _lock:
        hit = _cache.get(p)
        if hit and hit[0] == sig and hit[1] == hour:
            return dict(hit[2])
    res = bl.status(CFG, p, touch=sig is not None)
    with _lock:
        _cache[p] = (_sig(p), hour, dict(res))
    return res


def forget_cache() -> None:
    with _lock:
        _cache.clear()


def activate(data_dir, key: str) -> dict:
    try:
        return bl.activate(CFG, path(data_dir), key)
    finally:
        forget_cache()


def refresh(data_dir) -> dict:
    try:
        return bl.refresh(CFG, path(data_dir))
    finally:
        forget_cache()


def remove(data_dir) -> None:
    bl.remove(path(data_dir))
    forget_cache()


def edition_from(st: dict) -> str | None:
    """friendship / event / both from a valid license, else None."""
    return st["tier"] if st.get("licensed") and st.get("tier") in CFG.tiers else None
