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

### Receipt generator (built: `app/receipt.py`, `app/humor.py`)

- Picks a store name, 4-6 distinct items (qty 1-3), a total, a **hula** (friendship fortune) and a closing line. Optional `--theme` (birthday, kasal, debut, barkada, graduation) guarantees 2 themed items and a themed closing line.
- Layouts: `short` (default: store, number and date, small photo, items, total, hula, closing; about 105-130 mm of paper at 203 dpi) and `full` (the approved sample plus hula, Code128 barcode, about 190 mm). Width in dots: 576 = 80 mm paper, 384 = 58 mm paper (printer width still unmeasured, so both are tested).
- Item price `0` prints `LIBRE`, so every total is `P0.00` until priced items exist. Non-zero prices work and are tested.
- Output is a 1-bit PIL image with a dithered photo. It does not talk to the printer yet (separate ESC/POS step).
- Customer row defaults to `SUKI` (no personal names). The approved sample image has dummy names; do not copy them.
- Needs Pillow (`app/requirements.txt`) and DejaVu Sans Mono on the kiosk (`fonts-dejavu-core`).

### Humor pool and "hula" (so buyers never get bored)

- Built-in pool in `content/humor`: 50 store names, 126 items, 74 closing lines, 57 hula lines (+ 25 theme lines). About 50 trillion distinct receipts. The pool is English-backbone Taglish; Bikol lines are NOT written yet (owner adds them, see below).
- Lines can carry tags: people `solo duo trio group`, time `umaga tanghali hapon gabi`, day `weekend weekday`. A tagged line shows only when ALL its tags match and is picked 4x more often. Closing and hula lines can use `{people} {araw} {oras} {percent} {years}` so the receipt looks like it guessed their friendship.
- "How many are in the photo" comes from the touch UI asking "Ilan kayo?" (1, 2, 3, 4+). Not detected from the photo; face counting was left out because it is unreliable and unverified. If unknown, the receipt just uses generic lines.
- No-repeat memory: recent store/item/closing/hula picks are skipped (history file, optional).
- Buyer's own lines (`data/humor_custom.json`, gitignored, per machine): add store names, items, closing and hula lines with tags and prices; switch built-in lines off; "custom-only" mode; own lines show up N times more often (setting, default 3, max 10); export/import backup. Invalid lines are rejected with a clear message; a corrupt file is moved aside so the kiosk still starts.

### Admin page (built: `ui/admin.html` + `app/admin_server.py`)

- Run `python3 app/admin_server.py` (data in `./data`, or `--data DIR`), open `http://127.0.0.1:8765/`. It has Store names / Items / Closing / Hula tabs, tag chips, auto-fill buttons, a built-in list with on/off switches and search, Settings and backup (file picker for import, no typed paths), and a live receipt preview (short/full, "Ilan?").
- Safety: listens on 127.0.0.1 only; rejects other Host headers; POST needs `X-RNF: 1`; text is always shown as text (no HTML injection); same validation as the built-in files.
- NOT done yet: the admin PIN and the Ctrl+Shift+Alt+S hotkey that opens this page (they belong to the kiosk UI), and serving the page from the kiosk's own backend.

### Planned: optional soft color copy (not built)

Idea from the owner, inspired by a competitor ad (a booth with a color preview and a QR digital copy; what it actually prints was not verified). After the receipt prints, the screen offers "Want a soft colored copy? Scan this". The customer's phone gets the color photo only, with no humor text.

- Decided: receipt prints first; the offer comes after. Image only (no humor text). Optional per buyer, off by default, switch in the hidden admin screen.
- Privacy (matches "photos are not stored by default"): the photo is kept only if the customer taps yes; one-time random link; deleted after download or after about 10 minutes; no gallery or listing.
- Delivery is OPEN: a Wi-Fi hotspot on the booth (offline, preferred) vs uploading to the internet (hosting cost, more privacy risk, not preferred). Whether the mini PC and its Wi-Fi adapter can run a hotspot is unverified.
- Maybe later: small buyer logo in the corner of the color copy (owner decides).
- A color PRINT would need a different printer type (dye-sub or ZINK) and dearer paper; prices not checked. The thermal printer stays black and white.

### Tests

`python3 -m pytest app -q` (121 tests): parsing and validation, tags and context, no-repeat picker, boost, custom store (tampered or corrupt file, import/export), HTTP API and safety rules, preview, a no-clipping stress test of every humor line at both paper widths, and a Code128 cross-check against reportlab. The admin page was also driven in a real Chrome (add/delete/disable/import controls, XSS attempt, error states) with screenshots checked by eye at 1024x600 and 390 px wide.

Try it: `python3 app/receipt.py --seed 7 --people 2 --when "2026-12-12 21:10" --text --out /tmp/r.png`

## Not yet verified

- Parts prices on Shopee, and the Resibo Prints selling price.
- Xprinter paper width (58 or 80 mm) and the Star model and emulation mode.
- Printer behavior on Linux with these exact models.
- Webcam quality needed for events.
- Whether shops and sari-sari owners will buy (demand in Albay and Bicol).
- Code review of the upstream base before relying on it.
- Receipt output on a real thermal printer (only checked as PNG on screen so far; dot density, contrast and the dithered photo need a paper test).
- The barcode is a valid Code128-B (matches reportlab's encoder) but has not been scanned by a real scanner. It is decorative anyway.
- Humor pool review: all new lines are drafts written by Claude and need the owner's tone check. `Aling Nena's Photo Corner` reads like a personal name and `TINDAHAN NI AteNG` has odd casing; both can now be switched off in the admin page.
- Bikol lines: none written. The owner adds them through the admin page or in `content/humor/bikol.txt`-style tagged lines (a loader for that file is not built yet).
- Whether buyers actually find the hula funny and personal (needs real customers; test at Infinity PC).
- The `short` receipt grew to about 105-130 mm with the hula. If paper cost matters, reduce items (`n_items`) or photo size.

## Next steps

1. Measure both printers (paper width, model number).
2. Owner reviews the new humor lines and adds Bikol ones. The receipt generator, hula, admin page and tests are done (see above).
3. Write the OpenCV webcam `hardware.py`, the ESC/POS print step, and the kiosk UI (Ilan kayo? buttons, hidden admin hotkey with PIN).
4. Bench test: webcam, printer and receipt output on the mini PC. Then the Linux kiosk. Then a demo unit at Infinity PC.

## Working rules

- Be direct and honest. Say what is unverified.
- Taglish, mostly English with Tagalog connector words.
- Deliver complete files, not diffs.
- Test and simulate before saying it works. For UI, take browser screenshots and check them.
- No personal names in UI text, receipts or browser-delivered files.
- Do not commit customer photos or secrets (admin PIN, keys).
