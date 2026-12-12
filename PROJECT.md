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

Status: BUILT and tested in simulation (see Tests). Not run on real hardware yet.

- Base idea: murphynd/Receipt-Photobooth (MIT, see `THIRD_PARTY.md`). In the end NO upstream code was copied: the webcam, printer, receipt, humor, QR and kiosk code are written fresh. The upstream was only the starting concept (Raspberry Pi only: gpiozero, picamera2).
- Architecture: Python backend `app/kiosk.py` on 127.0.0.1:8765 (stdlib http.server, no web framework) serving `ui/kiosk.html` (customer) and `ui/admin.html` (hidden admin). Chromium in kiosk mode inside `cage` shows it; systemd units in `deploy/`.
- Modules: `booth.py` (session, photo in RAM only, receipt counter), `camera.py` (OpenCV webcam, test-pattern camera, MJPEG preview), `printer.py` (ESC/POS raster GS v 0; device file, TCP, simulator), `coin.py` (ESP32 serial `COIN <pesos>` lines), `receipt.py` + `humor.py` + `humor_api.py` (receipt and humor), `qr.py` (own QR encoder, verified against reportlab and OpenCV), `copy_share.py` (optional colored copy), `settings.py` (validated settings, logo, admin PIN).
- Privacy: customer photos are never written to disk. The photo exists in RAM during a session and is dropped at the end, after idle, or about 2 minutes after printing.
- Admin: small Admin button on the idle screen (touch only, no keyboard shortcut), then on-screen number pad for the PIN. PIN of 6-12 digits (created on first use, PBKDF2-salted, 5 wrong tries lock for 60 s). Sections: Business (name, logo Browse picker, promo text and QR link, layout, theme, countdown, retakes, idle, screen rotation 0/90/180/270), Humor, Printer (detected-device dropdown, paper width, test page), Camera, Coin, Digital copy and Wi-Fi, Security (counters, change PIN). No typed file paths anywhere.
- Still open: read-only or overlay root so a power cut cannot corrupt the system (not set up).

## Receipt design (approved sample)

576 px wide (80 mm), dithered photo. Header `* TINDAHAN *`, `SARI-SARI PHOTO STORE`, RESIBO NO., PETSA, CUSTOMER, items such as `1x Ganda`, `2x Ngiti`, `1x Kilig ₱0.00`, `UTANG ₱0.00`, `TOTAL: ₱0.00 (Bayad: pagkakaibigan)`, `Walang palitan ng mukha.`, barcode.

The first sample was about 1,470 px tall, which is too long.

### Receipt generator (built: `app/receipt.py`, `app/humor.py`)

- Picks a store name, 4-6 distinct items (qty 1-3), a total, a **reminder** (friendly paalala, printed as `REMINDER:`) and a closing line. Optional `--theme` (birthday, kasal, debut, barkada, graduation) guarantees 2 themed items and a themed closing line.
- Layouts: `short` (default: store, number and date, small photo, items, total, reminder, closing; about 105-130 mm of paper at 203 dpi) and `full` (the approved sample plus reminder, Code128 barcode, about 190 mm). Width in dots: 576 = 80 mm paper, 384 = 58 mm paper (printer width still unmeasured, so both are tested).
- Item price `0` prints `₱0.00` (peso sign, not the word LIBRE), so every total is `₱0.00` until priced items exist. Non-zero prices work and are tested.
- Output is a 1-bit PIL image with a dithered photo. `app/printer.py` sends it to the printer as ESC/POS raster (simulated only so far).
- Customer row defaults to `SUKI` (no personal names). The approved sample image has dummy names; do not copy them.
- Needs Pillow (`app/requirements.txt`) and DejaVu Sans Mono on the kiosk (`fonts-dejavu-core`).

### Humor pool and reminders (so buyers never get bored)

- Built-in pool in `content/humor`: 50 store names, 132 items, 102 closing lines, 76 reminder lines (+ theme lines). The reminder replaced the old HULA fortune: it is written as a nudge, not a prediction. About 50 trillion distinct receipts. The pool is English-backbone Taglish; Bikol lines are NOT written yet (owner adds them, see below).
- Lines can carry tags: people `solo`, `many` (2 or more) and the narrower `duo trio group`, time `umaga tanghali hapon gabi`, day `weekend weekday`. A tagged line shows only when ALL its tags match; `duo/trio/group` lines are favored over `many`. **Audience rule:** every built-in closing and reminder carries a people tag, so one person (1) only gets one-person wording (ka/mo) and two or more only get group wording (kayo/ninyo); a test enforces this. Built-in items that sound group-only are tagged `many`. Your own untagged lines still fit any group size. Closing and reminder lines can use `{people} {araw} {oras} {percent} {years}` so the receipt looks like it guessed their friendship.
- Idle screen copy (owner chose "Option 3"): label OFFICIAL TROPA RECEIPT, headline RESIBO NG PAGKAKAIBIGAN, subtitle "May picture ka na, may resibo ka pa. Walang bayad ang saya!", button "Tap to start!". The buyer's business name shows as "sa <name>".
- Solo: tapping "1" asks "Solo ka lang? Mas masaya ang may kabonding" with "Ok lang, tuloy!" or "Hihintayin ko ang kasama" (back to the count). Solo receipts use heartwarming, still-cool lines (solo-only closing and reminder lines; drafts for the owner to review). Automatic solo detection from the camera is NOT built (unreliable, unverified); the touch question does the job.
- "How many are in the photo" comes from the touch UI asking "How many of you?" (1, 2, 3, 4+). Not detected from the photo; face counting was left out because it is unreliable and unverified. If unknown, the receipt just uses generic lines.
- No-repeat memory: recent store/item/closing/reminder picks are skipped (history file, optional).
- Buyer's own lines (`data/humor_custom.json`, gitignored, per machine): add store names, items, closing and reminder lines with tags and prices; switch built-in lines off; "custom-only" mode; own lines show up N times more often (setting, default 3, max 10); export/import backup. Invalid lines are rejected with a clear message; a corrupt file is moved aside so the kiosk still starts.

### Humor admin (built, now inside the PIN admin)

Humor tab of `ui/admin.html` through `/api/admin/humor/*`: Store names / Items / Closing / Reminder tabs, tag chips, auto-fill buttons, built-in list with on/off switches and search, Settings and backup (file picker, no typed paths), and a live receipt preview that also shows the buyer's logo and promo QR. The old standalone `admin_server.py` was removed (it had no PIN).

Safety of the whole server: 127.0.0.1 only; Host header must be localhost; every POST needs `X-RNF: 1`; everything under `/api/admin` needs the PIN session token; text is shown as text (no HTML injection); same validation as the built-in lines.

### Optional soft color copy (built, UNVERIFIED on hardware)

Idea from the owner, inspired by a competitor ad (what that booth actually prints was not verified). After the receipt prints, the screen offers "Want a soft colored copy? Scan this". The customer's phone gets the color photo only, with no humor text.

- Off by default, switch in Admin > Digital copy. The customer must tap the button (opt-in). Receipt prints first.
- Privacy: the JPEG (max 1280 px, no metadata) is kept in RAM only, behind a long random link. It expires after the set time (3-30 min, default 10) or after the allowed downloads (default 5), is erased when the customer taps Done, and is lost on restart. Max 20 live copies.
- Delivery: the booth's OWN Wi-Fi (USB adapter as access point with hostapd + dnsmasq, address 10.42.0.1). The screen shows two QR codes: 1) join the Wi-Fi, 2) open the photo link. The share server is separate from the kiosk, bound to the hotspot address only, and serves nothing but `/c/<token>`. When the feature is off, no Wi-Fi is broadcast.
- Unverified: whether the chosen USB adapter supports AP mode; Android "no internet" prompts; iPhone captive window that may not allow saving images (open the link in Safari). No internet upload is built (hosting cost, privacy risk).
- Maybe later: small buyer logo on the corner of the color copy. A color PRINT would need a different printer type (dye-sub or ZINK); prices not checked.

### Printed photo = what the customer saw (fixed 2026-12-08)

- Bug found on the first real print: the photo tile was a fixed 4:3 center-crop, so a 16:9 webcam picture lost its left and right edges and stickers placed there never printed; dark photos also dithered into a muddy blob.
- Fix (`receipt.tile_height`, `prepare_photo`): the tile now follows the real picture shape (height between 0.5x and 1.34x of the width) and the whole picture is fitted with white bars if needed, never cropped. Dark photos get a gamma lift toward a mid tone, then a light sharpen, then dither. Tests: edge marks survive, tile height limits, dark photo not a black blob.
- NOT verified on the real printer: the new look on paper. The browser demo (`demo/`) still uses the old 4:3 crop until rebuilt.

### Receipt text and admin fixes (2026-12-08)

- All items print in ONE text size. "Each item on one line" now only keeps a single line when the name fits at the normal size; otherwise it wraps to 2-3 lines in the same size (it used to shrink the name, which looked uneven).
- Photo tone: local contrast (OpenCV CLAHE, skipped if OpenCV is missing) before the dither, so a dark face against a bright wall keeps its features. Checked on a real webcam snapshot from the owner, not yet on paper.
- Admin > Business: uploading or removing a logo or sticker now saves the typed settings first (before, the name was only a draft and was lost when changing tabs). Cause is the most likely one; not reproduced on the owner's PC.
- Lighting: the webcam picture is dim indoors; a ring light or lamp in front of the face helps more than any software.

### Six "who is in the photo" buttons (2026-12-08)

- Screen: Solo (1), Duo (2 friends), Couple (2 in love), Many (3), Group (4 or more), Double date (2 couples, 4 people). The server turns the button into a head-count and humor tags (`humor.KIND_TAGS`): couple lines never reach friends and the other way round; double date also uses group lines. Old clients that send only a number still work.
- New tags `couple` and `double` for items, closings, reminders and quotes (30 items, 16 quotes, 10 closings, 6 reminders for each). Admin > Humor knows the tags and the preview has all six choices.
- Solo still asks "Just you?" first. Skip-able question was dropped: the customer picks the button.
- Not verified: how real customers react to the wording, and whether the Taglish lines for couples read well to the owner (please review in Admin > Humor and edit what feels off).

### Smart roast (online photo jokes, built, OFF by default)

- What it does: when the owner turns it on in Admin > Camera, each customer photo is shrunk (max 512 px, JPEG, no EXIF, RAM only) and sent over the internet to the Anthropic Messages API while the customer is on the "Looks good?" screen. The answer (up to 3 short observations about what the camera sees) becomes the first items on the receipt; the rest of the items are the normal random ones. Code: `app/vision.py`, `Booth._start_vision/_vision_lines`, `make_receipt(lead_items=...)`.
- Safety and privacy: OFF by default. Needs the buyer's own API key (saved in `data/vision_key.json`, mode 0600, never in `settings.json`, never sent to the browser, only "has key" is shown). Customers see "The photo is checked online for the receipt jokes. It is not saved." on the photo and review screens. The photo is never written to disk. Any failure (no internet, bad key, slow answer, daily limit, odd reply) just prints the normal receipt. Returned lines are filtered (length 12-72, plain characters only, blocklist) as a second safety net only; the prompt is the first.
- Owner responsibility: photos of customers (maybe children) leave the device when it is ON, and every check is billed to the key owner. Tell buyers; do not enable it where parents have not agreed. Settings: wait time (3-20 s), most checks per day (0 = no limit, default 300).
- Tests: local fake server checks the request (path, key header, JPEG body), HTTP errors, timeout, bad replies, no call when disabled or without a key, daily limit, key never in settings/state, no image files in the data folder. Admin card and customer notice were checked in screenshots.
- NOT verified: a real call to the live service (no key was available here; the `anthropic-version` header value and the reply shape come from memory and could not be confirmed from the docs page), how good the observations are on real faces and clothes, real latency and cost per print (no prices stated here), and the longer receipt on the real thermal printer. Test with your own key using Admin > Camera > "Test with the sample picture", then on a real photo, before selling this as a feature.

### Tests

