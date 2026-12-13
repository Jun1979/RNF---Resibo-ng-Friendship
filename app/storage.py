"""Saving the booth's pictures and videos on this PC's own drive (the owner turns it on; OFF by default).

Nothing here goes over the internet. The owner picks a folder (Browse in Admin > Storage, never a typed path),
gives each booth type its own share of the drive as a percentage, and sets how many days a file is kept.

Rules, in the order they are applied when a new file comes in:
1. Files older than the keep-for days are deleted (all booth types). 0 days = never deleted by age.
2. When a booth type would go over its own share, its OLDEST turns are deleted first to make room.
   One turn (for example the photo and the receipt of one customer) is always deleted together.
3. The drive always keeps a reserve free for Windows / Linux (see reserve_bytes). If saving would eat into it,
   the file is NOT saved and the admin sees "saving paused". The booth never deletes anything to fix a full drive
   caused by other programs.

Safety: only files the booth wrote itself are ever deleted: names like rnf-20261213-141530-0001-photo.jpg inside
<folder>/<booth type folder>/<YYYY-MM-DD>/. Links are not followed. Nothing else in the folder is touched, even when
the owner picks a folder that already holds other files.
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import sys
import threading
import time
from pathlib import Path

MODES = ("friendship", "event", "aifun", "video")
MODE_LABEL = {"friendship": "Friendship Receipt", "event": "Photo Strip", "aifun": "AI Photo", "video": "Video Guestbook"}
MODE_DIR = MODE_LABEL                       # folder name of each booth type inside the chosen folder
DEFAULT_LIMITS = {"friendship": 5, "event": 5, "aifun": 5, "video": 10}
MAX_PCT_EACH = 90                           # one booth type may get at most 90% of the drive
MAX_PCT_TOTAL = 90                          # all booth types together at most 90% of the drive
KEEP_MAX_DAYS = 3650
NEW_FOLDER = "RNF Booth Saves"              # name of the folder "Make a new folder here" creates
GB = 1024 ** 3
RESERVE_MIN = 1 * GB                        # always leave at least 1 GB free ...
RESERVE_PCT = 3                             # ... or 3% of the drive, whichever is bigger ...
RESERVE_MAX_PCT = 10                        # ... but never more than 10% of a (small) drive
CLEAN_EVERY = 600                           # seconds between automatic clean-ups (keep-for days)
PART_MAX_AGE = 3600                         # an unfinished ".part" file older than this is left-over junk

FILE_RE = re.compile(r"^rnf-\d{8}-\d{6}-\d{1,6}-[a-z][a-z0-9]{1,9}\.(jpg|png|gif|mp4|webm)(\.part)?$")
DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
EXTS = ("jpg", "png", "gif", "mp4", "webm")
KINDS_RE = re.compile(r"^[a-z][a-z0-9]{1,9}$")
_ABS_RE = re.compile(r"^([A-Za-z]:[\\/]|/)")

# folders the booth never writes into (the operating system and installed programs)
_DENY_POSIX = ("/bin", "/boot", "/dev", "/etc", "/lib", "/lib32", "/lib64", "/proc", "/run", "/sbin", "/sys",
               "/usr", "/var", "/snap")


def validate_folder_text(v: str) -> str:
    """Shape check only (used by the settings validator): empty = default folder, else an absolute local path."""
    if not v:
        return ""
    if any(ord(c) < 32 for c in v) or not _ABS_RE.match(v) or v.startswith(("\\\\", "//")):
        raise ValueError("save_folder: pick the folder with Browse")
    parts = re.split(r"[\\/]+", v)
    if ".." in parts:
        raise ValueError("save_folder: pick the folder with Browse")
    return v


def validate_limits(v) -> dict:
    """{booth type: whole percent 0-90}; together at most 90. A missing type keeps its default."""
    if not isinstance(v, dict):
        raise ValueError("save_limits: one percentage per booth type")
    out = dict(DEFAULT_LIMITS)
    for k, p in v.items():
        if k not in MODES:
            raise ValueError(f"save_limits: unknown booth type {k!r}")
        if isinstance(p, bool) or not isinstance(p, (int, float)) or p != p or not 0 <= p <= MAX_PCT_EACH:
            raise ValueError(f"save_limits: {MODE_LABEL[k]} must be 0 to {MAX_PCT_EACH} percent")
        if int(p) != p:
            raise ValueError(f"save_limits: {MODE_LABEL[k]} must be a whole percent")
        out[k] = int(p)
    if sum(out.values()) > MAX_PCT_TOTAL:
        raise ValueError(f"The storage limits add up to {sum(out.values())}%. Together they can be at most {MAX_PCT_TOTAL}% of the drive.")
    return out


def default_folder() -> Path:
    """Outside the booth's program folder, so a new install or update never deletes the saved files."""
    home = Path.home()
    pics = home / "Pictures"
    return (pics if pics.is_dir() else home) / NEW_FOLDER


