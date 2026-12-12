"""QR Ph (cashless) payment: test mode, PayMongo against a local fake server, ledger (no double credit),
late payments, expiry, network loss, restart, the kiosk and admin endpoints."""
import base64
import io
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from PIL import Image

sys.path.insert(0, os.path.dirname(__file__))
import booth as B  # noqa: E402
import humor as H  # noqa: E402
import qrpay as Q  # noqa: E402
from settings import Settings  # noqa: E402

LIVE = "sk_live_" + "A1b2C3d4E5f6G7h8J9k0"
TEST = "sk_test_" + "Z9y8X7w6V5u4T3s2R1q0"


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def qr_png_b64() -> str:
    img = Image.new("RGB", (200, 200), "white")
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()


class FakePayMongo:
    """Just enough of PayMongo: payment intents, qrph payment methods, attach, retrieve."""

    def __init__(self, key):
        self.key = key
        self.calls = []
        self.intents = {}
        self.n = 0
        self.fail_status = None          # e.g. 401
        me = self

        class H_(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _out(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def _auth_ok(self):
                want = "Basic " + base64.b64encode((me.key + ":").encode()).decode()
                return self.headers.get("Authorization") == want

            def do_POST(self):
                n = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(n) or b"{}")
                me.calls.append(("POST", self.path, body))
                if me.fail_status:
                    return self._out(me.fail_status, {"errors": [{"code": "x", "detail": "refused " + me.key}]})
                if not self._auth_ok():
                    return self._out(401, {"errors": [{"code": "unauthorized", "detail": "bad key"}]})
                a = body["data"]["attributes"]
                if self.path == "/v1/payment_intents":
                    me.n += 1
                    pid = f"pi_fake{me.n:06d}abc"
                    me.intents[pid] = {"amount": a["amount"], "currency": a["currency"], "status": "awaiting_payment_method"}
                    return self._out(200, {"data": {"id": pid, "type": "payment_intent",
                                                    "attributes": {"amount": a["amount"], "client_key": pid + "_client_x",
                                                                   "status": "awaiting_payment_method"}}})
                if self.path == "/v1/payment_methods":
                    assert a["type"] == "qrph"
                    return self._out(200, {"data": {"id": "pm_fake1", "attributes": {"type": "qrph"}}})
                if self.path.endswith("/attach"):
                    pid = self.path.split("/")[3]
                    me.intents[pid]["status"] = "awaiting_next_action"
                    return self._out(200, {"data": {"id": pid, "attributes": {
                        "status": "awaiting_next_action",
                        "next_action": {"type": "consume_qr", "code": {"id": "code_1", "image_url": qr_png_b64()}}}}})
                return self._out(404, {"errors": [{"code": "not_found"}]})

            def do_GET(self):
                me.calls.append(("GET", self.path, None))
                if not self._auth_ok():
                    return self._out(401, {"errors": [{"code": "unauthorized"}]})
                pid = self.path.split("/")[-1]
                it = me.intents.get(pid)
                if it is None:
                    return self._out(404, {"errors": [{"code": "resource_not_found"}]})
                return self._out(200, {"data": {"id": pid, "attributes": dict(it)}})

        self.srv = HTTPServer(("127.0.0.1", 0), H_)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def pay(self, pid, amount=None):
        it = self.intents[pid]
        it["status"] = "succeeded"
        if amount is not None:
            it["amount"] = amount

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def make_booth(d, clk, st=None):
    st = st or Settings(d)
    return B.Booth(d, st, H.CustomStore(d / "humor_custom.json"), clock=clk, sync_print=True,
                   rng=__import__("random").Random(1)), st


@pytest.fixture()
def env(tmp_path):
    clk = Clock()
    b, st = make_booth(tmp_path, clk)
    st.update({"require_coin": True, "price_pesos": 30, "qr_enabled": True, "qr_provider": "simulate"})
    yield b, st, clk, tmp_path
    b.close()


def full_turn_from_people(b):
    b.set_people(2)
    b.capture()
    b.print()
    assert b.public_state()["state"] == "done"


# ------------------------------------------------------------------ keys
def test_key_checks():
    assert Q.check_key("  " + LIVE + " ") == LIVE
    with pytest.raises(ValueError, match="PUBLIC"):
        Q.check_key("pk_live_abcdefghijklmnop")
    for bad in ("sk_live_", "sk_prod_abcdefghijklmnop", "sk_live_abc def ghij", "hello"):
        with pytest.raises(ValueError):
            Q.check_key(bad)


def test_key_store_masked_and_not_in_settings(tmp_path):
    clk = Clock()
    b, st = make_booth(tmp_path, clk)
    b.qr_key.set(LIVE)
    assert b.qr_key.has_key() and not b.qr_key.is_test() and b.qr_key.ends_with() == LIVE[-4:]
    assert LIVE not in (tmp_path / "settings.json").read_text() if (tmp_path / "settings.json").exists() else True
    assert LIVE not in json.dumps(b.public_state())
    b.qr_key.set("")
    assert not b.qr_key.has_key()


def test_decode_image_url_variants():
    raw = qr_png_b64()
    assert Q.decode_image_url(raw).startswith(b"\x89PNG")
    assert Q.decode_image_url(raw.split(",", 1)[1]).startswith(b"\x89PNG")
    for bad in ("", None, "data:image/png,notbase64", "bm90IGFuIGltYWdl"):
        with pytest.raises(Q.PayError):
            Q.decode_image_url(bad)


# ------------------------------------------------------------------ test mode, full flow
def test_idle_offers_qr_and_full_paid_turn_prints(env):
    b, st, clk, d = env
    s = b.public_state()
    assert not s["can_start"] and s["can_pay_qr"] and s["qr_on"]
    with pytest.raises(B.BoothError, match="or pay by QR"):
        b.start()
    b.pay_qr()
    s = b.public_state()
    assert s["state"] == "pay" and s["pay"]["status"] == "waiting" and s["pay"]["amount"] == 30
    assert s["pay"]["has_qr"] and s["pay"]["test"] and s["pay"]["left"] == 180
    assert b.pay_png().startswith(b"\x89PNG")
    clk.t += 10
    b.tick()
    assert b.public_state()["pay"]["status"] == "waiting"          # nobody paid yet
    assert b.qr_simulate_paid() == 30
    s = b.public_state()
    assert s["pay"]["status"] == "paid" and s["credit"] == 30
    clk.t += B.PAID_SHOW
    b.tick()                                                         # "Paid!" shown, then the turn starts by itself
    s = b.public_state()
    assert s["state"] == "people" and s["credit"] == 0 and b.paid == 30
    full_turn_from_people(b)
    assert len(b.printer.jobs) == 1
    led = json.loads((d / "qrpay_ledger.json").read_text())
    assert [e["status"] for e in led["entries"]] == ["paid"]


def test_continue_button_starts_at_once(env):
    b, st, clk, d = env
    b.pay_qr()
    b.qr_simulate_paid()
    b.pay_continue()
    assert b.public_state()["state"] == "people"


def test_coins_first_then_qr_for_the_rest(env):
    b, st, clk, d = env
    b.coin.add(10)
    b.pay_qr()
    assert b.public_state()["pay"]["amount"] == 20
    b.qr_simulate_paid()
    assert b.coin.state()["credit"] == 30
    b.pay_continue()
    assert b.coin.state()["credit"] == 0 and b.public_state()["state"] == "people"


def test_coins_inserted_while_qr_shows_also_continue(env):
    b, st, clk, d = env
    b.pay_qr()
    b.coin.add(20)
    b.coin.add(10)
    b.tick()
    assert b.public_state()["pay"]["status"] == "paid"
    clk.t += B.PAID_SHOW
    b.tick()
    assert b.public_state()["state"] == "people"


def test_paid_twice_is_credited_once(env):
    b, st, clk, d = env
    b.pay_qr()
    ref = b.pay["ref"]
    assert b.qr_simulate_paid() == 30
    assert b.qrpay._credit(ref) == 0                                # the same payment seen again
    with pytest.raises(ValueError):
        b.qr_simulate_paid()                                        # nothing unpaid left
    assert b.coin.state()["credit"] == 30


def test_cancel_then_late_payment_becomes_credit(env):
    b, st, clk, d = env
    b.pay_qr()
    b.pay_cancel()
    assert b.public_state()["state"] == "idle" and b.qrpay.pending_refs()
    assert b.qr_simulate_paid() == 30                               # paid after Cancel
    s = b.public_state()
    assert s["state"] == "idle" and s["credit"] == 30 and s["can_start"]
    b.start()
    assert b.public_state()["state"] == "people"


def test_expired_code_goes_back_and_charges_nothing(env):
    b, st, clk, d = env
    st.update({"qr_expiry_seconds": 60})
    b.pay_qr()
    clk.t += 61
    b.tick()
    assert b.public_state()["pay"]["status"] == "expired"
    clk.t += B.EXPIRED_SHOW + 1
    b.tick()
    s = b.public_state()
    assert s["state"] == "idle" and s["credit"] == 0
    clk.t += Q.GRACE + 1
    b.tick()                                                         # watched a little longer, then marked expired
    assert b.qrpay.recent()[0]["status"] == "expired" and not b.qrpay.pending_refs()


def test_walk_away_after_paid_turn_keeps_credit(env):
    b, st, clk, d = env
    b.pay_qr()
    b.qr_simulate_paid()
    b.pay_continue()
    b.end()                                                          # left before printing: credit stays for them
    assert b.coin.state()["credit"] == 30


def test_qr_off_or_free_booth_hides_it(env):
    b, st, clk, d = env
    st.update({"qr_enabled": False})
    assert not b.public_state()["can_pay_qr"]
    with pytest.raises(B.BoothError):
        b.pay_qr()
    st.update({"qr_enabled": True, "require_coin": False})
    s = b.public_state()
    assert s["can_start"] and not s["can_pay_qr"]


def test_enough_credit_needs_no_qr(env):
    b, st, clk, d = env
    b.coin.add(20)
    b.coin.add(10)
    assert not b.public_state()["can_pay_qr"]
    with pytest.raises(B.BoothError, match="enough credit"):
        b.pay_qr()


def test_broken_coin_slot_does_not_block_qr(env):
    b, st, clk, d = env
    st.update({"coin": {"enabled": True, "device": "/dev/ttyUSB9", "baud": 9600}})
    b.apply_settings()
    assert b.public_state()["can_pay_qr"]
    b.pay_qr()
    b.qr_simulate_paid()
    b.pay_continue()
    assert b.public_state()["state"] == "people"


def test_simulated_codes_do_not_survive_restart(env):
    b, st, clk, d = env
    b.pay_qr()
    b.close()
    b2, _ = make_booth(d, clk, st)
    assert not b2.qrpay.pending_refs()
    with pytest.raises(ValueError):
        b2.qr_simulate_paid()
    b2.close()


# ------------------------------------------------------------------ PayMongo (fake server)
@pytest.fixture()
def pm(tmp_path):
    clk = Clock()
    srv = FakePayMongo(LIVE)
    b, st = make_booth(tmp_path, clk)
    b.qr_base_url = srv.url
    b.qr_key.set(LIVE)
    st.update({"require_coin": True, "price_pesos": 30, "qr_enabled": True, "qr_provider": "paymongo"})
    yield b, st, clk, tmp_path, srv
    b.close()
    srv.close()


def test_paymongo_create_sends_the_right_requests(pm):
    b, st, clk, d, srv = pm
    b.pay_qr()
    posts = [c for c in srv.calls if c[0] == "POST"]
    assert [c[1] for c in posts] == ["/v1/payment_intents", "/v1/payment_methods", "/v1/payment_intents/pi_fake000001abc/attach"]
    a = posts[0][2]["data"]["attributes"]
    assert a["amount"] == 3000 and a["currency"] == "PHP" and a["payment_method_allowed"] == ["qrph"]
    assert posts[1][2]["data"]["attributes"]["expiry_seconds"] == 180
    att = posts[2][2]["data"]["attributes"]
    assert att["payment_method"] == "pm_fake1" and att["client_key"].startswith("pi_fake000001abc")
    s = b.public_state()["pay"]
    assert s["status"] == "waiting" and not s["test"] and b.pay_png().startswith(b"\x89PNG")


def test_paymongo_paid_is_detected_once_and_the_turn_starts(pm):
    b, st, clk, d, srv = pm
    b.pay_qr()
    ref = b.pay["ref"]
    clk.t += Q.FAST
    b.tick()
    assert b.public_state()["pay"]["status"] == "waiting"
    srv.pay(ref)
    clk.t += Q.FAST
    b.tick()
    assert b.public_state()["pay"]["status"] == "paid" and b.coin.state()["credit"] == 30
    for _ in range(3):                                               # seen again on later checks: no second credit
        clk.t += Q.SLOW
        b.qrpay.check_due(b._qr_gateway, force=ref)
    assert b.coin.state()["credit"] == 30
    clk.t += B.PAID_SHOW
    b.tick()
    assert b.public_state()["state"] == "people" and b.coin.state()["credit"] == 0
    full_turn_from_people(b)


def test_paymongo_wrong_amount_is_not_credited(pm):
    b, st, clk, d, srv = pm
    b.pay_qr()
    srv.pay(b.pay["ref"], amount=100)
    clk.t += Q.FAST
    b.tick()
    assert b.coin.state()["credit"] == 0
    assert b.qrpay.recent()[0]["status"] == "check"
    b.tick()
    assert b.public_state()["pay"]["status"] == "expired"


def test_paymongo_live_code_cannot_be_simulated(pm):
    b, st, clk, d, srv = pm
    b.pay_qr()
    with pytest.raises(ValueError, match="LIVE"):
        b.qr_simulate_paid()
    assert b.coin.state()["credit"] == 0


def test_paymongo_test_key_can_be_simulated(tmp_path):
    clk = Clock()
    srv = FakePayMongo(TEST)
    b, st = make_booth(tmp_path, clk)
    b.qr_base_url = srv.url
    b.qr_key.set(TEST)
    st.update({"require_coin": True, "price_pesos": 30, "qr_enabled": True, "qr_provider": "paymongo"})
    b.pay_qr()
    assert b.public_state()["pay"]["test"]
    assert b.qr_simulate_paid() == 30
    b.close()
    srv.close()


def test_paymongo_refused_key_shows_customer_a_plain_message(pm):
    b, st, clk, d, srv = pm
    srv.fail_status = 401
    with pytest.raises(B.BoothError, match="could not be made"):
        b.pay_qr()
    assert b.public_state()["state"] == "idle"
    assert "401" in b.qr_error and LIVE not in b.qr_error


def test_paymongo_error_detail_never_shows_the_key(pm):
    b, st, clk, d, srv = pm
    srv.fail_status = 400
    with pytest.raises(B.BoothError):
        b.pay_qr()
    assert "refused" in b.qr_error and LIVE not in b.qr_error


def test_network_loss_keeps_waiting_then_credits_after_restart(pm):
    b, st, clk, d, srv = pm
    b.pay_qr()
    ref = b.pay["ref"]
    url = srv.url
    srv.close()                                                      # internet gone
    clk.t += Q.FAST
    b.tick()
    s = b.public_state()["pay"]
    assert s["status"] == "waiting" and s["offline"]
    b.close()                                                        # booth restarts while the customer pays
    srv2 = FakePayMongo(LIVE)
    srv2.intents = srv.intents
    srv2.pay(ref)
    b2, _ = make_booth(d, clk, st)
    b2.qr_base_url = srv2.url
    b2.tick()                                                        # the pending code from the ledger is checked again
    assert b2.coin.state()["credit"] == 30 and b2.public_state()["can_start"]
    b2.tick()
    assert b2.coin.state()["credit"] == 30
    b2.close()
    srv2.close()
    assert url


def test_paymongo_key_check(pm):
    b, st, clk, d, srv = pm
    ok, msg = Q.PayMongo(LIVE, srv.url).check()
    assert ok and "LIVE" in msg
    ok, msg = Q.PayMongo(TEST, srv.url).check()
    assert not ok and "401" in msg


def test_unreadable_service_after_long_offline_is_marked_for_checking(pm):
    b, st, clk, d, srv = pm
    b.pay_qr()
    b.pay_cancel()
    srv.close()
    clk.t += 180 + Q.GRACE + 1
    b.tick()
    assert b.qrpay.pending_refs()                                    # not given up yet: money may be there
    clk.t += Q.GRACE * 21
    b.tick()
    assert not b.qrpay.pending_refs() and "dashboard" in b.qrpay.recent()[0]["note"]


# ------------------------------------------------------------------ settings
def test_settings_validation(tmp_path):
    st = Settings(tmp_path)
    for bad in ({"qr_provider": "gcash"}, {"qr_expiry_seconds": 30}, {"qr_expiry_seconds": 901}, {"qr_enabled": "yes"}):
        with pytest.raises(ValueError):
            st.update(bad)
    st.update({"qr_expiry_seconds": 600, "qr_provider": "paymongo"})
    assert st.get()["qr_expiry_seconds"] == 600


# ------------------------------------------------------------------ kiosk server and admin
@pytest.fixture()
def kctx(tmp_path):
    import test_kiosk as TK
    c = TK.make_ctx(tmp_path, sync_print=True)
    c.tmp = tmp_path
    yield c
    TK.close(c)


def test_kiosk_qr_flow_over_http_to_print(kctx):
    j = kctx.j
    kctx.login()
    code, out = j("POST", "/api/admin/settings", {"qr_enabled": True, "price_pesos": 30})
    assert code == 200
    assert kctx.app.settings.get()["require_coin"] is True          # turning QR on makes the booth paid
    kctx.token = None
    st = j("GET", "/api/kiosk/state")[1]
    assert st["can_pay_qr"] and not st["can_start"]
    assert kctx.call("GET", "/api/kiosk/payqr.png")[0] == 404       # no code yet
    st = j("POST", "/api/kiosk/pay_qr", {})[1]
    assert st["state"] == "pay" and st["pay"]["status"] == "waiting" and st["pay"]["test"]
    code, h, body = kctx.call("GET", "/api/kiosk/payqr.png")
    assert code == 200 and h["Content-Type"] == "image/png" and png_ok(body)
    assert j("POST", "/api/admin/qr/simulate", {})[0] in (401, 403)  # admin only
    kctx.login()
    code, out = j("POST", "/api/admin/qr/simulate", {})
    assert code == 200 and "P30" in out["message"]
    kctx.token = None
    st = j("POST", "/api/kiosk/pay_continue", {})[1]
    assert st["state"] == "people"
    assert j("POST", "/api/kiosk/people", {"n": 2})[1]["state"] == "shoot"
    assert j("POST", "/api/kiosk/capture", {})[1]["state"] == "review"
    assert j("POST", "/api/kiosk/print", {})[1]["state"] == "done"
    assert len(kctx.app.booth.printer.jobs) == 1
    kctx.login()
    info = j("GET", "/api/admin/state")[1]["qrpay"]
    assert info["totals"]["test_pesos"] == 30 and info["totals"]["live_pesos"] == 0
    assert info["recent"][0]["status"] == "paid"


def test_kiosk_pay_cancel(kctx):
    j = kctx.j
    kctx.login()
    j("POST", "/api/admin/settings", {"qr_enabled": True})
    kctx.token = None
    j("POST", "/api/kiosk/pay_qr", {})
    assert j("POST", "/api/kiosk/pay_cancel", {})[1]["state"] == "idle"


def test_admin_key_saved_masked_and_removed(kctx):
    j = kctx.j
    kctx.login()
    code, out = j("POST", "/api/admin/settings", {"qr_enabled": True, "qr_provider": "paymongo"})
    assert code == 400 and "key" in out.get("error", "").lower()    # no key yet: cannot turn on
    code, out = j("POST", "/api/admin/qr/key", {"key": "pk_live_abcdefghijklmnop"})
    assert code == 400 and "PUBLIC" in out["error"]
    code, out = j("POST", "/api/admin/qr/key", {"key": LIVE})
    assert code == 200 and out["qrpay"]["has_key"] and out["qrpay"]["key_ends"] == LIVE[-4:]
    assert not out["qrpay"]["key_test"]
    for path in ("/api/admin/state", "/api/kiosk/state"):
        raw = kctx.call("GET", path)[2].decode()
        assert LIVE not in raw
    holders = [f.name for f in kctx.tmp.rglob("*") if f.is_file() and LIVE.encode() in f.read_bytes()]
    assert holders == ["qrpay_key.json"]                            # only the key file, nothing else (settings, logs)
    assert j("POST", "/api/admin/settings", {"qr_enabled": True, "qr_provider": "paymongo"})[0] == 200
    code, out = j("POST", "/api/admin/qr/key", {"key": ""})
    assert code == 200 and not out["qrpay"]["has_key"]
    assert kctx.app.settings.get()["qr_enabled"] is False           # live QR switched off with the key


def test_admin_key_check_against_fake_paymongo(kctx):
    srv = FakePayMongo(LIVE)
    try:
        kctx.app.booth.qr_base_url = srv.url
        kctx.login()
        assert kctx.j("POST", "/api/admin/qr/check", {})[0] == 400  # nothing saved
        kctx.j("POST", "/api/admin/qr/key", {"key": LIVE})
        code, out = kctx.j("POST", "/api/admin/qr/check", {})
        assert code == 200 and out["ok"] and not out["test"]
        kctx.j("POST", "/api/admin/qr/key", {"key": TEST})
        code, out = kctx.j("POST", "/api/admin/qr/check", {})
        assert code == 200 and not out["ok"] and TEST not in out["message"]
    finally:
        srv.close()


def png_ok(b):
    return Image.open(io.BytesIO(b)).format == "PNG"
