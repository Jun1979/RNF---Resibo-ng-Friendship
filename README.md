# RNF: Resibo ng Friendship

A receipt photobooth. The customer takes a photo, and a thermal printer prints it with a randomized, sari-sari-store-style receipt in Taglish humor.

Status: the whole app is written and tested in a software simulation (274 tests, real-Chrome screenshots). It has NOT been run on the real mini PC, printer, webcam, coin module or Wi-Fi hotspot yet. See [PROJECT.md](PROJECT.md) for decisions and the list of unverified items, and [docs/BENCH_TEST.md](docs/BENCH_TEST.md) for the hardware checks.

## What it does

1. Customer taps start, taps "Ilan kayo?" (1, 2, 3, 4+), smiles through a countdown, and sees the photo.
2. Print: a 1-bit dithered photo plus a random receipt (store name or the buyer's business name, items, total, reminder, closing line, optional logo and promo QR).
3. Optional: "Want a soft colored copy? Scan this". Two QR codes (join the booth Wi-Fi, then open the photo). Photo only, no humor, kept in memory, link expires.
4. Admin (small Admin button on the idle screen, then PIN pad on screen): business name, logo (Browse), promo QR, humor lines, printer, camera, coin and QR payment, digital copy, PIN.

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

## Browser demo (try it on a phone or tablet)

`demo/index.html` is the whole booth flow in one file, with no server and no printer: pick how many, countdown,
review/retake, then the receipt appears on screen (and can be saved as an image), then the colored-copy screen.
It is built from the real `ui/kiosk.html` and the real `content/humor` lines, so what you see is what the booth shows.
Rebuild it after changing the UI or the humor lines: `python3 tools/build_demo.py`.

- Host `demo/index.html` on any static host (it needs no backend), or just open the file.
- The phone or tablet camera works only when the page is opened over HTTPS (or localhost). Over plain http it falls back to a test pattern.
- Everything stays in the browser. The photo is not uploaded anywhere. The QR codes on the copy screen are samples only.
- The layout follows the screen shape by itself (portrait or landscape).

## Windows test copy
Double-click `run_windows.bat`. See `docs/WINDOWS_TEST.md`.
