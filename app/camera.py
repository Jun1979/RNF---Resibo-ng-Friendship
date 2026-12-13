"""Camera sources for the booth.

Sources (settings "camera.source"):
  fake              animated test pattern (no hardware; used in tests / demo)
  index:N           OpenCV device index N
  dev:/dev/videoN   OpenCV V4L2 device
  gphoto:auto       DSLR / mirrorless camera through the gphoto2 program (Linux). Live view only for now.
  file:<path>       video file (testing only; not selectable from the admin)

A background thread keeps the newest frame, so the live preview and the
capture never wait on each other. Frames are JPEG bytes (preview) or PIL
images (capture). Nothing is written to disk.
"""
from __future__ import annotations

import io
import math
import os
import sys
import threading
import time

from PIL import Image, ImageDraw, ImageFont

os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")     # OpenCV prints a warning for every camera number that does not exist
PREVIEW_SIZE = (640, 480)
BLACK_MEAN = 10.0         # a picture this dark AND this flat (BLACK_FLAT) is a webcam sending black, not a dark room:
BLACK_FLAT = 4.0          # a dark room still shows some detail and noise, a stuck webcam gives one even colour
BLACK_SECONDS = 4.0       # that long without a real picture = restart the camera (setting "camera_black_seconds")
STREAM_WAIT = 60.0        # the live view keeps waiting this long for a camera that is restarting, then ends
STALE_SECONDS = 6.0        # no new picture for this long = the camera froze (the read thread is stuck)
FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


class CameraError(RuntimeError):
    pass


# Which way the camera's picture is turned before anything uses it (setting "camera_orientation").
# Some webcams send their picture upside down through the DirectShow route the booth uses on Windows
# (the Windows Camera app turns it back by itself, OpenCV does not). The owner picks the fix in Admin > Camera.
ORIENTATIONS = {
    "none": None,                                   # as the camera sends it (default)
    "rot180": Image.Transpose.ROTATE_180,           # upside down: turn it half way round
    "flipv": Image.Transpose.FLIP_TOP_BOTTOM,       # upside down AND left/right swapped: flip top to bottom only
    "rot90": Image.Transpose.ROTATE_270,            # turn a quarter to the right (PIL turns counter-clockwise)
    "rot270": Image.Transpose.ROTATE_90,            # turn a quarter to the left
}


def orient(img: Image.Image, how: str) -> Image.Image:
    """The camera picture turned the way the owner chose (unknown values leave it as it is)."""
    op = ORIENTATIONS.get(how or "none")
    return img.transpose(op) if op is not None else img


def is_dead_black(fr) -> bool:
    """True for a picture that is black and flat (a webcam that stopped giving a real picture).
    fr: an OpenCV/numpy picture or a PIL image. A dark room is not dead black: it still has detail."""
    try:
        if isinstance(fr, Image.Image):
            from PIL import ImageStat
            im = fr.convert("L")
            im.thumbnail((160, 160))
            st = ImageStat.Stat(im)
            return st.mean[0] < BLACK_MEAN and st.stddev[0] < BLACK_FLAT
        small = fr[::8, ::8]
        return float(small.mean()) < BLACK_MEAN and float(small.std()) < BLACK_FLAT
    except Exception:      # noqa: BLE001
        return False


def _release(cap):
    try:
        cap.release()
    except Exception:      # noqa: BLE001
        pass


def _release_after(thread, cap, wait: float = 120.0):
    """Release a camera whose read thread is stuck, only after that thread has finished. If it never finishes,
    the camera is left alone (a leaked handle is better than a crash)."""
    thread.join(timeout=wait)
    if not thread.is_alive():
        _release(cap)


