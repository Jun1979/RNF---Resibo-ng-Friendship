# RNF: Resibo ng Friendship

A receipt photobooth. The customer takes a photo, and a thermal printer prints it with a randomized, sari-sari-store-style receipt in Taglish humor.

Status: the whole app is written and tested in a software simulation (274 tests, real-Chrome screenshots). It has NOT been run on the real mini PC, printer, webcam, coin module or Wi-Fi hotspot yet. See [PROJECT.md](PROJECT.md) for decisions and the list of unverified items, and [docs/BENCH_TEST.md](docs/BENCH_TEST.md) for the hardware checks.

## What it does

1. Customer taps start, taps "Ilan kayo?" (1, 2, 3, 4+), smiles through a countdown, and sees the photo.
2. Print: a 1-bit dithered photo plus a random receipt (store name or the buyer's business name, items, total, hula, closing line, optional logo and promo QR).
3. Optional: "Want a soft colored copy? Scan this". Two QR codes (join the booth Wi-Fi, then open the photo). Photo only, no humor, kept in memory, link expires.
4. Admin (small Admin button on the idle screen, then PIN pad on screen): business name, logo (Browse), promo QR, humor lines, printer, camera, coin, digital copy, PIN.

## Layout

```
PROJECT.md           goals, decisions, open questions, next steps
THIRD_PARTY.md       upstream code and its license notices
app/                 Python backend + tests (kiosk server, booth logic, camera, printer, coin, QR, receipt, humor)
ui/kiosk.html        customer touch screen
ui/admin.html        hidden admin
content/humor/       built-in humor lines
deploy/              installer, systemd units, hotspot helper (UNVERIFIED on hardware)
docs/                bench test steps, parts list
```

## Try it on any Linux or Mac (no hardware)

```
pip install pillow numpy opencv-python-headless     # opencv only for a real webcam
python3 app/kiosk.py --data ./data                   # open http://127.0.0.1:8765/
python3 -m pytest app -q                             # optional: needs pytest, playwright not needed
```

With no settings the booth uses a test-pattern camera and a simulated printer, so you can click through the whole flow. Then open `/admin` (tap the small Admin button on the idle screen), create a PIN and set up the printer and camera.

## Install on the mini PC

See `deploy/install.sh` and [docs/BENCH_TEST.md](docs/BENCH_TEST.md). Run the bench test BEFORE selling a unit.

## Do not commit

- Customer photos or any test photo of another person.
- Secrets: admin PIN, keys, tokens. (`data/` is git-ignored.)
