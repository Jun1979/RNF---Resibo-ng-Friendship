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
BLACK_MEAN = 1.5          # a picture this dark for BLACK_FRAMES reads in a row is a stuck webcam, not a dark room
BLACK_FRAMES = 75
STALE_SECONDS = 6.0        # no new picture for this long = the camera froze (the read thread is stuck)
FONT_PATH = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


class CameraError(RuntimeError):
    pass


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
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()
        return self

    def _loop(self):
        import cv2
        fails = 0
        black = 0
        while not self.stop_flag.is_set():
            ok, fr = self.cap.read()
            if not ok:
                if self.is_file:
                    self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    fails += 1
                    if fails > 5:
                        self.error = "video file has no frames"
                        return
                    continue
                fails += 1
                if fails > 50:
                    self.error = "camera stopped responding (unplugged?)"
                    return
                time.sleep(0.05)
                continue
            fails = 0
            if not self.is_file:
                black = black + 1 if self._bright(fr) < BLACK_MEAN else 0
                if black >= BLACK_FRAMES:
                    self.error = "camera picture went black"       # Preview reopens the camera on the next request
                    return
            with self.lock:
                self.latest = fr
                self.stamp = time.monotonic()
            if self.is_file:
                time.sleep(1 / 25)

    def stop(self):
        self.stop_flag.set()
        if self.thread:
            self.thread.join(timeout=2)
        if self.cap is not None:
            self.cap.release()
            self.cap = None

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
    """Holds one camera and serves MJPEG frames; opened lazily, closed when idle."""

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

    def _open_with_retry(self):
        wait = 0.5 - (time.monotonic() - self.closed_at)
        if wait > 0 and self.closed_at:
            time.sleep(wait)        # Windows needs a moment before a released webcam can be opened again
        last = None
        for attempt in range(2):
            try:
                return self.opener(self.source), ""
            except Exception as e:      # noqa: BLE001
                last = e
                time.sleep(0.4)
        if self.source.startswith("index:") and sys.platform == "win32":
            mine = int(self.source[6:])
            known = [int(c["source"][6:]) for c in (_WIN_CAMS or []) if c["source"].startswith("index:")]
            for i in (known or range(4)):          # the camera number can change when USB devices come and go
                if i == mine:
                    continue
                try:
                    return self.opener(f"index:{i}"), f"using Webcam {i + 1} because Webcam {mine + 1} did not open"
                except Exception:      # noqa: BLE001
                    pass
        raise last if last else CameraError("camera error")

    def _ensure(self):
        with self.lock:
            self.last_use = time.monotonic()
            if self.cam is None:
                try:
                    self.cam, self.note = self._open_with_retry()
                    self.error = ""
                except Exception as e:      # noqa: BLE001
                    self.cam = None
                    self.error = str(e) or "camera error"
                    raise CameraError(self.error) from None
            return self.cam

    def frame(self) -> Image.Image:
        cam = self._ensure()
        try:
            return cam.frame()
        except CameraError as e:
            self.close()
            self.error = str(e)
            if "black" in self.error:
                self.black_restarts += 1
            raise

    def close(self):
        with self.lock:
            if self.cam is not None:
                try:
                    self.cam.stop()
                except Exception:      # noqa: BLE001
                    pass
                self.cam = None
                self.closed_at = time.monotonic()

    def reap(self):
        """Close the camera if nobody used it for a while (saves CPU/heat)."""
        if not self.keep_on and self.cam is not None and time.monotonic() - self.last_use > self.idle_close:
            self.close()

    def set_source(self, source: str):
        if source != self.source:
            self.close()
            self.source = source

    def mjpeg(self, fps=12, stop=lambda: False, transform=None):
        """Yield multipart JPEG chunks. Ends on error or when stop() is true.
        transform(img) -> img may change each picture (e.g. the Event background)."""
        period = 1.0 / fps
        while not stop():
            t = time.monotonic()
            try:
                img = self.frame()
                jpg = to_jpeg(transform(img) if transform else img)
            except CameraError:
                return
            yield (b"--rnfframe\r\nContent-Type: image/jpeg\r\nContent-Length: "
                   + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
            dt = time.monotonic() - t
            if dt < period:
                time.sleep(period - dt)