class FakeCamera:
    """Animated test pattern with a moving 'face' so preview/capture can be checked."""

    kind = "fake"

    def __init__(self, size=PREVIEW_SIZE):
        self.size = size
        self.t0 = time.monotonic()
        self.n = 0

    def start(self):
        return self

    def stop(self):
        pass

    def frame(self) -> Image.Image:
        w, h = self.size
        t = time.monotonic() - self.t0
        self.n += 1
        img = Image.new("RGB", (w, h))
        px = img.load()
        for y in range(0, h):
            g = int(60 + 120 * y / h)
            for x in range(0, w, 4):
                c = (g, int(90 + 100 * x / w), 200 - g // 2)
                for dx in range(4):
                    if x + dx < w:
                        px[x + dx, y] = c
        d = ImageDraw.Draw(img)
        cx = w / 2 + math.sin(t * 1.3) * w * 0.18
        cy = h / 2 + math.cos(t * 0.9) * h * 0.08
        r = h * 0.28
        d.ellipse([cx - r, cy - r * 1.15, cx + r, cy + r * 1.15], fill=(236, 190, 150),
                  outline=(80, 50, 30), width=4)
        for sx in (-1, 1):
            ex = cx + sx * r * 0.4
            d.ellipse([ex - 14, cy - r * 0.25 - 14, ex + 14, cy - r * 0.25 + 14], fill="white",
                      outline="black", width=2)
            d.ellipse([ex - 6, cy - r * 0.25 - 6, ex + 6, cy - r * 0.25 + 6], fill="black")
        d.arc([cx - r * 0.5, cy, cx + r * 0.5, cy + r * 0.6], 20, 160, fill=(150, 40, 40), width=6)
        try:
            f = ImageFont.truetype(FONT_PATH, 22)
        except OSError:
            f = ImageFont.load_default()
        d.text((12, 10), f"TEST PATTERN  {t:5.1f}s", fill="white", font=f)
        return img


class OpenCVCamera:
    """USB webcam (or video file) through OpenCV, read by a background thread."""

    def __init__(self, source: str, size=PREVIEW_SIZE):
        self.source = source
        self.kind = "opencv"
        self.size = size
        self.cap = None
        self.lock = threading.Lock()
        self.latest = None
        self.stamp = time.monotonic()           # when the newest picture arrived (a frozen camera stops updating it)
        self.stop_flag = threading.Event()
        self.thread = None
        self.error = ""
        self.is_file = source.startswith("file:")
        self.black_seconds = BLACK_SECONDS      # 0 = never restart for a black picture
        self.good = False                       # True once a real (not black) picture came

    def _open(self, mjpg: bool = False):
        import cv2
        s = self.source
        if s.startswith("index:"):
            # Windows: DirectShow opens webcams faster and more reliably than the default backend
            cap = (cv2.VideoCapture(int(s[6:]), cv2.CAP_DSHOW) if sys.platform == "win32"
                   else cv2.VideoCapture(int(s[6:])))
        elif s.startswith("dev:"):
            cap = cv2.VideoCapture(s[4:], cv2.CAP_V4L2)
        elif s.startswith("file:"):
            cap = cv2.VideoCapture(s[5:])
        else:
            raise CameraError(f"unknown camera source {s!r}")
        if not cap.isOpened():
            raise CameraError("camera could not be opened")
        if not self.is_file:
            if mjpg:        # many USB webcams give black or slow pictures at 720p in raw mode; MJPG is the reliable one
                cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 1280)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 720)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
        return cap

    @staticmethod
    def _bright(fr) -> float:
        try:
            return float(fr.mean())
        except Exception:      # noqa: BLE001
            return 255.0

    def _warm_up(self, cap, budget=2.5):
        """Webcams often send a few black frames while the sensor wakes up. Skip them (a really dark room is accepted)."""
        t0, last, n = time.monotonic(), None, 0
        while time.monotonic() - t0 < budget:
            ok, fr = cap.read()
            if not ok:
                time.sleep(0.05)
                continue
            last, n = fr, n + 1
            if n >= 3 and self._bright(fr) > 6:
                break
        return last

    def start(self):
        modes = (True, False) if (sys.platform == "win32" and not self.is_file) else (False,)
        fr = None
        for mjpg in modes:
            self.cap = self._open(mjpg)
            fr = self.cap.read()[1] if self.is_file else self._warm_up(self.cap)
            if fr is not None and (self.is_file or self._bright(fr) > 6 or mjpg is False):
                break
            self.cap.release()               # black in MJPG: try the plain mode once
            fr = None
        if fr is None:
            if self.cap is not None:
                self.cap.release()
            raise CameraError("camera opened but gives no picture")
        self.latest = fr
        self.stamp = time.monotonic()
        self.good = self.is_file or not is_dead_black(fr)
        self.thread = threading.Thread(target=self._loop, args=(self.cap,), daemon=True)
        self.thread.start()
        return self

    def _loop(self, cap):
        import cv2
        fails = 0
        black_since = None
        while not self.stop_flag.is_set():
            ok, fr = cap.read()
            if self.stop_flag.is_set():
                return
            if not ok:
                if self.is_file:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    fails += 1
                    if fails > 5:
                        self.error = "video file has no frames"
                        return
                    continue
                fails += 1
                if fails > 50:
                    self.error = "camera stopped responding (unplugged or asleep?)"
                    return
                time.sleep(0.05)
                continue
            fails = 0
            if not self.is_file:
                if is_dead_black(fr):
                    now = time.monotonic()
                    black_since = black_since or now
                    if self.black_seconds and now - black_since >= self.black_seconds:
                        self.error = "camera picture went black"       # Preview restarts the camera
                        return
                else:
                    black_since = None
                    self.good = True
            with self.lock:
                self.latest = fr
                self.stamp = time.monotonic()
            if self.is_file:
                time.sleep(1 / 25)

    def stop(self):
        self.stop_flag.set()
        t = self.thread
        if t:
            t.join(timeout=2)
        cap, self.cap = self.cap, None
        if cap is not None:
            if t is not None and t.is_alive():
                # the driver is stuck inside read(). Releasing it now, while read() still runs, can crash the whole
                # program on Windows, so release it later from the side, once read() has returned (never at the same time)
                threading.Thread(target=_release_after, args=(t, cap), daemon=True).start()
            else:
                _release(cap)

    def frame(self) -> Image.Image:
        if self.error:
            raise CameraError(self.error)
        with self.lock:
            fr, stamp = self.latest, self.stamp
        if fr is None:
            raise CameraError("no frame yet")
        if not self.is_file and time.monotonic() - stamp > STALE_SECONDS:
            raise CameraError("camera stopped sending pictures")       # Preview closes it and reopens on the next request
        import cv2
        return Image.fromarray(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB))


