"""Video guestbook: the guest's short video greeting, kept in RAM and shared over the booth's own Wi-Fi.

How it works:
  * the touch screen (Chromium) records the video with the camera and microphone (MediaRecorder) and sends
    the finished file to the kiosk server on 127.0.0.1
  * the booth keeps it in memory only (VideoStore) behind a long random link, and shows a QR code for it
  * the phone opens the link on the share server (copy_share.py, booth Wi-Fi address only): it can watch
    the video and save it. The link works only while the QR screen is up, and for a few downloads
  * when ffmpeg is installed and a RAM folder exists (/dev/shm on Linux), the video is turned into an MP4
    that every phone can play and save (H.264 + AAC, "faststart"). Without it the video is shared as recorded.

Privacy rules (by design):
  * nothing is recorded before the guest taps Start recording
  * never written to disk: the store is RAM only, and the ffmpeg step works in a RAM folder that is
    deleted right after; on a PC without a RAM folder the ffmpeg step is skipped
  * a restart, Done on the QR screen, or the end of the QR screen wipes the video
"""
from __future__ import annotations

import math
import os
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

MAX_HARD = 80_000_000           # bytes: no video is ever bigger than this, whatever the settings say
MAX_ITEMS = 6                   # videos kept at the same time (older ones are dropped)
MAX_TOTAL = 240_000_000         # bytes of video kept at the same time
CONVERT_TIMEOUT = 60            # seconds the ffmpeg step may take; after that the recorded file is used as it is
CTYPE = {"mp4": "video/mp4", "webm": "video/webm"}


def sniff(data: bytes) -> str | None:
    """What kind of video file this is, from its first bytes (never from what the sender says)."""
    if len(data) < 16:
        return None
    if data[:4] == b"\x1a\x45\xdf\xa3":                    # Matroska / WebM
        return "webm"
    if data[4:8] == b"ftyp":                               # MP4 / ISO media
        return "mp4"
    return None


def max_bytes(seconds: int) -> int:
    """Biggest upload accepted for a video of this length (about 1.5 MB a second plus room for the start)."""
    return min(MAX_HARD, 4_000_000 + int(seconds) * 1_500_000)


def ffmpeg_path() -> str | None:
    return shutil.which("ffmpeg")


def ram_dir() -> str | None:
    """A folder that lives in memory, so the video is never written to the disk while it is converted."""
    d = "/dev/shm"
    return d if os.path.isdir(d) and os.access(d, os.W_OK) else None


def can_convert() -> bool:
    return bool(ffmpeg_path() and ram_dir())


def convert_args(ffmpeg: str, src: str, dst: str, kind: str, seconds: int) -> list[str]:
    """Fixed ffmpeg command (no text from the guest or the owner goes in it, only the two temp file names)."""
    args = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-i", src, "-t", str(int(seconds) + 1)]
    if kind == "mp4":
        args += ["-c:v", "copy", "-c:a", "aac", "-b:a", "128k"]   # picture already H.264: keep it; sound as AAC for iPhones
    else:
        args += ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "24", "-pix_fmt", "yuv420p",
                 "-vf", "scale='min(1280,iw)':-2", "-c:a", "aac", "-b:a", "128k"]
    return args + ["-map_metadata", "-1", "-movflags", "+faststart", dst]


