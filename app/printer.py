"""ESC/POS thermal printing (raster mode) with simulator and transports.

Only plain ESC/POS raster (GS v 0) is used, which Xprinter and most 58/80 mm
ESC/POS printers understand. UNVERIFIED on the real printer: dot density,
contrast, and whether a Star printer is in ESC/POS emulation mode.
"""
from __future__ import annotations

import glob
import os
import socket
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from PIL import Image

INIT = b"\x1b@"
BAND_ROWS = 255          # GS v 0 height field is 16-bit, but small bands are safer on cheap printers
FEED_BEFORE_CUT = 4      # blank lines so the cut does not slice the last text line


class PrinterError(RuntimeError):
    pass


def image_to_raster(img: Image.Image, width: int) -> tuple[bytes, int]:
    """1-bit image -> (packed bytes, height). ESC/POS: bit 1 = black dot."""
    img = img.convert("L")
    if img.width != width:
        raise PrinterError(f"receipt is {img.width} dots wide, printer set to {width}")
    if width % 8:
        raise PrinterError("paper width must be a multiple of 8 dots")
    bw = img.point(lambda p: 255 if p < 128 else 0).convert("1")   # black -> white(1)
    return bw.tobytes(), bw.height


def encode(img: Image.Image, width: int, cut: bool = True) -> bytes:
    data, h = image_to_raster(img, width)
    row = width // 8
    out = bytearray(INIT)
    for y in range(0, h, BAND_ROWS):
        n = min(BAND_ROWS, h - y)
        out += b"\x1dv0\x00" + row.to_bytes(2, "little") + n.to_bytes(2, "little")
        out += data[y * row:(y + n) * row]
    out += b"\n" * FEED_BEFORE_CUT
    if cut:
        out += b"\x1dV\x42\x00"          # GS V 66 0: feed to cut position and partial cut
    return bytes(out)


def decode(stream: bytes) -> tuple[Image.Image, bool]:
    """Inverse of encode (used by tests and the printer simulator preview)."""
    assert stream.startswith(INIT)
    i, rows, width, cut = len(INIT), [], None, False
    while i < len(stream):
        if stream[i:i + 4] == b"\x1dv0\x00":
            xl = int.from_bytes(stream[i + 4:i + 6], "little")
            yl = int.from_bytes(stream[i + 6:i + 8], "little")
            i += 8
            width = xl * 8
            for r in range(yl):
                rows.append(stream[i + r * xl:i + (r + 1) * xl])
            i += xl * yl
        elif stream[i:i + 4] == b"\x1dV\x42\x00":
            cut = True
            i += 4
        elif stream[i:i + 1] == b"\n":
            i += 1
        else:
            raise PrinterError(f"unexpected byte {stream[i]:#x} at {i}")
    img = Image.frombytes("1", (width, len(rows)), b"".join(rows))
    return img.point(lambda p: 255 - p).convert("1"), cut


class SimPrinter:
    kind = "sim"

    def __init__(self):
        self.jobs: list[bytes] = []
        self.lock = threading.Lock()

    def send(self, data: bytes):
        with self.lock:
            self.jobs.append(data)
            del self.jobs[:-5]

    def last_image(self):
        with self.lock:
            return decode(self.jobs[-1])[0] if self.jobs else None