class GPhotoCamera:
    """A DSLR or mirrorless camera through `gphoto2 --capture-movie --stdout` (the camera's live view as an MJPEG stream).
    UNVERIFIED on a real camera: live view support, picture size and whether the camera stays awake depend on the model
    (see gphoto.org/proj/libgphoto2/support.php). Live-view pictures are smaller than the camera's full photos."""
    kind = "gphoto"
    MAX_BUFFER = 8_000_000

    def __init__(self, source: str = "gphoto:auto", binary: str = "gphoto2"):
        self.source, self.binary = source, binary
        self.proc = None
        self.thread = None
        self.lock = threading.Lock()
        self.latest = None
        self.error = ""
        self.stop_flag = threading.Event()

    def start(self):
        import subprocess
        try:
            self.proc = subprocess.Popen([self.binary, "--stdout", "--capture-movie"], stdout=subprocess.PIPE,
                                         stderr=subprocess.DEVNULL)
        except FileNotFoundError:
            raise CameraError("gphoto2 is not installed (sudo apt install gphoto2)") from None
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 8
        while self.latest is None and time.monotonic() < deadline and not self.error:
            time.sleep(0.05)
        if self.latest is None:
            self.stop()
            raise CameraError(self.error or "the camera gave no live view (is it on, connected and not mounted as a drive?)")
        return self

    def _loop(self):
        buf = bytearray()
        out = self.proc.stdout
        while not self.stop_flag.is_set():
            chunk = out.read1(65536) if hasattr(out, "read1") else out.read(65536)
            if not chunk:
                if not self.stop_flag.is_set():
                    self.error = "camera stopped sending pictures (unplugged or asleep?)"
                return
            buf += chunk
            while True:
                a = buf.find(b"\xff\xd8")
                if a < 0:
                    buf.clear()
                    break
                b = buf.find(b"\xff\xd9", a + 2)
                if b < 0:
                    del buf[:a]
                    if len(buf) > self.MAX_BUFFER:
                        buf.clear()
                    break
                jpg = bytes(buf[a:b + 2])
                del buf[:b + 2]
                try:
                    im = Image.open(io.BytesIO(jpg))
                    im.load()
                except Exception:      # noqa: BLE001  (a half frame at the start of the stream)
                    continue
                with self.lock:
                    self.latest = im.convert("RGB")

    def stop(self):
        self.stop_flag.set()
        if self.proc is not None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=3)
            except Exception:      # noqa: BLE001
                try:
                    self.proc.kill()
                except Exception:      # noqa: BLE001
                    pass
            self.proc = None

    def frame(self) -> Image.Image:
        if self.error:
            raise CameraError(self.error)
        with self.lock:
            fr = self.latest
        if fr is None:
            raise CameraError("no frame yet")
        return fr.copy()