def reserve_bytes(total: int) -> int:
    return int(min(max(RESERVE_MIN, total * RESERVE_PCT / 100), total * RESERVE_MAX_PCT / 100))


def _norm(p: str) -> str:
    return os.path.normcase(os.path.abspath(p)).rstrip("\\/") or os.sep


def denied_reason(path: str, program_dir: str | os.PathLike | None = None) -> str:
    """Why the booth refuses to save in this folder ("" = allowed)."""
    n = _norm(path)
    if program_dir:
        prog = _norm(str(program_dir))
        if n == prog or n.startswith(prog + os.sep):
            return "That folder is inside the booth's own program folder. A new install or update could delete the saved files there. Pick another folder."
    if sys.platform.startswith("win"):
        sysroot = os.environ.get("SystemRoot", r"C:\Windows")
        deny = [sysroot, os.environ.get("ProgramFiles", r"C:\Program Files"),
                os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"), os.environ.get("ProgramData", r"C:\ProgramData")]
        for d in deny:
            d = _norm(d)
            if n == d or n.startswith(d + os.sep):
                return "That is a Windows system folder. Pick a folder of your own, for example in Pictures or on a second drive."
    else:
        if n == "/":
            return "That is the top of the system drive. Pick a folder of your own (for example in your home folder or a USB drive)."
        for d in _DENY_POSIX:
            if n == d or n.startswith(d + "/"):
                return "That is a system folder. Pick a folder of your own (for example in your home folder or a USB drive)."
    return ""


def check_folder(path: str, program_dir=None, create: bool = False) -> str:
    """Raise ValueError (plain words) if the booth cannot save in this folder; returns the absolute path."""
    validate_folder_text(path)
    p = os.path.abspath(path)
    why = denied_reason(p, program_dir)
    if why:
        raise ValueError(why)
    if create:
        try:
            os.makedirs(p, exist_ok=True)
        except OSError as e:
            raise ValueError(f"The booth could not make that folder ({e.strerror or e}).") from None
    if not os.path.isdir(p):
        raise ValueError("That folder is not there any more (a USB drive may be unplugged). Pick it again with Browse.")
    test = os.path.join(p, f".rnf-write-test-{secrets.token_hex(4)}")
    try:
        with open(test, "wb") as f:
            f.write(b"ok")
        os.remove(test)
    except OSError:
        raise ValueError("The booth is not allowed to write in that folder. Pick another folder (for example in Pictures).") from None
    return p


# -- folder chooser (Admin > Storage > Browse) --------------------------------
def roots() -> list[dict]:
    """Starting places for the folder chooser: drives on Windows; home, Pictures and USB drives on Linux."""
    out: list[dict] = []
    seen = set()

    def add(label, path):
        if path and os.path.isdir(path) and _norm(path) not in seen:
            seen.add(_norm(path))
            out.append({"label": label, "path": os.path.abspath(path)})
    home = str(Path.home())
    add("Pictures", os.path.join(home, "Pictures"))
    add("Home", home)
    add("Desktop", os.path.join(home, "Desktop"))
    if sys.platform.startswith("win"):
        for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":     # A: and B: are skipped (old floppy letters can hang)
            d = f"{letter}:\\"
            try:
                if os.path.exists(d):
                    add(f"Drive {letter}:", d)
            except OSError:
                pass
    else:
        for base in ("/media", "/mnt", "/run/media"):
            try:
                for e in sorted(os.scandir(base), key=lambda e: e.name.lower()):
                    if e.is_dir(follow_symlinks=False):
                        if base != "/mnt" and e.name == os.path.basename(home):
                            for sub in sorted(os.scandir(e.path), key=lambda s: s.name.lower()):   # /media/<user>/<USB>
                                if sub.is_dir(follow_symlinks=False):
                                    add(f"USB: {sub.name}", sub.path)
                        else:
                            add(f"Drive: {e.name}", e.path)
            except OSError:
                pass
    return out


def list_folder(path: str | None, program_dir=None, limit: int = 300) -> dict:
    """One folder of the chooser: its sub-folders (names only), parent, and whether the booth may save there."""
    if not path:
        path = str(default_folder().parent)
    validate_folder_text(path)
    p = os.path.abspath(path)
    if not os.path.isdir(p):
        raise ValueError("That folder is not there any more. Pick another one.")
    names = []
    more = False
    try:
        for e in os.scandir(p):
            if e.name.startswith((".", "$")) or e.name in ("System Volume Information", "Recovery"):
                continue
            try:
                if not e.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if len(names) >= limit:
                more = True
                break
            names.append(e.name)
    except OSError:
        raise ValueError("The booth cannot open that folder. Pick another one.") from None
    names.sort(key=str.lower)
    parent = os.path.dirname(p.rstrip("\\/")) or p
    if parent == p or (sys.platform.startswith("win") and len(p) <= 3):
        parent = ""
    why = denied_reason(p, program_dir)
    return {"path": p, "parent": parent, "folders": names, "more": more, "allowed": not why, "why": why,
            "roots": roots(), "new_name": NEW_FOLDER, "has_new": os.path.isdir(os.path.join(p, NEW_FOLDER))}


def make_new_folder(parent: str, program_dir=None) -> str:
    """Make (or reuse) the "RNF Booth Saves" folder inside parent. The name is fixed: nothing is typed."""
    validate_folder_text(parent)
    p = os.path.abspath(parent)
    if not os.path.isdir(p):
        raise ValueError("That folder is not there any more. Pick another one.")
    target = os.path.join(p, NEW_FOLDER)
    why = denied_reason(target, program_dir)
    if why:
        raise ValueError(why)
    try:
        os.makedirs(target, exist_ok=True)
    except OSError:
        raise ValueError("The booth is not allowed to make a folder here. Pick another place (for example Pictures).") from None
    return target


# -- the saver -----------------------------------------------------------------
class Saver:
    """Writes the booth's files and keeps each booth type inside its share of the drive and its keep-for days."""

    def __init__(self, settings_get, *, program_dir=None, usage_fn=shutil.disk_usage, clock=time.time, sync=False,
                 note=None):
        self.settings_get = settings_get
        self.program_dir = program_dir
        self.usage_fn = usage_fn
        self.clock = clock
        self.sync = sync
        self.note = note                    # (kind, text) -> the watchdog journal; None in tests
        self.lock = threading.Lock()
        self.seq = 0
        self.last_error = ""                # last reason a file was not saved (owner only)
        self.last_saved = ""                # when the last file was saved (text)
        self.paused = ""                    # why saving is paused right now ("" = not paused)
        self.saved = {m: 0 for m in MODES}             # files saved since the booth started
        self.removed_old = {m: 0 for m in MODES}       # deleted because of the keep-for days
        self.removed_room = {m: 0 for m in MODES}      # deleted to make room inside the share
        self.skipped = 0
        self._last_clean = 0.0
        self._cleaning = False
        self._noted = ""

    # -- where ----------------------------------------------------------------
    def folder(self, s=None) -> Path:
        s = s or self.settings_get()
        return Path(s["save_folder"]) if s["save_folder"] else default_folder()

    def active_modes(self, s=None) -> list:
        """Booth types whose outputs are being saved now (saving on and a share above 0%)."""
        s = s or self.settings_get()
        if not s["save_enabled"]:
            return []
        return [m for m in MODES if s["save_limits"].get(m, 0) > 0]

    def _usage(self, path: Path):
        p = path
        while not p.exists() and p.parent != p:
            p = p.parent                     # the folder may not be made yet: measure the drive it will be on
        u = self.usage_fn(str(p))
        return int(u.total), int(u.free)

    # -- scanning (only the booth's own files) --------------------------------------
    def _scan(self, root: Path, mode: str) -> list:
        """[(mtime, size, path, turn)] of the booth's own files of one booth type, oldest first."""
        out = []
        base = root / MODE_DIR[mode]
        try:
            days = list(os.scandir(base))
        except OSError:
            return out
        for d in days:
            if not DAY_RE.match(d.name) or not d.is_dir(follow_symlinks=False):
                continue
            try:
                files = list(os.scandir(d.path))
            except OSError:
                continue
            for f in files:
                if not FILE_RE.match(f.name):
                    continue
                try:
                    if not f.is_file(follow_symlinks=False):
                        continue
                    st = f.stat(follow_symlinks=False)
                except OSError:
                    continue
                turn = os.path.join(d.path, "-".join(f.name.split("-")[:4]))     # rnf-<date>-<time>-<n>: one customer's turn
                out.append((st.st_mtime, st.st_size, f.path, turn))
        out.sort()
        return out

    @staticmethod
    def _remove(paths) -> int:
        n = 0
        for p in paths:
            try:
                os.remove(p)
                n += 1
            except OSError:
                pass
            try:
                os.rmdir(os.path.dirname(p))       # only succeeds when the day folder is now empty
            except OSError:
                pass
        return n

    def _expire(self, root: Path, s) -> None:
        """Delete files past the keep-for days, and unfinished .part files left by a power cut."""
        days = s["save_keep_days"]
        now = self.clock()
        for m in MODES:
            items = self._scan(root, m)
            junk = [p for (t, _z, p, _turn) in items if p.endswith(".part") and now - t > PART_MAX_AGE]
            self._remove(junk)
            if days > 0:
                old = [p for (t, _z, p, _turn) in items if not p.endswith(".part") and now - t > days * 86400]
                self.removed_old[m] += self._remove(old)

    def _make_room(self, root: Path, mode: str, need: int, budget: int) -> bool:
        """Delete the oldest whole turns of this booth type until `need` more bytes fit in its share."""
        items = [it for it in self._scan(root, mode) if not it[2].endswith(".part")]
        used = sum(z for (_t, z, _p, _turn) in items)
        if used + need <= budget:
            return True
        turns: dict = {}
        order = []
        for (_t, z, p, turn) in items:
            if turn not in turns:
                turns[turn] = []
                order.append(turn)
            turns[turn].append((p, z))
        for turn in order:
            if used + need <= budget:
                break
            files = turns[turn]
            self.removed_room[mode] += self._remove([p for p, _z in files])
            used -= sum(z for _p, z in files)
        return used + need <= budget

    # -- saving ------------------------------------------------------------------
    def save(self, mode: str, files: list, when=None) -> None:
        """files = [(kind, ext, bytes or a function that returns bytes)]. Runs in the background (inline in tests);
        never raises: a saving problem must never stop a customer's turn."""
        s = self.settings_get()
        if mode not in self.active_modes(s) or not files:
            return
        when = when or time.localtime(self.clock())

        def work():
            try:
                with self.lock:
                    self._save(mode, files, when, s)
            except Exception as e:      # noqa: BLE001 - never stop the booth over a saving problem
                self._fail(f"{MODE_LABEL[mode]} not saved: {e}")
        if self.sync:
            work()
        else:
            threading.Thread(target=work, daemon=True).start()

    def _fail(self, msg: str, paused: str = "") -> None:
        self.last_error = msg[:240]
        self.skipped += 1
        self.paused = paused
        key = paused or msg
        if self.note and key != self._noted:          # one journal line per new problem, not one per customer
            self._noted = key
            try:
                self.note("storage", msg[:200])
            except Exception:      # noqa: BLE001
                pass

    def _save(self, mode, files, when, s):
        root = self.folder(s)
        try:
            check_folder(str(root), self.program_dir, create=not s["save_folder"])
        except ValueError as e:
            self._fail(f"Saving is paused: {e}", paused="folder")
            return
        blobs = []
        for kind, ext, data in files:
            if not KINDS_RE.match(kind) or ext not in EXTS:
                continue
            raw = data() if callable(data) else data
            if raw:
                blobs.append((kind, ext, bytes(raw)))
        if not blobs:
            return
        need = sum(len(b) for _k, _e, b in blobs)
        self._expire(root, s)
        self._last_clean = self.clock()
        total, free = self._usage(root)
        budget = int(total * s["save_limits"][mode] / 100)
        if need > budget:
            self._fail(f"{MODE_LABEL[mode]} not saved: one turn ({need // 1024} KB) is bigger than its whole share. Raise its % in Admin > Storage.")
            return
        if not self._make_room(root, mode, need, budget):
            self._fail(f"{MODE_LABEL[mode]} not saved: the booth could not free room in its share.")
            return
        total, free = self._usage(root)
        reserve = reserve_bytes(total)
        if free - need < reserve:
            self._fail(f"Saving is paused: the drive is almost full ({free // (1024 * 1024)} MB free). The booth keeps "
                       f"{reserve // (1024 * 1024)} MB free for the computer itself. Free some space or lower the limits.",
                       paused="full")
            return
        day = root / MODE_DIR[mode] / time.strftime("%Y-%m-%d", when)
        day.mkdir(parents=True, exist_ok=True)
        self.seq = (self.seq % 999_999) + 1
        stem = f"rnf-{time.strftime('%Y%m%d-%H%M%S', when)}-{self.seq:04d}"
        for kind, ext, raw in blobs:
            final = day / f"{stem}-{kind}.{ext}"
            part = final.with_name(final.name + ".part")
            with open(part, "wb") as f:
                f.write(raw)
                f.flush()
                try:
                    os.fsync(f.fileno())
                except OSError:
                    pass
            os.replace(part, final)
            self.saved[mode] += 1
        self.last_saved = time.strftime("%d %b %H:%M:%S", time.localtime(self.clock()))
        self.paused = ""
        self.last_error = ""
        self._noted = ""

    # -- clean-up -------------------------------------------------------------------
    def clean(self, s=None) -> None:
        """Keep-for days now (Admin "Clean up now", start-up and every few minutes)."""
        s = s or self.settings_get()
        root = self.folder(s)
        with self.lock:
            if root.is_dir():
                self._expire(root, s)
                # a share that was lowered: bring each booth type back inside it
                total, _free = self._usage(root)
                for m in MODES:
                    if s["save_limits"].get(m, 0) > 0:
                        self._make_room(root, m, 0, int(total * s["save_limits"][m] / 100))
            self._last_clean = self.clock()

    def maybe_clean(self) -> None:
        """Called by the booth's tick: a clean-up in the background every CLEAN_EVERY seconds while saving is on."""
        s = self.settings_get()
        if not s["save_enabled"] or self._cleaning or (self._last_clean and self.clock() - self._last_clean < CLEAN_EVERY):
            return
        self._cleaning = True
        self._last_clean = self.clock()

        def work():
            try:
                self.clean(s)
            except Exception:      # noqa: BLE001
                pass
            finally:
                self._cleaning = False
        if self.sync:
            work()
        else:
            threading.Thread(target=work, daemon=True).start()

    # -- what the admin sees ------------------------------------------------------------
    def status(self, s=None) -> dict:
        s = s or self.settings_get()
        root = self.folder(s)
        folder_error = ""
        if s["save_folder"]:
            try:
                check_folder(str(root), self.program_dir)
            except ValueError as e:
                folder_error = str(e)
        else:
            why = denied_reason(str(root), self.program_dir)
            folder_error = why
        try:
            total, free = self._usage(root)
        except OSError:
            total, free = 0, 0
            folder_error = folder_error or "The booth cannot read the drive of that folder."
        reserve = reserve_bytes(total) if total else 0
        modes = {}
        booth_bytes = 0
        for m in MODES:
            items = [it for it in self._scan(root, m) if not it[2].endswith(".part")] if root.is_dir() else []
            used = sum(z for (_t, z, _p, _turn) in items)
            turns = len({it[3] for it in items})
            booth_bytes += used
            pct = s["save_limits"].get(m, 0)
            limit = int(total * pct / 100)
            avg = used // turns if turns else 0
            room = max(0, min(limit - used, free - reserve))
            modes[m] = {"label": MODE_LABEL[m], "pct": pct, "limit": limit, "used": used, "files": len(items), "turns": turns,
                        "avg": avg, "fits_more": (room // avg) if avg else None,
                        "oldest": time.strftime("%d %b %Y", time.localtime(items[0][0])) if items else "",
                        "saved": self.saved[m], "removed_old": self.removed_old[m], "removed_room": self.removed_room[m]}
        assigned = sum(s["save_limits"].get(m, 0) for m in MODES)
        # what the drive can really give the booth now: the free space plus the booth's own files, minus the reserve
        room_pct = int(max(0, free + booth_bytes - reserve) * 100 // total) if total else 0
        max_pct = min(MAX_PCT_TOTAL, room_pct)
        warnings = []
        on = bool(s["save_enabled"])
        if on and folder_error:
            warnings.append({"level": "bad", "text": "Saving is paused: " + folder_error})
        if total and free < reserve:
            warnings.append({"level": "bad", "text": f"The drive is almost full: {fmt_bytes(free)} free. The booth keeps {fmt_bytes(reserve)} "
                             "free for the computer, so saving is paused until you free some space."})
        elif total and free < reserve * 2:
            warnings.append({"level": "warn", "text": f"The drive is getting full: {fmt_bytes(free)} free."})
        if total and assigned > room_pct:
            warnings.append({"level": "warn", "text": f"Your limits add up to {assigned}%, but this drive only has room for about {room_pct}% now "
                             f"(free space plus the booth's own files, keeping {fmt_bytes(reserve)} free). Saving pauses when the drive is "
                             "almost full. Lower the limits or free some space."})
        for m in MODES:
            d = modes[m]
            if on and d["pct"] and d["limit"] and d["used"] >= d["limit"] * 0.9:
                warnings.append({"level": "warn", "text": f"{d['label']} is at {int(d['used'] * 100 // d['limit'])}% of its share. "
                                 f"The oldest {d['label']} files are deleted to make room for new ones."})
        if on and self.paused == "" and self.last_error:
            warnings.append({"level": "warn", "text": self.last_error})
        return {"folder": str(root), "default_folder": str(default_folder()), "custom": bool(s["save_folder"]),
                "folder_error": folder_error, "total": total, "free": free, "reserve": reserve,
                "booth_bytes": booth_bytes, "assigned": assigned, "room_pct": room_pct, "max_pct": max_pct,
                "left_pct": max(0, max_pct - assigned), "modes": modes, "warnings": warnings,
                "paused": self.paused, "last_error": self.last_error, "last_saved": self.last_saved,
                "active": self.active_modes(s), "skipped": self.skipped,
                "max_each": MAX_PCT_EACH, "max_total": MAX_PCT_TOTAL, "keep_max": KEEP_MAX_DAYS}


def fmt_bytes(n: int) -> str:
    n = max(0, int(n))
    for unit, size in (("GB", GB), ("MB", 1024 ** 2), ("KB", 1024)):
        if n >= size:
            v = n / size
            return f"{v:.1f} {unit}" if v < 100 else f"{v:.0f} {unit}"
    return f"{n} bytes"