class WinSpoolPrinter:
    """Windows: send raw ESC/POS bytes to an installed printer through the print spooler (RAW).
    UNVERIFIED on real hardware. Needs the printer installed in Windows (any driver; a
    "Generic / Text Only" driver is the safest because it does not touch the bytes)."""
    kind = "winspool"

    def __init__(self, name: str):
        self.name = name

    def send(self, data: bytes):
        if sys.platform != "win32":
            raise PrinterError("Windows printing only works on Windows")
        import ctypes
        from ctypes import wintypes
        sp = ctypes.WinDLL("winspool.drv", use_last_error=True)

        class DocInfo(ctypes.Structure):
            _fields_ = [("pDocName", wintypes.LPWSTR), ("pOutputFile", wintypes.LPWSTR),
                        ("pDatatype", wintypes.LPWSTR)]

        h = wintypes.HANDLE()
        if not sp.OpenPrinterW(self.name, ctypes.byref(h), None):
            raise PrinterError(f"cannot open printer {self.name!r} (error {ctypes.get_last_error()})")
        try:
            if not sp.StartDocPrinterW(h, 1, ctypes.byref(DocInfo("RNF receipt", None, "RAW"))):
                raise PrinterError(f"printer refused the job (error {ctypes.get_last_error()})")
            try:
                if not sp.StartPagePrinter(h):
                    raise PrinterError("printer refused the page")
                written = wintypes.DWORD(0)
                buf = ctypes.create_string_buffer(data, len(data))
                ok = sp.WritePrinter(h, buf, len(data), ctypes.byref(written))
                sp.EndPagePrinter(h)
                if not ok or written.value != len(data):
                    raise PrinterError("printer did not take all the data")
            finally:
                sp.EndDocPrinter(h)
        finally:
            sp.ClosePrinter(h)


class WinPagePrinter:
    """Windows test copy only: print the receipt as a picture on a normal printer (inkjet/laser)
    through PowerShell + System.Drawing. Not for the real booth (that uses a thermal ESC/POS printer).
    UNVERIFIED on real Windows. The picture is written to a temp file and deleted right after."""
    kind = "winpage"
    SCRIPT = Path(__file__).resolve().parent / "win_print.ps1"

    def __init__(self, name: str):
        self.name = name

    def send(self, data: bytes):
        if sys.platform != "win32":
            raise PrinterError("Windows printing only works on Windows")
        try:
            img = decode(data)[0]
        except Exception as e:                  # noqa: BLE001
            raise PrinterError(f"cannot read the receipt picture: {e}") from None
        fd, path = tempfile.mkstemp(suffix=".png", prefix="rnf_")
        os.close(fd)
        try:
            img.convert("L").save(path, "PNG")
            cmd = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                   str(self.SCRIPT), "-Printer", self.name, "-Image", path]
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=90,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except FileNotFoundError:
                raise PrinterError("PowerShell was not found") from None
            except subprocess.TimeoutExpired:
                raise PrinterError("the printer took too long") from None
            if r.returncode != 0:
                raise PrinterError("printing failed: " + ((r.stderr or r.stdout).strip()[:160] or "unknown error"))
        finally:
            try:
                os.remove(path)
            except OSError:
                pass


class DevicePrinter:
    kind = "device"

    def __init__(self, path: str):
        self.path = path

    def send(self, data: bytes):
        try:
            fd = os.open(self.path, os.O_WRONLY)
        except OSError as e:
            raise PrinterError(f"cannot open printer {self.path}: {e.strerror}") from None
        try:
            view = memoryview(data)
            while view:
                n = os.write(fd, view)
                view = view[n:]
        except OSError as e:
            raise PrinterError(f"printer write failed: {e.strerror}") from None
        finally:
            os.close(fd)


class TcpPrinter:
    kind = "tcp"

    def __init__(self, host: str, port: int = 9100, timeout: float = 8.0):
        self.host, self.port, self.timeout = host, port, timeout

    def send(self, data: bytes):
        try:
            with socket.create_connection((self.host, self.port), timeout=self.timeout) as s:
                s.settimeout(self.timeout)
                s.sendall(data)
        except OSError as e:
            raise PrinterError(f"cannot reach printer {self.host}:{self.port}: {e}") from None


PAPERS = {"4x6": (1200, 1800), "5x7": (1500, 2100), "6x8": (1800, 2400)}   # photo paper in dots at 300 dpi (portrait)
DEFAULT_PAPER = "4x6"


