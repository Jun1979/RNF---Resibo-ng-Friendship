"""Optional coin acceptor module (ESP32 / Arduino on a USB serial port).

Protocol (UNVERIFIED on real hardware; the firmware must send it):
    one text line per accepted coin:   COIN <pesos>\\n      e.g. "COIN 5"
    anything else is ignored. Optional heartbeat "HELLO" is ignored too.

Credits are in pesos. Only one reader thread; read errors (unplugged) are
reported in `error` and the booth keeps working in free mode if the admin
turns require_coin off.
"""
from __future__ import annotations

import os
import re
import select
import threading
import time

try:
    import termios                  # Linux and macOS only; the coin module is not supported on Windows
except ImportError:
    termios = None

_LINE = re.compile(rb"^COIN (\d{1,4})$")
VALID_COINS = (1, 5, 10, 20)


class CoinError(RuntimeError):
    pass


def parse_line(line: bytes) -> int:
    """Pesos for a valid coin line, else 0."""
    m = _LINE.match(line.strip())
    if not m:
        return 0
    v = int(m.group(1))
    return v if v in VALID_COINS else 0


_BAUD = ({9600: termios.B9600, 19200: termios.B19200, 38400: termios.B38400,
          57600: termios.B57600, 115200: termios.B115200} if termios else {})


class CoinAcceptor:
    def __init__(self, device: str, baud: int = 9600):
        self.device, self.baud = device, baud
        self.credit = 0
        self.total_pesos = 0           # lifetime counter for the owner
        self.error = ""
        self.lock = threading.Lock()
        self.stop_flag = threading.Event()
        self.fd = None
        self.thread = None

    def start(self):
        if termios is None:
            raise CoinError("the coin module needs the Linux booth (it is not available on Windows)")
        try:
            self.fd = os.open(self.device, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
        except OSError as e:
            raise CoinError(f"cannot open coin module {self.device}: {e.strerror}") from None
        try:
            attrs = termios.tcgetattr(self.fd)
            attrs[0] = 0                                   # iflag raw
            attrs[1] = 0
            attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
            attrs[3] = 0
            attrs[4] = attrs[5] = _BAUD[self.baud]
            attrs[6][termios.VMIN] = 0
            attrs[6][termios.VTIME] = 0
            termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
        except (termios.error, KeyError) as e:
            os.close(self.fd)
            self.fd = None
            raise CoinError(f"cannot configure coin module: {e}") from None
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()
        return self

    def _loop(self):
        buf = b""
        while not self.stop_flag.is_set():
            try:
                r, _, _ = select.select([self.fd], [], [], 0.2)
                if not r:
                    continue
                data = os.read(self.fd, 256)
                if not data:
                    time.sleep(0.05)
                    continue
            except OSError as e:
                self.error = f"coin module lost: {e.strerror}"
                return
            buf += data
            if len(buf) > 512:                 # garbage without newline
                buf = buf[-64:]
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                v = parse_line(line)
                if v:
                    self.add(v)

    def add(self, pesos: int):
        with self.lock:
            self.credit += pesos
            self.total_pesos += pesos

    def take(self, price: int) -> bool:
        """Spend `price` pesos of credit if there is enough."""
        with self.lock:
            if self.credit >= price:
                self.credit -= price
                return True
            return False

    def give_back(self, pesos: int):
        """Return credit after a failed print (not a new coin: lifetime total unchanged)."""
        with self.lock:
            self.credit += pesos

    def refund_all(self) -> int:
        with self.lock:
            v, self.credit = self.credit, 0
            return v

    def state(self) -> dict:
        with self.lock:
            return {"credit": self.credit, "error": self.error}

    def stop(self):
        self.stop_flag.set()
        if self.thread:
            self.thread.join(timeout=1)
        if self.fd is not None:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None


class FakeCoin:
    """Used when the coin module is off, and by the admin 'simulate coin' button."""

    error = ""

    def __init__(self):
        self.credit = 0
        self.total_pesos = 0
        self.lock = threading.Lock()

    add = CoinAcceptor.add
    take = CoinAcceptor.take
    give_back = CoinAcceptor.give_back
    refund_all = CoinAcceptor.refund_all
    state = CoinAcceptor.state

    def stop(self):
        pass