def detect_gphoto(binary: str = "gphoto2") -> list[dict]:
    """Cameras gphoto2 can see (Linux). Empty when gphoto2 is missing or nothing is connected."""
    import subprocess
    try:
        r = subprocess.run([binary, "--auto-detect"], capture_output=True, text=True, timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows = [ln for ln in r.stdout.splitlines()[2:] if ln.strip()]       # first two lines are the table header
    if not rows:
        return []
    name = " ".join(rows[0].split("usb:")[0].split()) or "camera"
    return [{"source": "gphoto:auto", "label": f"Camera with gphoto2: {name}"}]


def open_camera(source: str):
    """Create + start a camera for a settings source string."""
    if source == "fake":
        return FakeCamera().start()
    if source.startswith("gphoto:"):
        return GPhotoCamera(source).start()
    return OpenCVCamera(source).start()


def _probe_windows_cameras(max_index: int = 4) -> list[dict]:
    """Windows has no device files: try the first few camera numbers briefly.
    A camera that is busy (already open in the booth or another app) is not listed."""
    try:
        import cv2
    except ImportError:
        return []
    found = []
    for i in range(max_index):
        cap = cv2.VideoCapture(i, cv2.CAP_DSHOW)
        try:
            if cap.isOpened():
                found.append({"source": f"index:{i}", "label": f"Webcam {i + 1}"})
        finally:
            cap.release()
    return found


_WIN_CAMS: list | None = None      # last Windows probe; probing opens every camera, so it is not repeated on every screen refresh


def list_cameras(rescan: bool = False, busy: bool = False) -> list[dict]:
    """Detected webcams (V4L2 nodes). The 'fake' test pattern is always offered.
    Windows: the probe opens each camera, which disturbs a camera that is in use, so it only runs
    when asked (rescan) or the first time, and never while the booth holds a camera (busy)."""
    global _WIN_CAMS
    out = [{"source": "fake", "label": "Test pattern (no camera)"}]
    if sys.platform == "win32":
        if rescan or (_WIN_CAMS is None and not busy):
            _WIN_CAMS = _probe_windows_cameras()
        return out + list(_WIN_CAMS or [])
    try:
        names = sorted(n for n in os.listdir("/dev") if n.startswith("video") and n[5:].isdigit())
    except OSError:
        names = []
    for n in names:
        label = n
        try:
            with open(f"/sys/class/video4linux/{n}/name") as f:
                label = f"{f.read().strip()} ({n})"
        except OSError:
            pass
        # skip metadata-only nodes: index odd nodes of UVC cams usually are
        try:
            with open(f"/sys/class/video4linux/{n}/index") as f:
                if f.read().strip() != "0":
                    continue
        except OSError:
            pass
        out.append({"source": f"dev:/dev/{n}", "label": label})
    if not busy:
        out += detect_gphoto()
    return out


def to_jpeg(img: Image.Image, quality=70, max_side=640) -> bytes:
    img = img.copy()
    img.thumbnail((max_side, max_side))
    b = io.BytesIO()
    img.save(b, "JPEG", quality=quality)
    return b.getvalue()


class Preview:
    """Holds one camera and serves MJPEG frames; opened lazily, closed when idle.

    Self-repair (auto_fix): when the picture stays black (black_seconds), stops coming, or the camera stops
    answering, the camera is closed and opened again. From the second try in a row it first looks for cameras
    again (what the owner's "Look for cameras again" does), and if the saved camera is gone it uses the same
    camera under its new number or name. Each problem and each repair goes to the Watchdog list (on_event)."""

    def __init__(self, source: str, opener=open_camera, idle_close=60.0):
        self.source = source
        self.opener = opener
        self.idle_close = idle_close
        self.cam = None
        self.lock = threading.Lock()
        self.last_use = 0.0
        self.error = ""
        self.keep_on = False        # True = never close the camera when idle (reopening is where Windows webcams misbehave)
        self.black_restarts = 0     # how many times a black or stuck picture made us reopen the camera
        self.note = ""              # e.g. "using Webcam 2 because Webcam 1 did not open"
        self.closed_at = 0.0
        self.auto_fix = True        # setting "camera_auto_fix"
        self.black_seconds = BLACK_SECONDS
        self.on_event = None        # callable(kind, text): the Watchdog list
        self.fixing_since = None    # when the current camera problem started (None = picture is fine)
        self.fix_reason = ""
        self.tries = 0              # reopen attempts in this problem
        self.black_streak = 0       # reopened, but black again: wait longer each time (a covered lens, a dark room)
        self.next_try = 0.0
        self.fixes = 0              # problems repaired by themselves since start
        self.active = None          # the source really in use when it is not the saved one
        self.name = ""              # the camera's name when it last worked (Linux; Windows gives numbers only)
        self.lost_logged = False
        self._healing = False
        self.paused = False         # True while the camera is lent to the touch screen (video guestbook)
        self.orientation = "none"   # setting "camera_orientation": turns every picture (live view, photo, admin snapshot)

    # -- events --------------------------------------------------------
    def _log(self, kind: str, text: str):
        if self.on_event:
            try:
                self.on_event(kind, text)
            except Exception:      # noqa: BLE001
                pass

    def _lost(self, why: str):
        """The camera failed (black, stuck, unplugged). Close it; the next request (or tick) opens it again."""
        cam = self.cam
        was_good = bool(getattr(cam, "good", True)) if cam is not None else False
        self.close()
        self.error = why
        if "black" in why:
            self.black_restarts += 1
        now = time.monotonic()
        if self.fixing_since is None:
            self.fixing_since, self.fix_reason, self.tries, self.lost_logged = now, why, 0, False
            self.black_streak = 0
            self._log("camera_problem", f"{why}; restarting the camera" if self.auto_fix else why)
        if "black" in why and not was_good:
            self.black_streak += 1               # it came back black again: give it more time before the next try
            self.next_try = now + min(30.0, 2.0 ** self.black_streak)
        if self.auto_fix and not self.lost_logged and now - self.fixing_since > 30:
            self.lost_logged = True
            self._log("camera_lost", f"no camera picture for {int(now - self.fixing_since)} s ({why}); still trying. "
                                     "Check the cable, the USB port and the lens cover")

    def _back(self):
        """A real picture came back after a problem."""
        secs = int(time.monotonic() - self.fixing_since)
        self.fixes += 1
        self._log("camera_fixed", f"camera restarted by itself and the picture is back ({secs} s without a picture; {self.fix_reason})"
                  + (f"; {self.note}" if self.note else ""))
        self.fixing_since, self.fix_reason, self.tries, self.black_streak = None, "", 0, 0

    # -- opening -------------------------------------------------------
    def _rescan(self):
        """Look for cameras again, like the owner's button. Only with the camera closed (the scan opens cameras)."""
        try:
            return list_cameras(rescan=True)
        except Exception:      # noqa: BLE001
            return []

    @staticmethod
    def _base_name(label: str) -> str:
        return label.rsplit(" (", 1)[0].strip() if label.endswith(")") else label.strip()

    def _remember_name(self, source: str):
        if source.startswith("dev:"):
            try:
                for c in list_cameras(busy=True):
                    if c["source"] == source:
                        self.name = self._base_name(c["label"])
            except Exception:      # noqa: BLE001
                pass

    def _open_with_retry(self):
        wait = 0.5 - (time.monotonic() - self.closed_at)
        if wait > 0 and self.closed_at:
            time.sleep(wait)        # Windows needs a moment before a released webcam can be opened again
        repairing = self.auto_fix and self.fixing_since is not None
        if repairing:
            self.tries += 1
        found = self._rescan() if repairing and self.tries >= 2 else None
        first = self.active or self.source
        last = None
        for attempt in range(2):
            try:
                return self.opener(first), (self.note if first != self.source else "")
            except Exception as e:      # noqa: BLE001
                last = e
                time.sleep(0.4)
        if first != self.source:            # the camera we switched to is gone too: try the saved one again
            try:
                cam = self.opener(self.source)
                self.active = None
                return cam, ""
            except Exception as e:      # noqa: BLE001
                last = e
        # the same camera under another number or name (it can change when USB devices come and go)
        if self.source.startswith("index:") and sys.platform == "win32":
            mine = int(self.source[6:])
            known = [int(c["source"][6:]) for c in (_WIN_CAMS or []) if c["source"].startswith("index:")]
            for i in (known or range(4)):
                if f"index:{i}" == first:
                    continue
                try:
                    cam = self.opener(f"index:{i}")
                except Exception:      # noqa: BLE001
                    continue
                return self._switched(cam, f"index:{i}", f"using Webcam {i + 1} because Webcam {mine + 1} did not open")
        if self.source.startswith("dev:") and self.name:
            for c in (found if found is not None else self._rescan()):
                if c["source"].startswith("dev:") and c["source"] != first and self._base_name(c["label"]) == self.name:
                    try:
                        cam = self.opener(c["source"])
                    except Exception:      # noqa: BLE001
                        continue
                    return self._switched(cam, c["source"], f"using {c['source'][4:]} because the camera moved there")
        raise last if last else CameraError("camera error")

    def _switched(self, cam, source, note):
        self.active = source
        self._log("camera_switched", note)
        return cam, note

    def _ensure(self):
        with self.lock:
            self.last_use = time.monotonic()
            if self.paused:                     # lent to the video recorder: not a camera problem, nothing to log
                raise CameraError("the camera is lent to the video recorder")
            if self.cam is None:
                if self.auto_fix and self.fixing_since is not None and time.monotonic() < self.next_try:
                    raise CameraError(self.error or "the camera is restarting")
                try:
                    self.cam, self.note = self._open_with_retry()
                    self.error = ""
                except Exception as e:      # noqa: BLE001
                    self.cam = None
                    self.error = str(e) or "camera error"
                    if self.fixing_since is None:
                        self.fixing_since, self.fix_reason, self.tries, self.lost_logged = time.monotonic(), self.error, 1, False
                        self._log("camera_problem", self.error)
                    elif not self.lost_logged and time.monotonic() - self.fixing_since > 30:
                        self.lost_logged = True
                        self._log("camera_lost", f"no camera picture for {int(time.monotonic() - self.fixing_since)} s "
                                                 f"({self.error}); still trying. Check the cable and the USB port")
                    raise CameraError(self.error) from None
                if hasattr(self.cam, "black_seconds"):
                    self.cam.black_seconds = self.black_seconds if self.auto_fix else 0
                self._remember_name(self.active or self.source)
            return self.cam

    def frame(self) -> Image.Image:
        cam = self._ensure()
        try:
            img = cam.frame()
        except CameraError as e:
            self._lost(str(e))
            raise
        if self.fixing_since is not None and getattr(cam, "good", True):
            self._back()
        return orient(img, self.orientation)

    def restart(self, why: str):
        """Close a camera that gives a useless picture (e.g. a black photo was taken); it opens again on the next request."""
        self._lost(why)

    def tick(self):
        """Called by the booth every second or so: notice a camera that died while nobody was looking at it, and
        (when the camera is kept on) open it again in the background so it is ready for the next customer."""
        if self.paused:
            return
        cam = self.cam
        if cam is not None and getattr(cam, "error", ""):
            self._lost(cam.error)
        if (self.auto_fix and self.keep_on and self.cam is None and self.fixing_since is not None
                and not self._healing and time.monotonic() >= self.next_try):
            self._healing = True

            def heal():
                try:
                    self.frame()
                except Exception:      # noqa: BLE001
                    pass
                finally:
                    self._healing = False
            threading.Thread(target=heal, daemon=True).start()

    @property
    def fixing(self) -> bool:
        return self.fixing_since is not None

    def close(self):
        with self.lock:
            if self.cam is not None:
                try:
                    self.cam.stop()
                except Exception:      # noqa: BLE001
                    pass
                self.cam = None
                self.closed_at = time.monotonic()

    def pause(self):
        """Lend the camera to the touch screen (video guestbook records in the browser): close it here and do not
        open it again, not even to repair it, until resume(). Only one program can hold a webcam at a time."""
        self.paused = True
        self.close()

    def resume(self):
        """Take the camera back after the video; it opens again on the next request (or tick when kept on)."""
        if self.paused:
            self.paused = False
            self.closed_at = time.monotonic()      # give the browser a moment to let the webcam go

    def reap(self):
        """Close the camera if nobody used it for a while (saves CPU/heat)."""
        if not self.keep_on and self.cam is not None and time.monotonic() - self.last_use > self.idle_close:
            self.close()

    def set_source(self, source: str):
        if source != self.source:
            self.close()
            self.source = source
            self.active = None
            self.name = ""
            self.fixing_since, self.fix_reason, self.tries, self.black_streak = None, "", 0, 0

    def set_black_seconds(self, seconds: float, auto_fix: bool = True):
        self.auto_fix = bool(auto_fix)
        self.black_seconds = float(seconds)
        cam = self.cam
        if cam is not None and hasattr(cam, "black_seconds"):
            cam.black_seconds = self.black_seconds if self.auto_fix else 0

    _WAIT_JPEG = None

    @classmethod
    def _waiting_jpeg(cls) -> bytes:
        """A plain grey picture for the live view while the camera restarts (the kiosk shows the words)."""
        if cls._WAIT_JPEG is None:
            cls._WAIT_JPEG = to_jpeg(Image.new("RGB", (640, 480), (52, 58, 66)), 60)
        return cls._WAIT_JPEG

    def mjpeg(self, fps=12, stop=lambda: False, transform=None):
        """Yield multipart JPEG chunks. Ends when stop() is true, or (auto_fix off) on a camera error.
        With auto_fix the stream stays open while the camera restarts (a grey picture once a second),
        so the screen comes back by itself; it ends after STREAM_WAIT seconds without a picture.
        transform(img) -> img may change each picture (e.g. the Event background)."""
        period = 1.0 / fps
        waiting = None
        while not stop():
            t = time.monotonic()
            try:
                img = self.frame()
                jpg = to_jpeg(transform(img) if transform else img)
                waiting = None
            except CameraError:
                if not self.auto_fix:
                    return
                waiting = waiting or t
                if t - waiting > STREAM_WAIT:
                    return
                jpg = self._waiting_jpeg()
                period_now = 1.0
            else:
                period_now = period
            yield (b"--rnfframe\r\nContent-Type: image/jpeg\r\nContent-Length: "
                   + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
            dt = time.monotonic() - t
            if dt < period_now:
                time.sleep(period_now - dt)
