# Bench test steps

Nothing below has been run on real hardware yet. Do these in order on the mini PC. Stop and note the result at each step in `docs/BENCH_RESULTS.md` (create it). Anything that fails goes into PROJECT.md "Not yet verified" until fixed.

## A. Before installing

1. Printer: measure the paper width (58 or 80 mm). Write the model number of each printer (Xprinter, Star). The app prints 384 dots (58 mm) or 576 dots (80 mm); set it in Admin > Printer.
2. Star printer: it must be in ESC/POS emulation mode. Native Star protocols are NOT supported by this app.
3. Wi-Fi adapter (only for the colored copy): plug it in and run `iw list`. Under "Supported interface modes" there must be a line `* AP`. If not, the hotspot cannot work with that adapter; try another model (chipset matters more than brand; not checked).

## B. Install

4. `sudo bash deploy/install.sh`, then `sudo reboot`. The booth should come up on the screen by itself.
5. If the screen is sideways or upside down, tap Admin, PIN, Business, Screen rotation, pick the angle and Save (no reboot). The layout switches between wide and tall by itself. Check that taps land where you touch on the real panel. (`CAGE_ARGS` in `/etc/rnf/display.env` is the OS-level alternative, unverified.)
6. Tap the small Admin button on the idle screen, create the admin PIN with the on-screen pad.

## C. Hardware checks (Admin screen)

7. Printer: Admin > Printer, pick the USB printer, Save, "Print test page". Check: no clipped edges, black bar is solid, the grey ramp shows 6 or more steps. If the printer does not appear, run `ls /dev/usb/lp*` and `groups rnf` (needs `lp`).
8. Printer: "Print sample receipt". Check the photo (dither quality on paper), the logo, the promo QR (scan it with a phone), and the length on the roll. The earlier long sample was about 1,470 px tall; the short layout is about 105-130 mm.
9. Webcam: Admin > Camera, pick it, "Save and test". Check the picture, the lighting in the final box position and the live preview speed. A 1280x720 request is made; the real size depends on the camera.
10. Full customer run on the touch screen: start, How many of you, countdown, photo, print. Repeat 20 times; check that humor lines vary and fit the paper.
11. Retake and idle: press Retake, then leave the booth alone; it must reset after the idle time and nothing of the photo may remain (check `/var/lib/rnf` contains only json files and `logo.png`).
12. Power cut: pull the cord during idle and during printing, boot again. The booth must come back by itself. (Read-only or overlay root is NOT set up yet.)

## D. Optional features

13. Coin: the module must send one line per coin, `COIN 1|5|10|20`. Check with `stty -F /dev/ttyUSB0 9600 raw; cat /dev/ttyUSB0` while inserting coins. Then Admin > Coin: enable, pick the port, turn on "must pay", test. Not tested with real hardware.
14. Digital copy: Admin > Digital copy, enable, set Wi-Fi name and password, Save, "Apply Wi-Fi settings now". With a phone: join the booth Wi-Fi, open the photo link. Check: Android may say "no internet, stay connected?" (answer yes); iPhone may open a small captive window that cannot save images, then open the link in Safari. Check that the link stops working after the expiry time and after "Done".
15. Check the booth does NOT broadcast Wi-Fi when the digital copy is disabled (`iw dev` shows no AP).

## E. Before a demo at Infinity PC

16. Run 50 receipts with real people (with their OK), note which humor lines flop, and switch them off in Admin > Humor.
17. Change the default look (business name, logo) to the demo shop's.