`python3 -m pytest app -q` (367 tests, about 1 minute): humor parsing, tags, no-repeat picker, custom store; receipt rendering with a no-clipping stress test of every humor line at both widths; branding (logo, promo QR decoded back from the rendered receipt); QR encoder (matrix equal to reportlab for all versions 1-10 and decoded by OpenCV); ESC/POS encode/decode round trip, device-file and TCP printers; webcam through OpenCV using a generated video file; coin module through a pseudo-terminal (noise, partial lines, floods); booth session rules (idle wipe, retakes, coin refund, print failure keeps the photo); copy share (expiry, download limit, only `/c/<token>`); the kiosk HTTP server (host and header rules, PIN lockout, hostile settings, logo upload, camera stream); deploy files (`bash -n`, `visudo`, `systemd-analyze verify`, hostile Wi-Fi values rejected by the root helper).

The customer screen and the admin were also driven in real Chrome (1024x600 landscape and 600x1024 portrait) with screenshots checked by eye. That found and fixed: unreadable idle tag, camera preview cropping, unsaved text lost after a logo upload, and a camera test writing into a stale element.

Try it: `python3 app/kiosk.py --data ./data` then open http://127.0.0.1:8765/ . Receipt only: `python3 app/receipt.py --seed 7 --people 2 --when "2026-12-12 21:10" --text --out /tmp/r.png`

## Not yet verified

Hardware and field (nothing below has run on the real parts):
- Printing on the real Xprinter and the Star: dot density, contrast, dithered face quality, QR scan from paper (the promo QR is about 3-4 dots per module), paper width (58 or 80 mm), Star ESC/POS emulation mode. Only simulated and decoded back in tests.
- Real USB webcam: quality, low light, speed of the live preview, picture size.
- Touch screen rotation and tap position with cage and Chromium; the `deploy/` installer, systemd units, udev rules and sudo helper were syntax-checked but never run on a mini PC.
- Wi-Fi hotspot: adapter AP-mode support, dnsmasq/systemd-resolved port conflicts, phone behavior (see Digital copy).
- Coin module: the ESP32 firmware is not written; the booth only expects `COIN <pesos>` lines.
- Power-cut recovery; read-only root not set up.
- The barcode is a valid Code128-B (matches reportlab) but never scanned by a real scanner. It is decorative.