def compose_photo_page(img: Image.Image, paper: str = DEFAULT_PAPER, twin: bool = True) -> Image.Image:
    """Put a (colour) receipt or strip on a photo-paper page, centred on white, as large as fits.
    A tall photo strip (at least 1.8x taller than wide) is printed twice side by side when `twin` is on:
    the customer gets two strips from one sheet, the classic photobooth way (cut down the middle)."""
    pw, ph = PAPERS.get(paper, PAPERS[DEFAULT_PAPER])
    margin = round(pw * 0.04)
    img = img.convert("RGB")
    copies = 2 if (twin and img.height / img.width >= 1.8) else 1
    cell_w = (pw - 2 * margin) // copies
    scale = min(cell_w / img.width, (ph - 2 * margin) / img.height)
    w, h = max(1, round(img.width * scale)), max(1, round(img.height * scale))
    small = img.resize((w, h), Image.LANCZOS)
    page = Image.new("RGB", (pw, ph), (255, 255, 255))
    y = (ph - h) // 2
    for k in range(copies):
        x = margin + k * cell_w + (cell_w - w) // 2
        page.paste(small, (x, y))
    if copies == 2:                                     # thin cut guide in the middle
        from PIL import ImageDraw
        d = ImageDraw.Draw(page)
        for yy in range(margin, ph - margin, 24):
            d.line([(pw // 2, yy), (pw // 2, yy + 10)], fill=(190, 190, 190), width=2)
    return page


class PhotoPrinter:
    """A normal photo printer (dye-sub such as Canon SELPHY, DNP, Mitsubishi, HiTi; or an inkjet) used through the
    operating system: Windows spooler via PowerShell, Linux/Mac via CUPS `lp`. It gets a colour picture, not ESC/POS.
    UNVERIFIED on real hardware: the paper size and borderless settings depend on the printer's driver."""
    kind = "photo"
    wants_image = True
    SCRIPT = Path(__file__).resolve().parent / "win_print.ps1"

    def __init__(self, name: str, paper: str = DEFAULT_PAPER, twin: bool = True):
        self.name, self.paper, self.twin = name, paper, twin

    def command(self, path: str) -> list[str]:
        if sys.platform == "win32":
            return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(self.SCRIPT),
                    "-Printer", self.name, "-Image", path, "-Fit"]
        return ["lp", "-d", self.name, "-o", "fit-to-page", path]

    def _run(self, cmd: list[str]):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=120,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except FileNotFoundError:
            raise PrinterError("the print command was not found (install CUPS: lp)") from None
        except subprocess.TimeoutExpired:
            raise PrinterError("the printer took too long") from None
        if r.returncode != 0:
            raise PrinterError("printing failed: " + ((r.stderr or r.stdout).strip()[:160] or "unknown error"))

    def send_image(self, img: Image.Image):
        page = compose_photo_page(img, self.paper, self.twin)
        fd, path = tempfile.mkstemp(suffix=".png", prefix="rnf_")
        os.close(fd)
        try:
            page.save(path, "PNG", dpi=(300, 300))
            self._run(self.command(path))
        finally:
            try:
                os.remove(path)                 # the customer's picture never stays on disk
            except OSError:
                pass

    def send(self, data: bytes):
        raise PrinterError("this is a photo printer: it prints a picture, not ESC/POS data")


def list_cups_printers() -> list[dict]:
    """Printers known to CUPS (Linux/Mac); empty when CUPS is not installed."""
    if sys.platform == "win32":
        return []
    try:
        r = subprocess.run(["lpstat", "-e"], capture_output=True, text=True, timeout=8)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [{"device": n.strip(), "label": n.strip()} for n in r.stdout.splitlines() if n.strip()]


def make_printer(cfg: dict):
    k = cfg.get("kind", "sim")
    if k == "photo":
        return PhotoPrinter(cfg["device"], cfg.get("paper", DEFAULT_PAPER), bool(cfg.get("twin", True)))
    if k == "sim":
        return SimPrinter()
    if k == "device":
        return DevicePrinter(cfg["device"])
    if k == "winspool":
        return WinSpoolPrinter(cfg["device"])
    if k == "winpage":
        return WinPagePrinter(cfg["device"])
    if k == "tcp":
        return TcpPrinter(cfg["host"], int(cfg.get("port", 9100)))
    raise PrinterError(f"unknown printer kind {k!r}")


def print_image(printer, img: Image.Image, width: int, cut: bool = True):
    if getattr(printer, "wants_image", False):          # photo printer: a picture goes out, not ESC/POS bytes
        printer.send_image(img)
        return
    printer.send(encode(img, width, cut))


def list_windows_printers() -> list[dict]:
    """Printers installed in Windows (empty list anywhere else or on error)."""
    if sys.platform != "win32":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        class PI4(ctypes.Structure):
            _fields_ = [("pPrinterName", wintypes.LPWSTR), ("pServerName", wintypes.LPWSTR),
                        ("Attributes", wintypes.DWORD)]

        sp = ctypes.WinDLL("winspool.drv", use_last_error=True)
        flags = 0x2 | 0x4                      # PRINTER_ENUM_LOCAL | PRINTER_ENUM_CONNECTIONS
        need, ret = wintypes.DWORD(0), wintypes.DWORD(0)
        sp.EnumPrintersW(flags, None, 4, None, 0, ctypes.byref(need), ctypes.byref(ret))
        if need.value == 0:
            return []
        buf = ctypes.create_string_buffer(need.value)
        if not sp.EnumPrintersW(flags, None, 4, buf, need, ctypes.byref(need), ctypes.byref(ret)):
            return []
        arr = ctypes.cast(buf, ctypes.POINTER(PI4))
        names = sorted({arr[i].pPrinterName for i in range(ret.value) if arr[i].pPrinterName})
        return [{"device": n, "label": n} for n in names]
    except Exception:                          # noqa: BLE001 - listing must never crash the admin page
        return []


def list_devices() -> list[dict]:
    """Printer-like device files the admin can pick from."""
    out = []
    for p in sorted(glob.glob("/dev/usb/lp*")):
        out.append({"device": p, "label": f"USB printer ({p})"})
    return out


def list_serial_devices() -> list[dict]:
    out = []
    for pat in ("/dev/ttyUSB*", "/dev/ttyACM*"):
        for p in sorted(glob.glob(pat)):
            out.append({"device": p, "label": f"Serial adapter ({p})"})
    return out


def test_page(width: int) -> Image.Image:
    """Alignment/density test: edge markers, black bar, grey ramp, ruler."""
    from PIL import ImageDraw, ImageFont
    h = 330
    img = Image.new("L", (width, h), 255)
    d = ImageDraw.Draw(img)
    f = ImageFont.load_default()
    for cand in (Path(__file__).resolve().parent / "fonts" / "DejaVuSansMono-Bold.ttf",
                 Path("/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf")):
        try:
            f = ImageFont.truetype(str(cand), 24)
            break
        except OSError:
            continue
    d.rectangle([0, 0, width - 1, h - 1], outline=0, width=2)
    d.text((10, 8), "RNF PRINTER TEST", fill=0, font=f)
    d.text((10, 38), f"{width} dots = {width // 8} mm", fill=0, font=f)
    d.rectangle([10, 76, width - 11, 110], fill=0)
    steps = 16
    sw = (width - 20) // steps
    for i in range(steps):
        v = int(255 * i / (steps - 1))
        d.rectangle([10 + i * sw, 120, 10 + (i + 1) * sw - 1, 170], fill=v)
    for x in range(10, width - 10, 8):
        t = 24 if (x - 10) % 80 == 0 else 10
        d.line([x, 190, x, 190 + t], fill=0)
    d.text((10, 225), "Left edge = |   Right edge = |", fill=0, font=f)
    d.text((10, 262), "Check: no clipped edges,", fill=0, font=f)
    d.text((10, 292), "grey ramp shows 6+ steps.", fill=0, font=f)
    from PIL import Image as _I
    return img.convert("1", dither=_I.FLOYDSTEINBERG)
