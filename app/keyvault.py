"""Saved API keys survive a reinstall, a fresh copy of the booth or a new booth folder.

Each key file lives in the booth's data folder (data/aifun_key.json, data/vision_key.json). When the booth runs
for real (not in the tests), a second copy of each file is kept in the computer user's own folder, outside the
booth folder:
  * Windows: %LOCALAPPDATA%\\RNF-keys
  * other systems: ~/.config/rnf-keys
  * RNF_KEY_DIR in the environment overrides both
If the data folder loses a key (new install, a new edition folder, a fresh clone, a cleaned-up folder), the copy is
put back on the next read, so the owner does not have to make and paste a new key. Removing a key in Admin removes
both copies. Both files are written owner-only where the system supports it; keys never go to settings.json or to
the browser.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Callable

ENV = "RNF_KEY_DIR"


def default_dir() -> Path | None:
    """Where the second copy goes for a real booth. None when no user folder is known."""
    env = os.environ.get(ENV, "").strip()
    if env:
        return Path(env)
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        return Path(base) / "RNF-keys" if base else None
    try:
        return Path.home() / ".config" / "rnf-keys"
    except RuntimeError:            # no home folder known
        return None


def _load(path: Path | None):
    if path is None:
        return None
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


class Mirrored:
    """A key file plus an optional copy outside the booth folder.

    has_keys(d) says whether a loaded file holds any key; writer(path, d) writes one file atomically.
    The booth's own file always wins; the outside copy only fills in when the booth's file has no key."""

    def __init__(self, path, backup_dir, has_keys: Callable[[dict], bool], writer: Callable[[Path, dict], None]):
        self.path = Path(path)
        self.copy = Path(backup_dir) / self.path.name if backup_dir else None
        self.has_keys, self.writer = has_keys, writer
        self.restored = False           # True once a key came back from the outside copy (shown in Admin)
        self.sync()

    def sync(self) -> None:
        """A key saved before this copy existed (or by an older version) is copied out once."""
        if self.copy is None:
            return
        d = _load(self.path)
        if d is not None and self.has_keys(d) and _load(self.copy) != d:
            try:
                self.writer(self.copy, d)
            except OSError:
                pass

    def read(self) -> dict:
        d = _load(self.path)
        if d is not None and self.has_keys(d):
            return d
        c = _load(self.copy)
        if c is not None and self.has_keys(c):
            try:
                self.writer(self.path, c)       # put the key back into the booth's own folder
            except OSError:
                pass
            self.restored = True
            return c
        return d if d is not None else {}

    def write(self, d: dict) -> None:
        self.writer(self.path, d)
        if self.copy is not None:
            try:
                self.writer(self.copy, d)
            except OSError:
                pass                            # the booth's own file is saved; the copy is a spare

    def remove(self) -> None:
        for p in (self.path, self.copy):
            if p is None:
                continue
            try:
                p.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                if p == self.path:
                    raise


def ends_with(key: str) -> str:
    """The last 4 characters, so the owner can see which key is saved without the key itself."""
    return key[-4:] if isinstance(key, str) and len(key) >= 12 else ""