Business and content:
- Parts prices on Shopee, and the selling price.
- Whether shops and sari-sari owners will buy (demand in Albay and Bicol).
- Humor pool: all new lines are drafts written by Claude and need the owner's tone check. `Aling Nena's Photo Corner` reads like a personal name and `TINDAHAN NI AteNG` has odd casing; both can be switched off in the admin.
- Bikol lines: none written. The owner adds them in Admin > Humor.
- Whether buyers find the reminders and closings funny and personal (test at Infinity PC).
- The `short` receipt grew to about 105-130 mm with the reminder; with logo and promo QR it is longer. Watch paper cost.
- A rare 404 on one resource was seen once in a portrait Chrome run and not reproduced.

## Next steps

1. Measure both printers (paper width, model number). Pick a USB Wi-Fi adapter and check `iw list` for AP mode.
2. Bench test on the mini PC with `docs/BENCH_TEST.md`; record results in `docs/BENCH_RESULTS.md`; fix what fails.
3. Owner reviews the humor lines and adds Bikol ones in the admin.
4. Write the ESP32 coin firmware (only for the coin version).
5. Demo unit at Infinity PC; collect which lines flop.
6. Decide the selling price after a real cost per unit.

## Working rules

- Be direct and honest. Say what is unverified.
- Taglish, mostly English with Tagalog connector words.
- Deliver complete files, not diffs.
- Test and simulate before saying it works. For UI, take browser screenshots and check them.
- No personal names in UI text, receipts or browser-delivered files.
- Do not commit customer photos or secrets (admin PIN, keys).

- Screen orientation: the kiosk and admin pages follow the real screen shape (wide or tall) by themselves. If the screen is mounted turned, set Screen rotation in admin (Business). It rotates the page in the browser (CSS), so no OS or touch-matrix change is needed. Simulated at 1024x600 and 600x1024 with real clicks; NOT yet verified on the real touch panel.
- Browser demo: `demo/index.html` (built by `tools/build_demo.py` from ui/kiosk.html + content/humor, tested in Chrome at phone and tablet size, camera path tested with Chrome's fake camera only). For showing the product to buyers; it is not the booth software.


## Windows test copy (added)
- `run_windows.bat` + `app/run_windows.py` + `docs/WINDOWS_TEST.md`: run the real app on Windows before the Linux build. Bundled DejaVu fonts (`app/fonts/`), guarded `termios`, DirectShow camera probe, `WinSpoolPrinter` (RAW), on-screen simulated receipt, LAN IP picker for the colored copy, hotspot helper refused off Linux.
- Tested here (Linux): 302 tests, Windows-mode admin screenshots, sim receipt screenshot, wiped after DONE.
- **Unverified on real Windows:** Python 3.14 wheels, webcam (DSHOW), spooler RAW printing to Xprinter/Star, firewall prompt for the copy server, camera privacy settings.

## UI look (kiosk and admin)
- One visual system for both pages: cool-grey "counter" background, white "paper" surfaces, deep-blue ink, signage-blue buttons, one yellow price-tag accent (only the idle stamp and the banner edge). No gradients, no offset shadows, no dashed borders.
- Font: DM Sans only, bundled in `ui/fonts/` and served from `/assets/` so the booth never needs the internet (OFL, see THIRD_PARTY.md). The demo build inlines it.
- The idle screen is a receipt that prints in on the counter (zigzag edges, dotted rule, Total line that shows the coin price). Screens fade in once when they appear; the step line (How many, Photo, Check, Print) shows where the customer is. Reduced-motion is respected.
- Admin keeps its layout and classes; only colours, type and spacing changed, so the on-screen keyboard and all flows behave as before.
- Verified: 325 tests, screenshots at 1024x600, 600x1024 and rotated 90, sticker/solo/QR/keyboard flows. Not verified: look on the real APILL 7" panel (colour and brightness differ per screen).

- Language rule: all fixed text on the kiosk screens, admin screen and receipt labels is English. Only the humor pool (content/humor and the buyer's custom lines) stays Taglish/Bikol. Kiosk title is now "Friendship Receipt"; sticker names are English (old switched-off names still map via companions.RENAMED).

## Receipt format update (free receipts)
- When no item has a price, the receipt prints no peso amounts at all (no AMOUNT column, SUBTOTAL, DISCOUNT or ON TAB). The TOTAL line becomes a creative total (PRICELESS, PERFECT PAIR, UNCOUNTABLE ...), one per receipt, picked from the new editable pool `content/humor/total.txt` (kind "totals", tags solo/duo/couple/many/group/double, max 26 letters; editable in the hidden admin Humor tab). Priced receipts still show amounts and a peso TOTAL.
- Labels: RECEIPT NO. -> MEMORY ID, "With you:" -> "Featuring:", quote now sits under "Little Notes to Keep". "(Paid with: friendship)" and the BFF discount line are removed.
- Repeat avoidance: Picker's recent-pick memory (last 60 per kind, persisted) covers quotes, reminders and totals too.
- Tested: full pytest, rendered full-layout receipt checked by eye. Not yet verified on the real printer paper.

## Kiosk fixes (camera message, stickers, Back)
- Shoot screen: if no camera picture arrives it shows "No camera picture" with the reason, retries every 3 s, and has "Try again" and "Owner: open admin" (goes to the PIN login, not around it). Real cause of the missing camera on the test PC is not verified; check the reason text shown.
- A Back button on the shoot screen ends the session (coin credit is refunded) and returns to the start screen.
- Admin: "How many stickers float at the start" now accepts 0 (customers add their own with + Sticker).
- Start screen total shows PRICELESS when the price is 0 (no more peso 0.00).

## Smart roast check + photo tone settings
- Admin > Camera > Smart roast: "Recent online checks" lists the last 20 checks (time, worked/FAILED, seconds, the lines or the error). Kept in memory only, no photos. Optional testing switch "print a * before each smart-roast item" so the owner sees which receipt lines came from the online check (turn off for customers).
- Admin > Camera > Photo tone: brightness, contrast, local contrast, sharpness, auto-brighten, and dithering (Floyd-Steinberg, Atkinson, Ordered, Plain B/W), with a Preview (live camera, else sample), Save and Back to normal. Defaults print exactly like before (tested).
- Not verified: how each dither looks on the real printer paper. Try Atkinson/Ordered on the Xprinter and pick by eye.

## Smart roast: editable prompt, token counter, clearer reasons
- First real online check worked (answer in about 3 s) but returned no lines: the old prompt told the AI to return nothing for dark or plain photos. The built-in style text is now looser (joke about lighting, pose, background; empty only if the picture is black/unreadable).
- Admin > Camera > Smart roast has an editable "What the AI is asked to do" box (+ "Use the built-in text"). The safety rules (no age, gender, race, looks, religion...), tone/language/length and the JSON format are always appended after it, and the word filter still runs, so editing cannot remove them.
- Token counter: per check and total since the booth started (in/out, as reported by the service). Tokens are billed even when no line comes back. Cost per token not verified here.
- "No lines" now says why: the AI sent nothing, or the safety checks removed the lines it sent.

## Camera stability (Windows)
- Likely causes found in the code (NOT yet confirmed on the real PC): (1) every admin refresh/save re-probed all camera numbers by opening them, which disturbs a camera already in use, so it vanished or went black; (2) webcams send black frames while waking up and the first frame was accepted; (3) no retry after a release, and no fallback when the camera number changes.
- Fixes: the probe runs only on first use or on "Look for cameras again" (which releases the camera first), never while the booth holds it; start-up skips black wake-up frames and uses MJPG first, plain mode second; one retry with a short pause; on Windows falls back to another camera number and shows a note. Tested with fake OpenCV objects only, not a real webcam.

## Mirror settings
- Admin > Camera now has two switches: "Mirror the live view" (selfie-style preview, on by default) and "Also mirror the photo itself" (review picture, print, digital copy; OFF by default so signs and shirt text print readable). Before, one switch mirrored both, which printed reversed text. Stickers keep the spot the customer chose on the live view in either combination (tested).

## AI service choice, privacy notice, tuned photo defaults
- Photo tone defaults are now brightness 20 and contrast -10 (local contrast 100, sharpness 70), the values the owner tuned on the real printer; dark webcams printed too dark before.
- Smart roast service is selectable in Admin > Camera: Claude (Anthropic), GPT (OpenAI) or DeepSeek, each with its own saved key and an editable model name (empty = default: claude-haiku-5-5, gpt-6.1-terra, deepseek-flash). OpenAI and DeepSeek use the Chat Completions format with the photo as a base64 image. A model name left over from another service falls back to the default. "Save and test with the sample picture" saves first.
- Checked in the vendors' docs (web search, Dec 2026): DeepSeek now accepts images on deepseek-flash through api.deepseek.com; OpenAI chat models accept base64 images. NOT verified with real keys: model names, per-call cost, answer quality, speed. Older DeepSeek models were text-only; if DeepSeek answers 400, the model name is the first thing to check.
- Privacy notice: after Tap to start the customer must tap "I agree, continue" (or "No thanks", which ends the turn and refunds coin credit). The built-in text follows the real settings (photo taken at Snap, not stored, digital copy minutes, online jokes service name, children). The owner can turn it off or write their own in Admin > Business > Privacy notice. This is a plain notice, not legal advice: check Philippine Data Privacy Act obligations for your use before selling.

## Camera stability v2, online-aware notice, roast-style jokes (Dec 2026)
- **Black webcam (root cause on the real PC still unconfirmed).** Camera now stays on between customers (Admin → Camera → "Keep camera on", default on), a stuck all-black picture triggers an automatic reopen, OpenCV console noise is quiet, and fallback only tries known cameras (no more DSHOW "can't be used to capture by index" probing). Admin → Camera shows how many times it restarted because of a black picture. If it keeps happening: use a USB 2.0 port directly on the PC (no hub) and check the cable.
- **Online detection.** `Booth.ai_online()` = Smart roast on + key set + AI host reachable (background TCP check on port 443 every 20 s; never blocks a screen). The "Before we start" notice and the kiosk AI note follow it: online = "photo is sent over the internet to <service>"; offline or Smart roast off = "Your photo stays on this booth. It is not sent over the internet." (+ a line that online jokes are off when the key is set but there is no internet). When offline the AI call is skipped and logged ("no internet, so the online jokes were skipped") so no tokens are spent and the receipt uses the booth's own jokes.
- **Roast-style default prompt.** Lines must be gentle roast jokes with a punchline, not descriptions; no leading quantity; shop names (Temu, Shopee, Divisoria, ukay-ukay, CDR-King) allowed only as an item joke. Safety rules (no age/gender/race/body/looks etc.) stay fixed and cannot be edited away. Quality with real Claude/GPT/DeepSeek is UNVERIFIED: judge it on real photos and edit the prompt in Admin if needed.
- Tests: 399 passed. Notice screenshots checked for offline and online variants.

## Smart roast peso balance meter + DeepSeek cutoff fix (Dec 2026)
- Admin → Business (first card): prepaid-load style meter in pesos. Owner types the credit loaded in the AI service and presses "Load credit (new bill)" (restarts the used amount at zero); each online check subtracts tokens × price × exchange rate. Shows remaining ₱, bar (red at 20% or less), used/loaded, estimated checks left. File: data/vision_meter.json. `vision.Meter`, endpoint `vision/meter`.
- It is an ESTIMATE only. Default prices (USD per 1M in/out, public price pages checked Dec 2026, sources disagree for DeepSeek): Claude Haiku 5.5 0.10/0.50, GPT-6.1 Terra 1.00/5.00 (was GPT-5 mini 0.25/2.00 until OpenAI shut it down Dec 11, 2026), DeepSeek Flash 0.44/1.32 (peak; off-peak half). Editable in Admin. The exchange rate (58) is a PLACEHOLDER; the owner must set today's rate. The service's own dashboard is the real balance. The meter warns but does not block checks at zero.
- Input tokens per check (~1000) are per call, not cumulative: system prompt + shrunken photo, no history is sent. The "since the booth started" counter is the running total.
- DeepSeek/OpenAI-style call: DeepSeek max_tokens raised 400 → 1200. The failure "sent no lines" with exactly 400 out was the answer being cut off (the model likely thinks first). Real-key retest needed.

## V2.0: Event type (photo strip) next to Friendship Receipt (Dec 2026)
- **One repo, one setting.** `edition` = friendship | event | both (Admin → Business → first cards "Booth type and event strips"). friendship (default) keeps the old flow. event = start → layout → one photo per frame → review → print. both = the customer first picks "Friendship Receipt" or "Photo Strip". Shortcut for preparing a unit: `run_windows.bat event` (or both/friendship) or `python3 tools/set_edition.py event`. This is NOT a lock: the code of both is always installed; the owner can change it in Admin.
- **Templates (app/event.py), generic designs drawn by code, no copyrighted characters:** Souvenir (polaroid), Film strip 2, Photo strip 3, Photo strip 4, Grid 2x2, Big and two, Stagger 2, Big and three, Tall and two (free layouts), Gazette, Wanted. All checked at 80 mm (576 dots) and 58 mm (384 dots). Owner can switch layouts off; event name, small line, thank-you line, logo and promo QR print on every strip. Adding a layout = one dict (frames, columns/rects, ratio, style).
- **Flow details:** each frame has its own 3-2-1 countdown (first photo waits for the Snap tap in "tap" mode, the others follow automatically after a short pause); the review shows every photo with "Retake N" per frame (shares the retake allowance); retake returns straight to review. Event mode has no stickers, no jokes, no Smart roast call and no digital copy. Pictures live in RAM only and are wiped when the turn ends (right after printing).
- **Verified:** 414 tests pass; browser run on the test-pattern camera (landscape and portrait screenshots checked): mode screen, layout selector, 3 and 4 photo sessions, review, simulated receipt. NOT verified: print time and real dither look of a 3-4 frame strip on the real thermal printer (long strips take longer than a receipt: measure it), and a real webcam run.
- **Not done yet (ideas):** owner-uploaded background/frame designs per template, digital copy for strips, per-event numbering/counter, humor line on the strip, selling edition price list.

## Smart roast: "sent no lines" root cause (Dec 2026)
- Two real failures showed exactly 968 in / 400 out: the Anthropic call had max_tokens 400 and Haiku 5.5 (adjustable effort / thinking) used the whole limit before writing the JSON. Fix: `MAX_OUT_TOKENS = 2000` for Anthropic and DeepSeek (OpenAI-style 2400). Only used tokens are billed, so the cap costs nothing extra. A cut-off is now reported as "cut off at the token limit" (stop_reason max_tokens / finish_reason length) instead of "sent no lines".
- Cost seen on the real unit: 18 checks used about ₱0.02 on Claude (meter), i.e. very cheap. Retest with the real key is still needed; if the model keeps using the whole cap, switch model (Admin → model name) or ask for lower effort (parameter not verified, not sent).

## Edition "both": first screen is the two choices (Dec 2026)
- With edition = both, the idle screen no longer shows "Friendship Receipt / Tap to start". It shows the business name (or "Photo Booth") and two buttons: Friendship Receipt and Photo Strip. Tapping one starts the session (coin rule applies: buttons are disabled until enough credit), the privacy notice comes next, then the chosen type goes on (people screen or layout screen). "No thanks" returns to the first screen. The separate "What would you like?" screen is only a fallback. friendship-only and event-only keep their single start button. Checked in the browser (event path, friendship path, No thanks).

## Colored GIF copy for event strips (Dec 2026)
- Event mode now offers the digital copy too. When `copy_enabled` is on, after printing a strip the customer taps "Get a colored GIF of your photos on your phone". The booth builds an animated GIF from all frames of that one transaction (`copy_share.make_gif`: 480 px side, 700 ms per frame, 128 colors, shrinks until under the size cap, loops forever) and also keeps the first frame as a JPG.
- The share page `/c/<token>` shows "Save GIF" and "Save first photo". `/c/<token>.gif` and `.jpg` are the only served paths. Only the main asset counts toward max downloads.
- Frames stay in RAM only; they are wiped when the session ends (or right after printing when the copy is disabled). No text or stickers on the GIF.
- Tested: test_event.py GIF tests, full suite 420 passed, browser run of the strip -> done -> copy screen. UNVERIFIED: GIF size/quality on a real phone over the booth Wi-Fi, real webcam.

## Background changer + dress-up stickers (Dec 2026)
- **Dress-up stickers** (REMOVED in the Dec 11 art clean-up below; this was `app/accessories.py`, ids `a:<name>`): Party Hat, Curly Hair, Band-Aid, Mustache, Sunglasses, Crown, Clown Nose, Bow Tie, Halo. Original drawings in code, cropped tight, each with its own starting size (`DEFAULT_H`). Available in BOTH booth types. The "+ Sticker" button opens a tray (Dress up / Friends) so the customer picks which one; the receipt's "With you" line ignores them. Setting `accessories_enabled` (default on). Event type: stickers placed before photo 1 stay on every frame (nothing floats by itself, `sticker_max` forced 0).
- **Background changer (Event only)**: the customer taps Background, picks one and sees it live. Segmentation = MediaPipe selfie model converted to ONNX (`app/models/selfie_seg.onnx`, 0.4 MB, Apache-2.0, see THIRD_PARTY.md) run by OpenCV `cv2.dnn`, about 12 ms per picture on a 2-core PC. No new package, no internet. `app/segment.py` (cut-out), `app/backdrops.py` (backgrounds). Backgrounds are drawn in code (6 plain colors, 3 gradients, 6 patterns) plus "My own background", "Blurred" and the owner's own pictures (Admin > Business > Background changer, Browse picker, max 12, 2.4 MB each). Nothing pre-loaded as image files.
- Each frame keeps its camera picture + stickers in RAM, so changing the background on the review screen redoes all frames. Wiped with the session. Settings `event_bg` (default on) and `event_bg_off`. If OpenCV or the model is missing the button is hidden and Admin says so.
- Verified: model output equals the original (max diff 0.00005); full suite 434 passed; browser run (sticker tray, live background, 2-frame strip, print preview, GIF copy, admin screens). UNVERIFIED: real webcam people in real light (mask quality on hair/cluttered walls), speed on the real mini PC, how the dithered strip looks on the real printer with a pattern background (plain White/Midnight prints cleanest).
- Not done: stickers that snap to the face automatically (needs face detection), re-placing stickers in the review screen.

## Three separate packages / installers (Dec 2026)
- `tools/make_package.py --edition friendship|event|both|all` (or double-click `build_windows.bat`) builds `dist/RNF-Friendship`, `dist/RNF-Event`, `dist/RNF-Both` (folders + zips). Each holds only what that unit needs (no tests, no data, no review drafts) and a file `edition.lock` that FIXES the booth type: `settings.locked_edition()` overrides the saved setting, the Admin dropdown is replaced by a "installed as ..." line, and the `run_windows.bat event` shortcut is ignored. The Friendship package has no background-changer model.
- `Install_RNF.bat` (inside each package): calls `run_windows.bat setup` (venv + packages, needs Python 3 and internet once) and puts a Desktop shortcut named for the type. `installer/rnf.iss` + `build_windows.bat` also make `RNF-<type>-Setup.exe` when Inno Setup 6 is installed (installs to `%LOCALAPPDATA%\RNF-<type>`, no admin).
- Verified on Linux: package contents per type, line endings, lock logic, and each extracted package really starts its own type (`app/test_package.py`). UNVERIFIED (no Windows machine here): `Install_RNF.bat`, the Desktop shortcut, `build_windows.bat`, the Inno Setup `.iss` and the resulting Setup .exe. Test one on a clean Windows PC before selling. It is not a compiled program: it still uses the PC's Python like `run_windows.bat`.

## Owner on/off per humor kind, receipt font + size preview, one-QR multi-pick copy (Dec 2026)
- **Humor**: each kind (Store names, Items, Closing, Reminder, Quote, Total) has its own "Use built-in ..." switch in the Humor tab (`settings.builtin_off`). The owner's own lines and the typed business name always print. Store names, Items and Closing keep the built-in lines as a safety net when switched off with none of the owner's (the receipt must always have them); Reminder, Quote and Total are simply left out (Total prints PRICELESS).
- **Receipt font**: Business tab > Receipt look has Font (DejaVu Sans Mono or Liberation Mono, both bundled, both have the peso sign), Text size, and a Fine-tune slider (70-150%). A live preview under them renders the receipt with the unsaved choices (`/api/admin/humor/preview.png?face=&pct=&font=`). Settings: `receipt_face`, `receipt_scale`. Anonymous Pro was tested and dropped (no peso sign).
- **Copy page**: one QR ("Scan to open your photo") when `copy_wifi_qr` is off; two QRs (join Wi-Fi, then open) when on. The phone page offers up to 4 copies with checkboxes: colored photo, animated GIF of the pictures, receipt look in color, receipt look as GIF (pictures swap frame by frame). One pick downloads that file; several download as one ZIP. Friendship booth has one picture, so only the two static copies. The owner switches each type in Digital copy tab. Receipt copies carry the printed receipt text (jokes); previews on the page never use up downloads.
- **Internet auto-detect is NOT done**: the phone can only open the link when it is on the same network as the booth, so internet alone cannot replace the Wi-Fi QR. Owner turns the Wi-Fi QR off when customers' phones are already on the shop Wi-Fi. A cloud relay (Hostinger) would fix this but breaks the "nothing leaves the booth" promise: open decision.
- Fixed: in edition "Both" with no privacy notice, tapping a mode on the first screen did not advance (the follow-up action was dropped while busy).
- Unverified: look of Liberation Mono on the real printer; receipt copies on real phones over the real hotspot.

## Camera guide that follows the frame shape (Dec 2026)
- Event shoot screen: the live preview now shows a white window plus dimmed outside area with the exact part of the picture the current frame keeps (1:1, 4:3, portrait, and per-frame shapes of the free layouts). Same vertical bias as the print crop (`event.FIT_CENTER_Y`). Hidden when nothing would be cut. Friendship receipts are not cropped (whole picture fits), so no guide there.
- Verified in a browser with the test-pattern camera (grid 1:1 and tall layouts). Not yet seen with a real webcam. Stickers are still placed on the whole picture, not only the window.

## Upload any picture size (Dec 2026)
- Admin uploads (own sticker, background, logo) are shrunk in the browser to what the booth really uses and sent as WebP (transparency kept), so the old "Picture is too big (max 1.5 MB)" no longer appears for normal photos. Limit now 60 MB original. Server limits are unchanged (a safety net for other clients). Files on disk are still PNG/JPG after the booth's own processing.
- Tested in headless Chromium with a 27.5 MB transparent PNG: stored as 480x480 PNG, 0.46 MB, corner stays transparent. Not tested on the Windows test PC's browser yet; if its browser cannot shrink a picture it says so and asks for a smaller file.

## Own sticker limit 60, no "Featuring" line by default (Dec 2026)
- Own stickers: limit raised from 12 to 60.
- The receipt no longer prints "Featuring: <sticker names>" under the photo (accessories like horns or a salakot are not companions). New switch in Business > Stickers ("Print a Featuring line...", setting `print_sticker_names`, default off) brings it back. Stickers still appear on the photo itself.

## Own stickers can be "Dress up"; mouse-wheel resize (Dec 2026)
- Business > Stickers: each of the owner's own stickers has a "Dress up" checkbox (`sticker_dress`). Marked ones show in the "Dress up" group of the tray (with the hats), start smaller (0.28), are not floated at the start and are never named on the receipt.
- Stickers: drag moves, pinch with two fingers resizes, swipe away removes. There is NO rotation. For mouse users (no touchscreen) rolling the wheel over a sticker resizes it (new). Pinch itself is still untested on a real touchscreen.

## Sticker rotation (Dec 2026)
- Stickers can be turned: twist with two fingers (together with pinch resize), drag the round turn handle that shows above the sticker touched last (mouse or finger, snaps to upright and quarter turns), or Shift + mouse wheel. Plain wheel still resizes.
- The server turns the sticker the same way when it composes the photo (`rot` clockwise degrees in `companions._stick`); the value is sent as `r` per sticker and is mirrored with the picture when the camera is mirrored. Old clients without `r` still work.
- Verified in a browser (handle drag, Shift+wheel, captured photo). Two-finger twist is NOT tested on a real touchscreen.

## Aesthetic event templates and handwriting title fonts (Dec 10, 2026)

Why: the Facebook competitor check (Receipts for Keeps, a Legazpi photobooth with a price list, a flipbook booth) showed customers pick booths that look pretty and themed. Owner asked for event templates and art/handwriting fonts that look aesthetic.

- **5 new event templates** (all drawn by code in `app/decor.py`, no copyrighted characters): Party bunting 2x2, Ribbon duo, Elegant strip 3, Scrapbook 3 (cards with washi tape), Arch window. Each has a script title, sparkle/heart rule and double-line frames. Event templates can still be switched on or off per event in the hidden admin screen.
- **Title font setting** (`title_font`, hidden admin > Business > Receipt look): Receipt font (default), Pacifico, Great Vibes, Cookie, Courgette, Kalam, Handlee, Patrick Hand. It changes the business name on the receipt and the event title on strips. Live preview in the admin, with a "Preview as" list so each event template can be seen with the chosen font before saving.
- Script text is drawn 3x bigger, shrunk, then thresholded, so curves stay smooth in pure black and white. Thin fonts get extra stroke (Great Vibes, Cookie, Kalam, Handlee, Patrick Hand).
- Colour copy: slots may now carry a mask (7th value) so the arch keeps its white corners in the colour receipt and GIF.
- Fonts are SIL OFL 1.1, bundled in `app/fonts` with licenses in `app/fonts/licenses` (see THIRD_PARTY.md). Sacramento, Allura and Parisienne were tested and left out: strokes too thin for the thermal head.
- Tests: `app/test_decor.py` (all fonts, all new templates at 384 and 576 dots, no overlaps, arch mask in colour copy, settings, preview API). Full suite: 482 passed. Admin checked in a browser with screenshots.
- **Unverified**: how the script fonts and the tape/bunting hatching look on the real thermal printer (the simulation is black and white dots, but the real head can fill in fine hatching). Test print needed. Not built: flipbook mode (a different product idea, needs video and a larger printer or phone delivery) and owner-uploaded template backgrounds.
- Competitor price points seen are per-event rentals. We sell units outright, so do not copy their price list as our price.

## Photo printers and DSLR/mirrorless cameras (Dec 10, 2026)

Owner question: a stiffer, photo-paper-like print, and support for the customer's own cameras later.

**Printer options (checked/unchecked):**
- Dye-sub photo printers (Canon SELPHY CP1500, DNP, Mitsubishi, HiTi) give real photo paper in colour. Lazada listed the SELPHY CP1500 at about P10,400 (discounted from P15,990, one seller, Dec 2026) and compatible ink+paper sets (108 sheets) from about P550 to P3,600 depending on seller and brand. Shopee could not be searched from here (no results); check Shopee by hand. Per-print cost is not verified: divide the set price by 108 for a rough number, and note that compatible sets vary in quality.
- Inkjet tank printers (Epson L-series) on 4R photo paper: cheaper per print, but need regular use or the heads clog. Not checked.
- Instax/ZINK: small, higher cost per print, does not fit the receipt layout. Not built.
- Thermal label printer with cardstock tag roll (stiffer paper, still black and white) speaks TSPL/ZPL, not ESC/POS. NOT built.

**Built (new printer kind `photo`):** the booth renders the same receipt or strip, puts the colour photos back (2x size, smooth text) and sends one picture to a printer installed in the system. Windows: PowerShell `win_print.ps1 -Fit`. Linux: CUPS `lp -d <name> -o fit-to-page`. Settings: printer, paper 4x6/5x7/6x8, "twin strip" (a tall strip prints twice on one sheet with a cut guide). Hidden admin > Printer. The photo is written to a temp file only for the print and deleted right after. Thermal stays the default.
- **Unverified:** everything on real printers. CUPS/Windows drivers decide borderless and media size, so "fit-to-page" may leave white edges on a real SELPHY; may need a media option per driver. Print speed per sheet is not measured.

**Camera sources:** new source `gphoto:auto` (Linux, `gphoto2 --capture-movie` live view as the preview and capture picture) listed in the admin when `gphoto2` sees a camera. Tested only with a fake gphoto2 program. Live view is smaller than the camera's real photos. Full-resolution capture (`--capture-image-and-download`) and Windows (digiCamControl) are NOT built. Cameras with an HDMI-to-USB capture card or "webcam mode" already work as a normal webcam, no code needed.
- Tests: test_printer.py (photo page, twin strip, OS command, temp file deleted, booth colour page), test_camera.py (fake gphoto2). Photo printer admin screen checked in a browser.

## Sticker sheet, phone filters and the 60-second window (Dec 10, 2026)

- **Sticker sheet** (event template `sticker6`): the customer takes ONE picture and it prints 6 times as round stickers with a dotted cut line ("CUT ALONG THE DOTS"). Works on a thermal roll of sticker paper (black and white) or, with the photo printer, in colour. The circles are slots with a mask, so the colour copy keeps them round. It is hand-cut: there is no die-cut or auto-cutter. Not verified on a real sticker roll (how well the adhesive paper takes the dithered photo).
- **Filters on the phone copy page** (`app/filters.py`): Original, Warm, Cool, Black & white, Sepia, Matte fade, Vivid, Dreamy, Film, Rose. The customer taps a chip (a link, so the page still needs no JavaScript), all previews update, and every download (photo, GIF, receipt, receipt GIF, ZIP) uses that filter. Preview chips and downloads match (the Film grain uses a fixed seed). A filtered download still counts as ONE download. Filters are applied on the booth to the stored JPEG/GIF (a second JPEG save, small quality loss). Owner switch: Digital copy tab > "Colour filters". Results are cached in RAM for the link's life only.
- **Time window** (`copy_seconds`, default 60, 20 to 300, Digital copy tab): the clock starts when the QR is shown. After that the link dies, the booth clears the photo and goes back to idle. The kiosk screen shows the seconds left; the phone page has a draining bar (CSS only) and a "Time is up" cover at the end.
- **Honest risk:** 60 seconds from the QR includes joining the booth Wi-Fi, opening the page, picking a filter and saving. That is tight for a first-time user; watch it at the Infinity PC demo and raise the setting if people are cut off. The demo should also be tried with a real phone: not verified here (only a desktop browser with a phone-sized window).
- Tests: test_filters.py (filters, GIF/JPEG, cache, download counting, window, page, booth reset), test_decor.py (sticker sheet).

## Sticker shapes, optional cut line, and move/zoom before printing (Dec 10, 2026)

- **Sticker sheet shapes** (event templates): `sticker6` round (6), `stickersq` rounded square (6), `stickerrect` portrait rectangle (4). Owner switch in the hidden admin (Business > Receipt look): "Sticker sheets: dotted cut line". Off = no line and the stickers sit close together, for pre-cut sticker paper. Not verified on real sticker paper.
- **Move / zoom on the review screen (before print)**: the customer can drag, pinch, wheel or use + / - (up to 3x) to centre or tighten the picture, then Print. Friendship type: drag the photo directly. Event type: "Move / zoom N" under each frame opens a window with the exact frame shape, then Done. Stickers move with the picture because the stickers are part of the whole picture before the crop. Server side: `Booth.reframe(z, ox, oy, index)`, `view_box()` (same maths as the old centre crop, so the default view is identical to before; tested), `/api/kiosk/full.jpg` and `/api/kiosk/fullframe/<i>.jpg` give the whole picture to the screen. Everything stays in RAM and is wiped by `end()`.
- Side effect: event pictures in the colour copy / GIF are now cut to the frame shape the customer chose (before, they were the whole camera picture).
- **Limits / unverified:** pinch and drag were tested with a mouse and the wheel in a desktop browser, not on a real touchscreen. Zoom 3x of a 720p webcam picture is soft (about 430 pixels wide); good enough for a thermal print, soft in colour. The online "smart roast" check runs on the first picture and is not repeated after a zoom.
- Tests: test_reframe.py (view maths, stickers move with the picture, event frame, privacy, printed result, sticker shapes with and without line).

## Watchdog (Dec 10, 2026)

Why: systemd already restarted a crashed booth (`Restart=always`), but nothing noticed a booth that was alive and stuck, a receipt stuck on "printing", or a frozen webcam, and the Windows test copy had no restart at all.

- **Self-check** (`app/watchdog.py`, `Monitor` thread inside the booth): every 5 s it asks the booth's own web server `GET /api/health` (that call also tries the main booth lock for 2 s, so a deadlock shows up). 5 misses in a row (about 25 s) = the booth logs `hung` and exits with code 70; whatever started it starts it again. One slow answer is forgiven.
- **systemd** (`rnf-kiosk.service`): `Type=notify`, `WatchdogSec=30`, `Environment=RNF_SUPERVISED=1`, `StartLimitIntervalSec=0`. The booth sends `READY=1` when up and `WATCHDOG=1` only while the self-check passes. Even a fully frozen process (the check thread cannot run) is killed by systemd after 30 s.
- **Windows test copy** (`app/supervisor.py`, used by `run_windows.bat` and the Windows auto-start script): starts the booth and restarts it when it exits (1, 2, 4 ... 30 s), when it stops answering, and after 6 restarts in 5 min waits 60 s (crash loop). Exit code 0 = closed on purpose (supervisor stops too); code 75 = owner pressed Restart in Admin (restarts at once). After a restart the browser window is NOT opened a second time (`RNF_RESTARTED=1`); the open page reconnects by itself. `run_windows.bat` first stops an old supervisor so two supervisors never fight over port 8765.
- **Stuck "printing"**: `Booth.unstick_printing()`: after 180 s (longer than the 120 s OS print timeout) the customer goes back to the review screen with the usual printer error, and coin credit is given back. Each print job now carries a job number, so a job that finishes late (or after the session ended) can no longer flip the screen to "done" or leave an old photo in the next customer's session (this also fixes an older race where `end()` during printing could be overwritten).
- **Frozen webcam**: no new picture for 6 s = `camera stopped sending pictures`; the existing Preview code closes and reopens the camera on the next request.
- **Frozen touch screen browser** (Linux only): the kiosk page polls `/api/kiosk/state` every 0.7 s. If the last thing the booth heard from the screen was the kiosk page and it has been silent for 120 s, the booth runs the fixed root helper `rnf-display-restart` (sudoers: no arguments). Limits: 5 min between restarts, 3 per hour. An open Admin page never counts as a frozen screen (Admin requests mark the screen as "admin").
- **Admin** (hidden admin, Security tab): Watchdog card with running time, starts and problems today, the last 10 events, an on/off switch (`watchdog_enabled`, default on; when off it still pings systemd so systemd does not kill the booth) and "Restart the booth software" (only when a supervisor exists, and only when no customer is using the booth).
- **Log**: `data/watchdog.log` (times and reasons only, no customer data, about 100 KB then rotated to `.old`). Written by both the booth and the supervisor.
- **Tests**: `test_watchdog.py` (41 tests: notify socket, journal, monitor decisions, stuck printer and late job, screen restart limits, health route and stuck lock, Admin restart rules, frozen camera, supervisor with real child processes, real SIGTERM/SIGINT, shipped files). Simulations run on this Linux machine: a booth whose lock was frozen after 6 s was detected, exited with 70 and restarted by the supervisor in 1 s; `kiosk.py` with a fake systemd socket sent READY then WATCHDOG every 5 s and went silent when the process was frozen with SIGSTOP; the Windows launch chain (`supervisor.py` -> `run_windows.py`) restarted after SIGKILL with one browser open and stopped cleanly on Ctrl+C; the Admin Restart button restarted a supervised booth. A real signal test found and fixed a supervisor deadlock (Event.set inside a signal handler).
- **Unverified (be honest with buyers):** real systemd `Type=notify`/`WatchdogSec` (only the notify messages were simulated and `systemd-analyze verify` was run on the unit file for syntax; systemd itself was not running here); the screen restart helper with real cage/Chromium; the Windows pieces on real Windows (TerminateProcess, console signals, the PowerShell line that stops an old supervisor, `pythonw` without a console window); the 180 s print release and 6 s camera limit were chosen, not measured on the real printer and webcam; a frozen PC or kernel hang is not covered (needs a hardware/BIOS watchdog, depends on the mini PC). Checks to run on the bench: docs/BENCH_TEST.md section F.

## AI Photo Fun: third booth type (Dec 11, 2026)

Client request: a third choice on the first screen next to Friendship Receipt and Photo Strip. The customer picks a scene, a character and something to hold (words on buttons), takes one photo, and an online image AI turns the photo into that picture. Then Print, or scan a QR to get it on the phone.

- **Owner switch, OFF by default** (`aifun_enabled`, hidden admin > AI Photo Fun tab). It adds a tile to whatever the edition offers, so edition "both" + AI = 3 tiles; edition "friendship" + AI = 2 tiles. Off = the booth behaves exactly as before.
- **Only feature that needs the internet.** The other two types never do. `aifun_offline`: `hide` (default: the tile disappears when the AI service cannot be reached, checked in the background every 20 s with a plain TCP connect, or when today's limit is used up) or `message` (tile stays, greyed, "Not available right now"; tapping it explains and the customer picks another).
- **Flow** (`app/booth.py`): tile -> privacy notice (now has an AI line when AI is on) -> `ai_scene` -> `ai_char` -> `ai_prop` -> `ai_consent` (owner can turn off or reword) -> `shoot` (one photo, no stickers, the one universal frame) -> `ai_wait` (background thread; never idle-wiped; gives up after timeout + 10 s and ignores a late answer) -> `review` (move/zoom, **Print**, **Scan QR to get it on your phone**, **New AI picture**) or `ai_fail` (**Try again**, **Take a new photo**, **Print my own photo** in the same frame, **Cancel**). Tries per turn = 1 + the Retakes setting; a new photo also uses a try.
- **Where the prompt comes from** (`app/aifun.py build_prompt`): only the three picks (each button word has an owner-editable description: `Label = what to draw`), the owner's style line, and fixed rules that cannot be removed (keep each person recognizable; do not change skin tone, body, age or gender; nobody thinner/older/younger/more attractive; family friendly; no text, logos or famous characters). Nothing about the people's looks is ever written by the booth. Owner lists are checked on save: 2-40 choices (was 2-16), short, and a blocklist refuses adult, gore, real weapons, drugs/alcohol, hate symbols, religion, politics, body/age words and famous characters.
- **Services** (`aifun.py`): Google Gemini (`generateContent` with the photo inline and image output; falls back to the newer `/v1beta/interactions` endpoint on 404), OpenAI (`/v1/images/edits`, multipart, 1024x1024, quality low/medium/high), and `mock` = an offline "TEST PICTURE (NO AI)" poster for trying the screens. Meta is not built: no public image-edit API was found. The photo is shrunk to 1024 px and re-encoded (no EXIF) before it leaves. Key in `data/aifun_key.json` (mode 0600, never in settings, never sent back to the admin page). Daily limit (`aifun_daily_limit`, default 100), timeout 15-180 s (default 60), log of the last 20 results (no photos) and worked/failed counters in Admin, "Save and test (one picture)" button.
- **Print**: the AI picture in the Souvenir (polaroid) frame, shaped like the returned picture, with the event name and a line like "Astronaut with Hammer, Outer space". **QR**: the existing local booth Wi-Fi share page (no cloud); picking QR instead of printing ends the turn as served. **Storage**: camera photo and AI picture in RAM only, wiped when the turn ends; the phone link follows the Digital copy window (`copy_seconds`, `copy_ttl_minutes`), so there is no separate "keep AI photos" setting.
- **Tests**: `app/test_aifun.py` (32): lists, blocklist, prompt contents, settings validation, reply shapes, Gemini and OpenAI request shape against a local fake server (key in header, shrunk JPEG, 404 fallback, 403, blocked, bad picture, slow reply), mock, key file, booth flow (3 tiles, consent on/off, wait -> review, fail -> retry -> plain photo, new photo, timeout and late answer, end during wait, QR instead of print, daily limit, offline hide/greyed, coin credit back, no picture files on disk), server + admin endpoints. Dummy-data run through the real kiosk server: AI print, AI retry + QR only, Friendship Receipt, Photo Strip, offline hide/greyed; output pictures checked by eye.
- **Unverified (be honest with buyers):** no real Gemini or OpenAI call was made (no key here): the request formats follow the providers' Dec 2026 docs and are tested only against a fake server; real picture quality, likeness, waiting time and cost per picture are unknown. The kiosk screens were not seen in a real browser (no browser could be downloaded here); the page script was syntax-checked and its screen logic run with a stub page. Not tried on the real touchscreen, printer or photo printer.

### AI Photo Fun: Gemini model choice and "Compare all 3" (Dec 11, 2026)

Client request: an option for each of the three Google picture models, and a way to see what each one makes.

- **Admin > AI Photo Fun** (Google Gemini chosen): a **Model** list with the peso price per picture beside each, `Other` for a typed model name, a **Picture size** list shown only for Gemini 3.1 Flash (`0.5K` cheaper, `1K` sharper; `aifun_gemini_size`, default `1K`), and **Pesos per US dollar** (`aifun_usd_php`, default 64.065, 1-1000). Prices are Google's list prices of Dec 11, 2026 in USD (`GEMINI_MODELS` in `aifun.py`): 2.5 Flash Image $0.039 (about P2.50), 3.1 Flash Image $0.045 at 0.5K (P2.88) or $0.067 at 1K (P4.29), 3 Pro Image $0.134 at 1K (P8.58). Change them there if Google changes them.
- **Compare all 3 Gemini models** button (`/api/admin/aifun/compare`): saves the settings, takes the live camera picture if the camera is on (else the sample picture), runs the same test picks through all three models at the same time and shows the three results side by side with seconds taken and peso cost. With a real key it first asks to confirm the total cost (about P13.96 with 3.1 at 0.5K, P15.37 at 1K). It counts as 3 pictures against the daily limit and is refused when fewer than 3 are left. Only for Google Gemini or the test service. Results are kept only in the reply (no file on disk); the log shows "owner test (model)".
- **Request shape** (Google docs read Dec 11, 2026): `POST /v1/models/{model}:generateContent` with `generationConfig.responseFormat.image` = `aspectRatio 1:1` and `imageSize` (`512` or `1K`; not sent for 2.5 Flash, which has one size; Pro gets `1K`). On 400/404 it tries the older `/v1beta` shape (`responseModalities` + `imageConfig`) and then `/v1beta/interactions`.
- **Quota message**: a 429 from Google stops at once (no retry through the other shapes) and shows "Google refused: the quota is used up (429). These picture models have no free use, so the Google project of this key needs billing turned on (Google AI Studio, Billing). Then try again."
- **Tests**: `app/test_aifun.py` now 36 (size per model, fallback to older shapes, 429 billing message after one call, peso prices, settings refusals, compare with the test service and with a fake Google server where one model answers 429, daily limit). Dummy-data run through the real kiosk server: compare returned three pictures in 1.4 s (each model at its own path and size), and a customer turn used the chosen model and size.
- **Unverified:** no real call to Google was made from here; whether Google really applies the `512` size, and the real quality and time of each model, are unknown until the owner's key has billing on.

### AI Photo Fun: black camera photo guard (Dec 11, 2026)

First real run: the webcam gave a black frame at the snap, the booth sent it, and Gemini drew five made-up people. With a real photo the result kept the customer's face. The request itself was fine (the photo is in it, as Google's editing example shows).

- **Booth check before any call** (`aifun.dark_reason`, `booth.capture`): average brightness below `aifun_min_brightness` (0-120, default 20) or brightness spread below `aifun_min_detail` (0-60, default 6, a flat one-colour picture) = not sent. Nothing is paid and no try is used; the customer stays on the photo screen with "The camera did not catch you. Let's take the photo again: face the light and stand in front of the camera.", the auto countdown stops and a Snap button waits for them. From the 3rd dark photo in a turn: "Please tell the owner." Each one is written to the AI log in Admin and to the Watchdog list (`camera_dark`, counted in problems today). Both limits are in Admin > AI Photo Fun; 0 turns a check off.
- **Last guard in `aifun.py`** that cannot be turned off: no photo, a photo under 64 px, a totally flat one, or an empty/non-JPEG body is never sent to Gemini or OpenAI ("not asked, nothing was charged").
- **Owner tests** (Save and test, Compare all 3) refuse a dark camera photo before anything is counted or billed, and now show the photo that was sent next to the AI pictures. The AI log shows the photo size sent.
- **Prompt** now follows Google's editing wording ("Using the provided photo of the real people ... edit this exact photo. Keep exactly the same people ...; do not add or replace anyone."), the fixed rules add "same number of people, do not invent new people", and the built-in style no longer says "movie poster" (an owner who saved the old built-in style gets the new one). The photo now goes before the words in the request.
- **Reply**: Gemini 3 draft pictures from thinking (`thought: true`) are skipped; the last final picture is used.
- **Tests** (`app/test_aifun.py`, 45): photo really in the request and the same picture, no photo / tiny / flat / empty = no call, draft pictures skipped, dark limits and settings, black camera at the booth (no call, no try used, message, log, watchdog, then a good photo goes through), owner tests refuse a black photo. Dummy-data run through the real kiosk server showed the same.
- **Unverified:** the thresholds were set from test pictures, not from the owner's webcam; the new kiosk screen state was syntax-checked only (no browser here).

### AI Photo Fun: OpenAI models from the key itself (Dec 11, 2026)

With an OpenAI key every picture failed: "The model 'gpt-image-1-mini' does not exist." That was the booth's built-in OpenAI model, and OpenAI no longer offers it (the gpt-image-1 family was shut down Oct 23, 2026; the price page no longer lists the mini). Which picture models a key can use also differs per account.

- **Check which picture models my key can use (free)** (Admin > AI Photo Fun, OpenAI; `/api/admin/aifun/models`): asks OpenAI `GET /v1/models` with the saved key (makes no picture) and keeps only `gpt-image*` / `chatgpt-image*` names that are not shut down. The list is kept in memory; saving a new key clears it. Save and test asks again first, and refuses (before any billing) a model the key cannot use, naming the ones it can.
- **Model picker** for OpenAI like Gemini's: GPT Image 2.5 Sunburst / Flare, 2.6 Sunburst / Flare, plus any other picture model the key reports, each marked "your key can use it" or "NOT available to your key", with Other for a typed name. Prices are **estimates** (OpenAI bills by tokens): 2.5 about $0.014 / $0.021 / $0.061 at low / medium / high (P0.90 / P1.35 / P3.91 at 64.065), from a public Sep 2026 output-token measurement plus about $0.008 for the photo and words. 2.6 shows "price not published": check the OpenAI usage page after a test picture.
- **Model used** (`aifun.pick_openai_model`): the owner's pick when the key can use it, else the first usable one (Sunburst first), else the general default `gpt-image-2.5-sunburst`. Shut-down names (`gpt-image-1`, `gpt-image-1-mini`, `dall-e-2`, `dall-e-3`) are never sent.
- **Plain refusals** (`aifun._openai_plain`): model not found (pick a current model; if it still fails, verify the organization), organization must be verified (where to click), 429 no credit (API is paid separately from ChatGPT Plus; add credit in Billing), 401 key refused (use a platform.openai.com key starting with sk-). Any key-like text a service echoes (`sk-...`, `AIza...`) is cut out of every error before it is shown or logged.
- **Tests**: 50 in `app/test_aifun.py` (model list filter, retired names, picks, plain refusals with key text removed, admin check and test refusing an unusable model before billing, booth using a usable model). Dummy-data run through the real kiosk server with a fake OpenAI: old saved `gpt-image-1-mini` setting, check, test and a customer turn all used `gpt-image-2.6-sunburst`.
- **Unverified:** no real OpenAI call from here; per-picture prices are estimates; whether OpenAI hides models from `/v1/models` that the key could still use is unknown.

### AI Photo Fun: 30 built-in scenes, lists up to 40, pages on the kiosk (Dec 11, 2026)

Client request: many more scenes.

- **Built-in scenes: 30** (`DEFAULT_SCENES`). The first 8 are unchanged; added 12 Philippine places and themes (Mayon Volcano, Chocolate Hills, Banaue Rice Terraces, Boracay beach, El Nido lagoon, Intramuros, Vigan street, Jeepney ride, Sari-sari store, Rice farm, Town fiesta, Manila Bay sunset) and 10 general ones (Candy land, Dinosaur park, Pirate ship, Wild West town, Ancient Egypt, Snow land with penguins, Cloud castle, Robot city, Circus show, Safari). All pass the same family-safe word check as the owner's own lists. A booth that saved its own scene list keeps it; "Use the built-in lists" in Admin brings in the 30.
- **Every list** (scenes, characters, things to hold) now takes 2 to 40 choices (`MAX_OPTIONS`), up to 8000 letters.
- **Kiosk**: the pick screen shows 12 big buttons per page with "Previous", "1 / 3" and "More scenes" (or "More characters", "More things") under them; the pager hides for 12 or fewer. Turning a page keeps the turn alive (ping). The page starts again at 1 for each new list.
- **Tests**: 52 in `app/test_aifun.py` (30 scenes with the Philippine places, 40 accepted, 41 refused, 8000-letter limit, picking the 30th scene at the booth). Kiosk paging run in Node with a stub page: 12 + 12 + 6 buttons, Previous/More disabled at the ends, a tap on page 3 sends the right number, characters list (10) shows no pager.
- **Unverified:** the pick screen was not seen in a real browser (none can be installed here); button sizes are the same as before, so 12 per page should fit a landscape or portrait screen, but check it on the touchscreen.

### AI Photo Fun: 30 built-in characters, 10 matching things to hold for each (Dec 11, 2026)

Client request: characters up to 30, and after a character is picked, the things to hold should go with that character, 10 each.

- **Built-in characters: 30** (`DEFAULT_CHARACTERS`). The first 10 are unchanged; added 10 Filipino ones (Datu, Maharlika warrior, Maria Clara, Barong gentleman, Jeepney driver, Magsasaka, Mangingisda, Tinikling dancer, Basketball star, Diwata) and 10 general ones (Ninja, Cowboy, Firefighter, Pilot, Scientist, Mermaid, Viking, Samurai, Detective, Racecar driver). All pass the family-safe word check.
- **Things to hold per character** (`DEFAULT_CHARACTER_PROPS`, 10 each, e.g. Pirate: Cutlass, Treasure map, Telescope, Parrot ...; Chef: Lechon, Pancit ...). After the customer picks a character, the kiosk offers only that character's list (`aifun.props_for`): the owner's own list for it, else the built-in list for it, else the general "Things to hold" list (for a character the owner added). Names match without caring about spacing or capitals. A broken saved list falls back instead of stopping the booth. Picking a different character clears the earlier thing picked.
- **Admin > AI Photo Fun > Things to hold for each character**: pick a character, edit its list (2 to 40 lines, up to 4000 letters), or "Use the built-in list for this character". Saved as setting `aifun_char_props` ({character: lines}, at most 40 characters, same word check); only characters still in the Characters list are saved. "Use the built-in lists" also clears these. The general list stays for characters with no list of their own. A booth that saved its own general list before this change now shows the built-in per-character lists for the 30 built-in characters.
- **Tests**: 58 in `app/test_aifun.py` (30 characters each with 10 valid things, fallback to the general list, owner list wins and can be removed, refusals, booth offers the matching list and the last of 10, a new character clears the old pick, admin gets the 30 built-in lists). Dummy-data run through the real kiosk server: built-in, owner's own, owner-added and last characters each showed the right things and reached review; a refused word was refused on save. Admin editor and kiosk paging run in Node with a stub page.
- **Unverified:** not seen in a real browser (none can be installed here); check the new Admin editor and the things screen on the touchscreen.

### Camera fixes itself when the picture goes black; AI picture never just goes home (Dec 11, 2026)

Client request 1: the webcam preview goes black after a while and only comes back after Admin > Camera > Look for cameras again + Save.

- **Cause (from the code; not seen on the real webcam):** the "stuck black" check only fired for a picture darker than 1.5 out of 255. A webcam that loses its picture usually sends a nearly black picture with a little sensor noise (about 3-10), so the booth kept showing it forever; only the owner's button closed and reopened the camera. Also, when the camera did fail, the live view stream simply ended and the screen kept the last (black) picture, because the kiosk only re-asked for the stream when no picture had ever loaded. Not the cause but fixed too: a camera whose driver hangs inside read() was released while read() still ran, which can crash the program on Windows.
- **Black check** (`camera.is_dead_black`): dark (mean < 10) AND flat (spread < 4); a dark room still has detail and is not restarted. Used by the camera thread (after `camera_black_seconds`, default 4) and by the receipt / photo strip capture (a black photo is not printed: the camera restarts and the customer snaps again).
- **Self-repair** (`Preview`, setting `camera_auto_fix`, default on): black, frozen or not answering -> close and reopen; from the second try it first looks for cameras again (what the owner's button does); if the saved camera does not open it uses the same camera under another number (Windows) or the same name at another /dev path (Linux), without changing the owner's setting. A camera that opens black again waits 2, 4, 8 ... up to 30 s between tries (covered lens, dark shop). With the camera kept on, the booth's tick reopens it in the background so it is ready for the next customer. The live view stream stays open while the camera restarts (a grey picture once a second), and the kiosk shows "The camera is restarting by itself" and keeps watching for as long as the photo screen is on.
- **Watchdog list:** `camera_problem` (counted as a problem), `camera_switched`, `camera_fixed`, `camera_lost` (no picture for 30 s, counted). Admin > Camera shows "Fixed by itself N time(s)".
- **Windows:** OpenCV on Windows only gives camera numbers, not names, so "find it again" there means trying the other numbers. If Windows switches the USB port off to save power, the code can only reopen the camera after Windows wakes it; the Windows power setting is the owner's step.

Client request 2: after the photo, the AI step shows its progress bar, then the booth goes back to the main screen with no picture.

- **Cause (from the code and a dummy-data run with a slow fake OpenAI):** the booth waited 60 s; newer OpenAI picture models (gpt-image-2.6) can take longer. The request then failed with "did not answer in time", the "Sorry, the AI picture did not work" screen showed, and after the normal 45 s idle time the turn ended, so the owner came back to the main screen. The reason went to Last problem only, not the Watchdog list. The waiting screen itself was already safe from the idle timer.
- **Fixes:** built-in wait 120 s (Admin 15-300; a saved 60, the old built-in value, is read as 120); the error screen says "The AI took longer than N seconds" and waits at least 120 s before the turn ends; every failure is written to the Watchdog list (`ai_fail`, counted) and Last problem; an unexpected error in the AI step always shows the error screen. A picture that comes after the booth stopped waiting is shown if the customer is still on the error screen (it is billed anyway); one that comes after the customer left is logged as "billed by the AI service, not shown" (`ai_late`). Once the photo is sent, the AI service bills it even if the booth stops waiting; that cannot be cancelled.
- **Tests:** `app/test_camera.py` 10 new (black check vs dark room, noisy black restarts, waits longer when it stays black, stream stays open, self-repair off ends the stream, moved camera found by name, rescan on the second try, stuck driver not released during read, background reopen); `app/test_aifun.py` 64 (wait 120 and old 60 raised, failure screen + log, crash in the AI step, error screen not idle-wiped early, late picture after leaving, black receipt photo not printed). Dummy-data runs through the real kiosk server: webcam turning black -> 2 s later grey, then picture back in the same stream, Watchdog problem + fixed, capture works; fake OpenAI answering in 70 s -> picture shown; answering in 40 s with a 15 s wait -> "took longer than 15 seconds" screen still there after 65 s, Watchdog ai_fail.
- **Unverified:** not tried on the real Windows webcam or with real OpenAI timings; the black thresholds come from test pictures.

## Photo strip makeover: green screen, drawn backgrounds, event frames (Dec 11, 2026)

(The drawn backgrounds, frames and stickers of this section were removed later the same day: see "Drawn art removed, AI Art maker" below. Green screen, plain colours, own imports and the pickers stay.)

Client request: a nicer photo strip with clean backgrounds, a green screen for a clean cut-out, scenery backgrounds and cute event frames.

- **Green screen** (`app/chroma.py`, numpy + Pillow only, no OpenCV, no internet): how much the cloth colour beats the other two channels, compared with the calibrated cloth, then a smooth ramp, a small median and a blur for soft edges. Green light bounced on hair and shoulders is removed most at the soft edge and gently inside. Blue cloth works too. Admin > Booth type: "How the person is cut out" = Cut-out program (the offline selfie model, unchanged default) or Green screen cloth; **Calibrate green screen** measures the empty cloth (it refuses a picture that is not mostly cloth, a red/grey picture, or a cloth too dark) and saves its colour and a tolerance; sliders for how much green to remove, edge softness and green glow; a live preview from the camera on a checkerboard or a background (`/api/admin/chroma.jpg`, admin only). About 20 ms per 640x480 photo.
- **Backgrounds** (`app/scenery.py`, all drawn in code with fixed seeds; no copied art): Clean (6 studio + 9 plain colours), Scenery (13: beach, tropical sunset, mountains, rice terraces, city night, starry night, garden, cherry blossom, forest, underwater, snowy night, rainbow sky, galaxy), Party (8 + 5 patterns: fireworks, party lights, balloons, hearts, fiesta flags, gold sparkle, stage curtain, Christmas lights). 42 built-in in total; rendered at the exact size and cached (24). The owner can add up to 40 own pictures (was 12); names may not repeat a built-in name in any letter case. Setting `event_bg_default` = the background each new strip starts with.
- **Event frames** (`app/photoframes.py`): see-through overlays drawn at the photo's exact size, laid over every photo of the strip (thermal, colour printer and digital copy): Birthday, Kiddie Party, Wedding, Debut, Christmas, Graduation, Fiesta, Christening, Anniversary, New Year, Valentine, Baby Shower (each with its own words in the bundled script fonts) and Clean White, Polaroid, Gold Elegant, Film Roll. Settings: `event_frame` (frame for this event), `event_frame_text` (own words on the built-in frames, max 32), `event_frame_pick` (customer may change it), `event_frame_off`. Own frames: PNG/WebP with a see-through middle (checked), up to 40, 2.4 MB each. Sticker sheets get no frame (a frame would be cut off).
- **Kiosk:** Background and Frame buttons on the photo screen and on review; the picker has tabs per group and pages of 12 big buttons, like the AI picks; the chosen frame shows live over the camera while posing. Changing the background or frame on review re-does all photos.
- **Admin:** Browse for one picture / many / a whole folder (each named after its file, up to 40 at a time) for backgrounds and frames; tiles with on/off and remove. Fixed on the way: the old background tiles referred to names that did not exist in that part of the page, so the page could fail once the owner had added own backgrounds.
- **Owner's setup for the green screen:** a matte green cloth hung flat with no wrinkles, even light on the cloth (no strong shadows), people 1 to 2 m in front of it, no green clothes, press Calibrate once with nobody in view, then choose Green screen.
- **Tests:** `app/test_greenscreen.py` 13 (fake green-screen photo with uneven light, folds, noise, hair strands and green spill: cloth removed, person kept, hair kept, no green rim; blue cloth; calibrate refusals; every background and frame at odd sizes; own-frame checks; booth flow; settings; HTTP for kiosk and admin). Dummy-data run through the real server with a fake green-screen webcam: calibrate, strip starts on Studio White + Birthday, customer picks Beach + Fiesta, 3 shots in 0.3 s, changes to City Night + Graduation on review, thermal strip and digital copy made.
- **Unverified:** not tried on a real cloth, real light or the real webcam; no browser could run here, so the kiosk and admin screens were checked with a script DOM, not by eye; the strips were checked as rendered pictures. Dark backgrounds print heavy on the 1-bit thermal paper; the light studio backgrounds print cleanest.

## Drawn art removed, AI Art maker (Dec 11, 2026)

Client request: remove the companions, stickers, frames and backgrounds that were drawn in code (they looked home-made next to the AI pictures) and make real art with the AI service instead.

- **Removed:** `app/scenery.py` (studio, scenery and party backgrounds, 6 patterns), `app/accessories.py` (9 dress-up stickers), the 8 drawn companions and the 16 drawn event frames. No art file of the owner's was in the repo, so nothing supplied was deleted. `app/decor.py` (fonts and small decorations on the thermal strip layouts) is still there.
- **Kept:** green screen, 12 plain colours and soft washes (White, Light Grey, Cream, Black, Sky Blue, Bubblegum, Mint, Sunshine, Midnight, Sunset, Ocean, Candy), "Words only" (the owner's words at the foot of each photo, no drawing, offered only when words are typed), Browse one / many / folder imports, the pickers. The Sticker button is hidden until the owner has stickers; the Frame button until there is a frame or words. Old saved choices (`g:Beach`, `g:Birthday`, `b:...`, `a:...`) fall back quietly to plain / no frame / no sticker; a kiosk request for an old drawn id gets "That frame is not available".
- **Art maker** (`app/artmaker.py`, hidden Admin screen: Ctrl+Shift+Alt+S, or hold the Security tab 3 seconds): uses the service, key and model saved in AI Photo Fun. 66 ideas: 24 backgrounds (Studio, Scenery, Filipino places, Party), 14 event frames (birthday, kids party, wedding, debut, Christmas, New Year, graduation, fiesta, baptism, anniversary, valentine, Halloween, company party, reunion), 16 stickers, 12 companions. Each has an editable description (`art_prompts`, only edits are stored, checked against a block list); fixed words are always added (plain key colour, no text, no logos, no people for backgrounds, family-friendly). "Pick a starter set" picks 40 (14 / 10 / 10 / 6). The cost shows before anything is sent (estimate from the model price x AI Photo Fun's exchange rate, or the owner's own `art_php_each`), then "Check and make", then "Yes, make them". Up to 40 per batch, 3 at a time, Stop button. Results wait in RAM (at most 48) with Keep (optional new name; saved through the same store checks as a Browse import, a free name like "Panda 2" when taken) or Discard / Discard all. Words only are sent: no photo of anyone.
- **See-through art:** frames and stickers are asked for on flat pure green (blue for ideas that need green, e.g. Christmas), then `chroma.py` cuts it with a tolerance measured from the picture's own edge and strong despill. Frames are stretched to 1280x960 (never cropped) and must pass the own-frame check (see-through middle); stickers are cropped to the art. A picture that already has real transparency is used as it is. Unusable answers are refused with a plain message (no plain background, middle covered, nothing left).
- **Safety:** the key is read only when a picture is asked for; never in settings, logs, the art files or the admin page (`/api/admin/art/state` returns only has_key); errors go through `aifun.redact`. The AI log notes "art maker (kind)" and time only. After Keep the art is on the booth and works offline.
- **Tests:** `app/test_artmaker.py` 13 (idea list and store-safe names, description checks, settings, prompt words, prices, clean-up of test art for every kind incl. no green rim, refusals, batch / keep / discard / free names, limits, one bad picture does not stop the rest, OpenAI and Gemini word-only calls against a local fake server incl. key redaction and the spent estimate, HTTP endpoints incl. confirm required and login required). Other tests changed to use own art. Full suite: 601 passed; the 3 known environment failures remain (package start for event/both, one receipt picture test).
- **Dummy-data runs:** real booth server, plain White + words, picks Sunset, old Graduation id refused, Midnight on review, thermal strip + digital copy. Art maker: the real admin screen code (script DOM, no browser here) against the real server with the test service: Ctrl+Shift+Alt+S opens it, starter set = 40, confirm box, 40 made in about 10 s, 9 kept, Discard all; kept art appears in the kiosk frame, background and sticker lists; no key text anywhere in the data folder.
- **Unverified:** no real Gemini or OpenAI picture was made (no key here); how well the real models keep a perfectly flat green background, and the real cost per picture (estimates only), must be checked on the booth with a small batch first. Landscape OpenAI pictures (3:2) are stretched slightly to 4:3 for frames.

## Robot greeter on the start screen + robot buddy for solo photos (Dec 12, 2026)

Client request: put the robot face that reacts to people walking by (like shop staff) on the booth's start screen, and let it keep a solo customer company in the friendship photo (optional). The earlier robot was a separate PC program whose code is not in this repo, so this one is built new, inside the booth, fully offline. Both parts are OFF until the owner turns them on.

- **Start screen face** (`ui/kiosk.html`, `#robotPanel`): a vector robot head (white shell, dark face screen, glowing eyes, yellow antenna light, cheeks) beside the receipt card (stacked on a portrait screen). It floats, blinks (sometimes twice), looks around the shop when nobody is there, turns its eyes and head toward whoever the camera notices, makes happy eyes and types a line in a speech bubble when someone walks up (mouth moves while it "talks"), says bye when they leave, and dozes (closed eyes, "z z z", dim antenna) after 90 s with nobody. Tapping the face = Tap to start. Four colours: blue, teal, pink, gold. Small fixed note under it: "I only notice movement. Nothing is recorded."
- **Walk-up detection** (`app/robot.py`, `Watcher`): uses the same camera picture as the live view, shrunk to an 80 x 60 grey picture in RAM, blurred and brightness-levelled (auto exposure jumps do not count). A background model follows the empty scene; a change bigger than the sensitivity limit for two looks in a row = someone is there; gone after 3 s without it. Where the change is gives the gaze (mirrored, because the camera faces the customer); how much changed gives "near" (bigger eyes). Someone standing perfectly still for 20 s, or a box left in front, becomes background (no bye). The same person is not greeted again right after their turn (20 s quiet from the first look after the turn) or when they step back within 6 s. A person who stays gets a new line every 12 s, at most 3. Looks about 5 times a second, only while the start screen is showing with the robot on (or the owner's live preview is open). A black or missing camera picture is skipped, so the camera's own black-screen restart keeps working; the robot never opens a second camera.
- **Lines:** built-in Taglish greetings (16, plus 2 inviting solo customers when the buddy is on), bye lines, buddy countdown lines and buddy receipt items. Owner can replace the greetings and buddy lines (one per line, up to 40 lines, 2-90 letters each, no control characters; empty = built-in). Never the same line twice in a row.
- **Robot buddy:** the Solo screen gets a third button "Bring the robot buddy" (with a small robot picture). The live view then starts with the buddy standing at the side (one of three poses: wave, cheer, heart) as a sticker the customer can drag, pinch, turn or swipe away ("+ Robot buddy" brings it back). The buddy says a line in a bubble when the camera opens and one per countdown second. Works even when stickers are turned off. Only one buddy per photo, only for Solo in Friendship Receipt. The receipt gets a lead item such as "1x Robot buddy (libre)" (before any Smart roast lines; at most 3 lead items) and the "Featuring" line (if the owner turned sticker names on) says Robot buddy. A buddy swiped away = a plain solo photo and receipt.
- **Art:** `app/robot_art/buddy_{wave,cheer,heart}.png` (520 x 650, see-through, dark outlines so it survives thermal dots) made from one drawing by `tools/robot_art.py` (needs rsvg-convert, run only when the drawing changes; the SVGs are kept next to the PNGs). The kiosk face uses the same head drawing, so the buddy on the photo matches the robot the customer just met.
- **Admin > Camera > Robot greeter:** on/off for the start-screen face, on/off for the solo buddy, colour, sensitivity slider (1-100, default 50) with a live preview (camera picture with the counted movement in red, "Movement now" vs "Needed", someone there or not, the line the robot would say), greeting and buddy-line boxes, Save, Back to the built-in lines. Settings: `robot_idle`, `robot_buddy`, `robot_sensitivity`, `robot_theme`, `robot_lines`, `robot_buddy_lines`.
- **Hidden screen (Ctrl+Shift+Alt+S) > Robot face:** Preview the robot face (opens the start screen in preview mode: the robot follows the mouse and says the test hello; "Make it say hello", "Back to admin"), Relearn the empty scene now, Make the robot say hello.
- **Privacy:** nothing is saved, printed or sent; no face recognition. When the face is on, the privacy notice adds: "The robot on the start screen uses the camera only to notice movement in front of the booth. Nothing is recorded, saved or sent." `/api/kiosk/robot` returns only seen / where / mood / line, never a picture. The admin preview picture needs the PIN and is never stored.
- **Endpoints:** `GET /api/kiosk/robot`; `POST /api/kiosk/people` takes `buddy: true`; `GET /api/kiosk/sticker/r:<pose>.png` (only when the buddy is on); admin `robot/preview` (sensitivity), `robot/relearn`, `robot/test`.
- **Not built:** AI voice or AI chat. Scripted lines only; no sound.
- **Tests:** `app/test_robot.py` 26 (empty scene and webcam noise stay asleep, brightness jump ignored, walk-up greets once and looks the right way, mirrored gaze, up to 3 lines per visit, never the same line twice, bye then calm then doze, no second hello right after, no hello again after a turn, still person becomes background, sensitivity, test hello / relearn / red preview, line and settings checks, built-in lines fit, art is see-through, buddy off by default, solo photo with the buddy at the right place and the receipt item, buddy swiped away, buddy only for solo friendship, robot looks only when idle and on, black and broken camera skipped, privacy line, kiosk and admin endpoints incl. PIN required, the server's own robot thread greets, package includes the art).
- **Dummy-data runs (real booth server, WebKit browser, fake camera scenes):** empty shop -> a dark shape walks in on the camera's left -> robot looks to the customer's right, happy eyes, line typed -> shape moves -> eyes follow -> shape leaves -> bye; tap the face -> notice (with the robot line) -> Solo -> Bring the robot buddy -> live view with buddy + bubble -> countdown with buddy lines -> review photo with the buddy -> print -> simulated receipt shows the buddy in dots and "1x Beep-boop na kaibigan". Landscape 1280x720 and portrait 640x1060; pink colour; admin card live preview with the red movement area; hidden-screen buttons and preview mode.
- **Unverified on the real booth:** detection with the real webcam in the shop's light (people far away, the TV or a fan in view, evening light), the right sensitivity for the spot, how the buddy prints on the real thermal paper, CPU load of the 5 looks a second on the mini PC.

## Booth fixes after the first real try of the robot (Dec 12, 2026)

- Idle screen: when the robot greeter is on, only the robot shows, with a "Tap the screen to start" pill. The first tap anywhere on the idle screen brings the receipt card (and its choices) beside the robot; a tap on the card's button or on the robot then starts. The card hides again after 30 quiet seconds. In coin mode the card opens by itself once money is in (or a coin problem shows) and stays up while credit is waiting.
- Robot buddy countdown: the buddy says ONE random line when Snap is pressed and keeps it up for the whole countdown (it used to say a new line every second, so a 3-5 second countdown ran through the whole list). It never repeats the line it just said.
- Saved API keys (AI Photo Fun, Smart roast) no longer get lost when the booth folder is replaced. `app/keyvault.py` keeps a second copy of `aifun_key.json` / `vision_key.json` outside the booth folder (Windows `%LOCALAPPDATA%\RNF-keys`, elsewhere `~/.config/rnf-keys`, or `RNF_KEY_DIR`). If the data folder loses the key (new install, new edition folder, fresh clone, cleaned folder) it is put back on the next read. Remove key in Admin removes both copies. Only real runs (`kiosk.main`, `run_windows.main`) use the copy; tests and sims never write outside their data folder.
- Admin shows a green line under each API key box: "Key saved for ... (ends with ...abcd)". The box itself stays empty on purpose (the key is never sent back), which made a saved key look unsaved. Only the last 4 characters go to the browser.
- An OpenAI key (sk-...) saved while Google Gemini is picked, or a Gemini key (AIza...) under OpenAI, is refused with a plain message instead of being saved under the wrong service.
- Tests: app/test_keyvault.py (9). Browser sims: idle tap in landscape and portrait, countdown line count, key saved / key back after the key files were deleted.
- Not verified on the real booth: the Windows user folder location (only checked by code reading), and whether the lost key was caused by a new install folder or by the empty-looking key box. The admin login PIN still has to be typed again after the booth restarts; that is on purpose.

## Magazine covers made with the Art maker (Dec 12, 2026)

Client request: the 7 code-drawn magazine covers added earlier the same day looked homemade. They are removed completely (`app/magazine.py`, the name screen, the 4 display fonts, the `mag_*` settings and the 7 `mag_*` layouts). Old saved `mag_*` settings are dropped quietly when the booth starts. Covers now come from the AI, like the other art, so they look like real glossy magazines.

- **Art maker > Magazine covers tab** (`artmaker.py`, kind `cover`): 12 styles, each a made-up magazine with its own masthead and cover lines in quotes: Luxe Fashion (LUXE), Showbiz Star (SIKAT), Sports Champion (PANALO), Business Leader (ASENSO), Travel Escape (LAKBAY), Wedding Bride (FOREVER), Debut Glam (DALAGA), Kids Birthday Star (BIDA), Pop Music (HIMIG), Kilig Teen (KILIG), Christmas Issue (NOCHE, blue key), Gala Night (GALA). The owner can change the words in quotes (for example to the event name). Fixed words: portrait 3:4, masthead across the top, cover lines along the sides and bottom, small barcode, spell the words exactly and add no others, the middle (where the person stands) one flat key colour, no people, no real magazine names or brands, family-friendly. Starter set adds 6 covers (46 in all). Gemini asks for 3:4, OpenAI for 1024x1536.
- **Clean-up:** same green/blue cut as frames; saved as a 960 x 1280 PNG with a see-through middle. A cover whose middle is filled is refused ("the AI covered the middle of the cover"). Kept covers go to `data/covers/` (their own folder, max 40, ids `m:<name>`), never mixed with event frames.
- **"Magazine cover" layout** (`event.py`, id `magazine`): one portrait photo (3:4) over the whole paper width, the event name and date under it. It shows on the layout screen only while at least one cover is on (Admin > Booth type and event strips > Magazine covers: tick to show or hide, x to remove, or add your own portrait PNG). The layout thumbnail shows the first cover on a sample person. A random cover is used first; the customer sees it live over the camera while posing and can change it with the Cover button (live and on review) when there are 2 or more. Uses the same overlay code as event frames, so the review screen, thermal print, photo-printer colour copy and digital copy all show the cover.
- **Settings:** `event_cover_off` (cover names the owner switched off).
- **Tests:** `test_artmaker.py` (+3: cover ideas and prompt, test-service cover is a portrait overlay with a clear middle, a filled middle is refused, Keep goes to the cover folder), `test_event.py` (+2: the layout only shows with a cover, covers on / off, changing the cover, masthead on the photo, print; other layouts keep event frames), `test_kiosk.py` (+1: add / refuse / remove covers, layout thumbnail, cover picker, live overlay).
- **Dummy-data run** (real booth server, test service): no layout before covers -> 3 covers made and kept -> layout appears -> random cover live over the camera -> capture -> change cover on review -> print -> thermal strip and colour photo-printer copy with the cover.
- **Unverified:** no real Gemini or OpenAI cover was made here (no key). How well the real models spell the masthead and cover lines, keep the middle a flat key colour, and how premium the result looks must be checked on the booth with a small batch (2 or 3 covers) first. Discard any cover with a misspelled word. The kiosk and admin screens were checked by code and JS syntax only; no browser screenshots were possible here.

## QR Ph cashless payment (Dec 12, 2026)

- Client request: let customers pay by scanning a QR Ph code (GCash, Maya, bank apps) and have the booth notice the payment by itself.
- Flow: Tap to start -> if there is not enough credit, the new Pay screen shows the QR code with the amount, a countdown and Cancel -> the booth checks the payment every 3 seconds -> "Paid!" shows, then after 4 seconds (or on Continue) the turn starts as usual (privacy notice, people, Snap, print). Coins and QR work together: coins already in lower the QR amount, and coins dropped while the QR shows also count.
- Service: PayMongo QR Ph API (create payment intent with `qrph`, create the `qrph` payment method with an expiry, attach, show `next_action.code.image_url`, then read the intent until `succeeded`). The booth polls; no webhook, so no public web address is needed. Only the SECRET key (`sk_live_...` / `sk_test_...`) is stored; a public key (`pk_...`) is refused with a plain message.
- `app/qrpay.py`: key store (same masked "ends with ..." style and outside-the-folder backup copy as the other API keys), simulated service, PayMongo adapter, and a ledger (`data/qrpay_ledger.json`, git-ignored) that records every code before it is shown.
- No double credit: a code moves pending -> paid only once under a lock, and only then is the money added as booth credit. The amount and currency must match what was asked, otherwise it is marked "check" and nothing is credited.
- Late payment after Cancel or after the screen timed out: the code is still watched until 3 minutes after it expires; if paid, it becomes booth credit for the next tap. Booth restart: pending codes in the ledger are checked again. Internet down: the screen keeps waiting ("Checking the payment...") and keeps the code; a code that could not be checked for a long time is marked "check" with a note to look in the PayMongo dashboard.
- The booth lock is never held during a PayMongo call; codes are made in the request, checks run in a background thread.
- Admin > "Coin and QR": QR on/off, service (Test mode / PayMongo QR Ph), how long a code stays valid (1-15 min, default 3), secret key box with Save / Check the key (calls PayMongo with a made-up id, makes nothing, charges nothing) / Remove, recent QR payments, totals (live vs test), and the go-live steps. Turning QR on makes the booth a paid booth. Removing the key turns live QR off.
- Hidden screen (Ctrl+Shift+Alt+S) > "QR payment test": "Simulate: customer paid" marks the test code on the screen as paid. It refuses live codes.
- A broken coin slot no longer blocks a paid booth when QR is ready.
- Tests: `app/test_qrpay.py` (30): key checks, test mode full paid turn to print, Continue button, coins + QR, coins during QR, paid twice credited once, late payment after Cancel, expiry, walk-away keeps credit, QR off / free booth, enough credit, broken coin slot, restart; PayMongo against a local fake server (exact requests, centavos, Basic auth, paid detected once, wrong amount not credited, live code cannot be simulated, refused key, key never in error text, internet loss then restart credits, key check, long offline); kiosk and admin endpoints (full paid turn to print over HTTP, cancel, key saved masked / refused public key / key only in its own file / removed, key check).
- Not verified: no browser in this build workspace, so the Pay screen and the admin card were not screenshot-tested (JavaScript syntax checked only). Not tried with a real PayMongo account: a real scan with GCash/Maya, how fast PayMongo marks a QR Ph payment as succeeded, and the real error texts. PayMongo test keys cannot complete a QR Ph payment, so the first real check is one small live payment.

## Robot look option and the Smart roast 404 (Dec 12, 2026)

Client request: a second robot look with no head, only the face (like the shop PC robot), and why "Save and test with the sample picture" gave "service answered 404 (model or address not found)" with GPT (OpenAI).

**Robot look** (`robot_style`, Admin > Camera > Robot greeter > Robot look):
- **1. Robot head** (`head`, default): the round head with antenna, ears and visor, as before.
- **2. Face only** (`face`): every head part (class `hd` in the SVG) is hidden; the eyes, cheeks and mouth (`#rfFeat`) are drawn 1.75x bigger on a dark idle screen, glowing in the chosen colour. Gaze, blink, happy eyes, sleep, talking mouth and the speech bubble work the same. The page switches look within one poll after Save.
- The robot buddy in solo photos keeps its own sticker art (unchanged).

**Smart roast 404:**
- Cause: the model box was empty, so the booth used its default `gpt-5-mini`. OpenAI shut down `gpt-5` and `gpt-5-mini` on Dec 11, 2026 and now answers 404 `model_not_found` for them. OpenAI's deprecations page names `gpt-6.1-terra` as the replacement (its model page: text and image input, Chat Completions supported, USD 1.00 in / 5.00 out per 1M tokens).
- New default: `gpt-6.1-terra`. Shut-down OpenAI chat names (`OPENAI_SHUT_DOWN`, including dated snapshots) typed in the model box are never sent; the default is used instead.
- When OpenAI answers 404 for a model, the booth asks `GET /v1/models` (free, sends no picture). If the default is open to the key it tries once with the default and notes it under Last problem ("model X was not found, so gpt-6.1-terra answered instead"); otherwise the error names up to six chat models the key can use.
- **Check which models my key can use (free)** button in the Smart roast card (OpenAI only, `/api/admin/vision/models`): lists the chat models of the saved key; tapping one puts it in the model box.
- The meter's saved OpenAI price follows the new default only when it still equals the old starting price 0.25/2.00; an owner-edited price is kept.
- Not checked on a real OpenAI account: whether a given key's project allows `gpt-6.1-terra`, and how long it takes to answer with its default reasoning (the wait setting still caps it).

Tests: `app/test_vision_models.py` (fake OpenAI server: model list, 404 fallback, names the usable models, meter price move, admin endpoint) and `app/test_robot_style.py`. Browser simulation: face look in landscape and portrait (blue and teal), open card, switch back to head; admin Smart roast test and model check with a fake OpenAI.

