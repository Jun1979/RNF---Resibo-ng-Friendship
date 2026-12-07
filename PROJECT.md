# RNF: Resibo ng Friendship

Source of truth for this project. Update this file whenever a decision changes, so every new session starts from the same facts.

## Goal

Build and SELL a compact receipt photobooth. A customer takes a photo, and a thermal printer prints the photo plus a randomized sari-sari-store-style receipt with Filipino (Taglish) humor.

The selling points are the humor, per-buyer branding and local support. The hardware is not the selling point: imported units on Alibaba cost about USD 399-579 and a used unit was listed at about PHP 15,000.

## Business model (decided)

- Units are SOLD outright. No rental and no revenue share. The buyer keeps all income.
- Buyer types:
  1. Shops and stalls giving free branded receipts to their customers. Easiest to pilot; test first at Infinity PC.
  2. Sari-sari stores wanting a coin-operated booth. The coin acceptor is an optional add-on.
  3. Event operators needing a bigger kiosk with a better camera than a webcam.
- Selling price: NOT SET. A real cost per unit is needed first.
- Pilot order: type 1, then type 2, then type 3.

## Hardware plan

| Part | Choice | Status |
|---|---|---|
| Box | about 15 x 10 x 10 inch, tower layout (screen top, printer bottom, compute behind) | planned |
| Screen | APILL 7" capacitive touch HDMI LCD, 1024x600, PHP 1,859 (Shopee) | picked; landscape panel, needs display and touch rotation |
| Compute | small x86 mini PC, 4 GB minimum (8 GB safer), 128 GB SSD, 3+ USB, running Linux | to buy |
| Camera | USB webcam (a defective-laptop camera module with a USB cable is a fallback) | to buy or test |
| Printer | owner's used Xprinter (ESC/POS) and a used Star | must measure (see below) |
| Coin (optional) | coin acceptor plus ESP32 counting pulses over USB serial | idea only, untested |
| Missing | light ring, power supply, thermal paper rolls, cables, USB hub | to source |

Online purchases: search Shopee first, then Lazada.

## Software plan

- Base: murphynd/Receipt-Photobooth (MIT). See `THIRD_PARTY.md`.
- It is Raspberry Pi only (gpiozero, picamera2). Replace `hardware.py` with an OpenCV webcam version and remove PIR/GPIO.
- Strip the art-specific parts: fortune text, mascot, voice clips, artist QR and handle.
- Architecture: minimal Linux, auto-login, a systemd kiosk service, a Python backend (webcam, printer, humor generator) and an offline HTML touch UI in Chromium kiosk mode.
- Read-only or overlay root so a power cut does not corrupt the system.
- Hidden admin screen opened with Ctrl+Shift+Alt+S: business name, logo (Browse picker, no typed paths), promo line, QR, humor pool.
- Privacy: customer photos are NOT stored by default. Print, then delete.
- Coin module may reuse the ESP32 coin bridge idea from haliknihudas666/open-piso-wifi (MIT). Untested.

## Receipt design (approved sample)

576 px wide (80 mm), dithered photo. Header `* TINDAHAN *`, `SARI-SARI PHOTO STORE`, RESIBO NO., PETSA, CUSTOMER, items such as `1x Ganda`, `2x Ngiti`, `1x Kilig LIBRE`, `UTANG P0.00`, `TOTAL: P0.00 (Bayad: pagkakaibigan)`, `Walang palitan ng mukha.`, barcode.

The first sample was about 1,470 px tall, which is too long.

### Receipt generator (built, `app/receipt.py`)

- Picks a store name, 4-6 distinct items (qty 1-3), a total and a closing line from `content/humor`. Optional `--theme` (birthday, kasal, debut, barkada, graduation) guarantees 2 themed items and a themed closing line.
- Two layouts: `short` (default, about 98-115 mm of paper at 203 dpi: store, number and date, small photo, items, total, closing) and `full` (the approved sample: meta rows, subtotal/diskuwento/utang, payment note, Code128 barcode, about 172 mm).
- Width is in dots: 576 = 80 mm paper, 384 = 58 mm paper. Printer width is still unmeasured, so both are tested.
- Item price `0` prints `LIBRE`, so every total is `P0.00` until the pool has priced items. Non-zero prices work and are tested.
- Output is a 1-bit PIL image (Floyd-Steinberg dithered photo). It does not talk to the printer yet; the ESC/POS print step is separate.
- The customer row defaults to `SUKI` (no personal names). The approved sample image has dummy names in it; do not copy those.
- Needs DejaVu Sans Mono on the kiosk (`fonts-dejavu-core`) or a bundled copy. Needs Pillow (`app/requirements.txt`).
- Tests: `python3 -m pytest app/test_receipt.py -q` (30 tests, include a no-clipping stress test of every humor line at both widths, and a Code128 cross-check against reportlab).
- Try it: `python3 app/receipt.py --seed 7 --layout short --out /tmp/r.png`

## Not yet verified

- Parts prices on Shopee, and the Resibo Prints selling price.
- Xprinter paper width (58 or 80 mm) and the Star model and emulation mode.
- Printer behavior on Linux with these exact models.
- Webcam quality needed for events.
- Whether shops and sari-sari owners will buy (demand in Albay and Bicol).
- Code review of the upstream base before relying on it.
- Receipt output on a real thermal printer (only checked as PNG on screen so far; dot density, contrast and the dithered photo need a paper test).
- The barcode is a valid Code128-B (matches reportlab's encoder) but has not been scanned by a real scanner. It is decorative anyway.
- Humor pool review: `Aling Nena's Photo Corner` reads like a personal name, and `TINDAHAN NI AteNG` has odd casing. Owner to confirm or replace in `content/humor/store_names.txt`.

## Next steps

1. Measure both printers (paper width, model number).
2. Expand the humor pool to 100 lines (see `content/humor/README.md`). The receipt generator is done (see above).
3. Write the OpenCV webcam `hardware.py` and the ESC/POS print step so the base runs on a mini PC.
4. Bench test: webcam, printer and receipt output on the mini PC. Then the Linux kiosk. Then a demo unit at Infinity PC.

## Working rules

- Be direct and honest. Say what is unverified.
- Taglish, mostly English with Tagalog connector words.
- Deliver complete files, not diffs.
- Test and simulate before saying it works. For UI, take browser screenshots and check them.
- No personal names in UI text, receipts or browser-delivered files.
- Do not commit customer photos or secrets (admin PIN, keys).
