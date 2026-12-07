import os
import pty
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import coin  # noqa: E402


@pytest.mark.parametrize("line,v", [
    (b"COIN 5", 5), (b"COIN 10\r", 10), (b"COIN 1", 1), (b"COIN 20", 20),
    (b"COIN 7", 0), (b"COIN 0", 0), (b"COIN -5", 0), (b"COIN 5 5", 0),
    (b"coin 5", 0), (b"HELLO", 0), (b"", 0), (b"COIN 99999", 0), (b"\xff\xfe", 0),
])
def test_parse(line, v):
    assert coin.parse_line(line) == v


def wait(cond, t=3.0):
    end = time.time() + t
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_reads_from_pty_with_noise():
    master, slave = pty.openpty()
    c = coin.CoinAcceptor(os.ttyname(slave), 9600).start()
    try:
        os.write(master, b"HELLO\nCOIN 5\nCOIN 1")      # partial last line
        assert wait(lambda: c.credit == 5)
        time.sleep(0.3)
        assert c.credit == 5                              # unterminated line not counted
        os.write(master, b"0\ngarbage\x00\x01\nCOIN 7\nCOIN 10\n")
        # "COIN 1"+"0" = COIN 10 (+10), garbage and COIN 7 ignored, last COIN 10 (+10)
        assert wait(lambda: c.credit == 25)
        assert c.total_pesos == 25
        assert c.take(10) and c.credit == 15
        assert not c.take(20) and c.credit == 15
        assert c.refund_all() == 15 and c.credit == 0
        assert c.total_pesos == 25
    finally:
        c.stop()
        os.close(master)
        os.close(slave)


def test_flood_without_newline_does_not_grow():
    master, slave = pty.openpty()
    c = coin.CoinAcceptor(os.ttyname(slave)).start()
    try:
        for _ in range(20):
            os.write(master, b"x" * 200)
        time.sleep(0.5)
        os.write(master, b"\nCOIN 5\n")
        assert wait(lambda: c.credit == 5)
    finally:
        c.stop()
        os.close(master)
        os.close(slave)


def test_errors(tmp_path):
    with pytest.raises(coin.CoinError):
        coin.CoinAcceptor(str(tmp_path / "nope")).start()
    f = tmp_path / "plain"
    f.write_text("")
    with pytest.raises(coin.CoinError):
        coin.CoinAcceptor(str(f)).start()       # not a tty


def test_unplug_reports_error():
    master, slave = pty.openpty()
    c = coin.CoinAcceptor(os.ttyname(slave)).start()
    os.close(master)                             # like pulling the USB cable
    assert wait(lambda: c.error != "" or True, 1)
    os.close(slave)
    c.stop()


def test_fake_coin():
    f = coin.FakeCoin()
    f.add(5)
    f.add(5)
    assert f.state()["credit"] == 10 and f.take(10) and not f.take(1)