def to_mp4(data: bytes, kind: str, seconds: int, *, ffmpeg: str | None = None, tmp: str | None = None,
           timeout: float = CONVERT_TIMEOUT) -> tuple[bytes, str, str]:
    """(video bytes, kind, note). Turns the recording into a phone-friendly MP4 cut at `seconds` + 1 when ffmpeg
    and a RAM folder are there; otherwise (or when it fails) gives back the recording unchanged and says why."""
    ffmpeg = ffmpeg or ffmpeg_path()
    tmp = tmp or ram_dir()
    if not ffmpeg:
        return data, kind, "ffmpeg is not installed, so the video is shared as recorded"
    if not tmp:
        return data, kind, "no memory folder for ffmpeg on this PC, so the video is shared as recorded"
    try:
        with tempfile.TemporaryDirectory(dir=tmp, prefix="rnfv-") as d:
            src, dst = str(Path(d) / f"in.{kind}"), str(Path(d) / "out.mp4")
            with open(src, "wb") as f:
                f.write(data)
            r = subprocess.run(convert_args(ffmpeg, src, dst, kind, seconds), capture_output=True, timeout=timeout,
                               stdin=subprocess.DEVNULL)
            out = Path(dst).read_bytes() if r.returncode == 0 and os.path.isfile(dst) else b""
            if len(out) > 1000 and sniff(out) == "mp4":
                return out, "mp4", ""
            why = (r.stderr or b"").decode("utf-8", "replace").strip().splitlines()
            return data, kind, "ffmpeg could not convert it" + (f" ({why[-1][:120]})" if why else "")
    except subprocess.TimeoutExpired:
        return data, kind, f"ffmpeg took longer than {int(timeout)} s, so the video is shared as recorded"
    except OSError as e:
        return data, kind, f"ffmpeg could not run ({e.strerror or e})"


class VideoStore:
    """Videos in RAM, each behind a long random link that works for a short time and a few downloads."""

    def __init__(self, max_items: int = MAX_ITEMS, max_total: int = MAX_TOTAL, clock=time.monotonic):
        self.max_items = max_items
        self.max_total = max_total
        self.max_downloads = 5
        self.clock = clock
        self.lock = threading.Lock()
        self.items: dict[str, dict] = {}

    def set_limits(self, max_downloads: int) -> None:
        with self.lock:
            self.max_downloads = int(max_downloads)

    def _purge(self) -> None:
        now = self.clock()
        for t in [t for t, v in self.items.items() if v["exp"] < now]:
            del self.items[t]

    def add(self, data: bytes, kind: str, seconds: float) -> str:
        if kind not in CTYPE or sniff(data) != kind or len(data) > MAX_HARD:
            raise ValueError("bad video")
        with self.lock:
            self._purge()
            while self.items and (len(self.items) >= self.max_items
                                  or sum(len(v["data"]) for v in self.items.values()) + len(data) > self.max_total):
                del self.items[min(self.items, key=lambda t: self.items[t]["exp"])]      # drop the oldest
            token = secrets.token_urlsafe(18)                 # 24 characters, about 144 random bits
            self.items[token] = {"data": data, "kind": kind, "exp": self.clock() + float(seconds), "n": 0}
            return token

    def exists(self, token: str) -> bool:
        with self.lock:
            self._purge()
            return token in self.items

    def info(self, token: str):
        """(size, kind) or None. Does not count as a download."""
        with self.lock:
            self._purge()
            v = self.items.get(token)
            return (len(v["data"]), v["kind"]) if v else None

    def get(self, token: str, count: bool = False):
        """(bytes, kind) or None. count=True for a new download (Save video), refused once the download limit
        is used up; playing on the page and the rest of a download already started stay free until the link ends."""
        with self.lock:
            self._purge()
            v = self.items.get(token)
            if v is None:
                return None
            if count:
                if v["n"] >= self.max_downloads:
                    return None
                v["n"] += 1
            return v["data"], v["kind"]

    def downloads_left(self, token: str) -> int:
        with self.lock:
            v = self.items.get(token)
            return max(0, self.max_downloads - v["n"]) if v else 0

    def remaining(self, token: str) -> int:
        with self.lock:
            self._purge()
            v = self.items.get(token)
            return max(0, math.ceil(v["exp"] - self.clock())) if v else 0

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


def parse_range(header: str | None, size: int):
    """(start, end) for a single "bytes=a-b" range, None when there is no usable Range header,
    or "bad" for a range the file cannot satisfy (answer 416)."""
    if not header or not header.startswith("bytes=") or "," in header:
        return None
    a, _, b = header[6:].strip().partition("-")
    try:
        if a == "":                                        # the last N bytes
            n = int(b)
            if n <= 0:
                return "bad"
            return max(0, size - n), size - 1
        start = int(a)
        end = int(b) if b else size - 1
    except ValueError:
        return None
    if start < 0 or start >= size or end < start:
        return "bad"
    return start, min(end, size - 1)
