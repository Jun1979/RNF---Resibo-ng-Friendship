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
15b. Video Guestbook (UNVERIFIED on the real booth): Admin > Business > Video Guestbook, turn it on, Save. The start screen gets a "Video Guestbook" tile. Tap it, agree, and check: the live picture shows on the record screen (the photo camera hands the webcam over), the Mic bar moves when you talk, Start recording counts down, REC and the seconds left show, Done works after 1 second, it stops by itself at the time limit. After "Saving your video..." the QR screen shows. With an iPhone and an Android phone: join the booth Wi-Fi, scan, watch the video on the page, tap Save video, and check that the saved video plays with sound in Photos / Gallery. Check that a photo turn right after still shows the camera. If the record screen says the camera is not allowed, Chromium was started without `--use-fake-ui-for-media-stream`. If there is no sound, check `arecord -l` and that the `rnf` user is in the `audio` group. Admin > Business > Video Guestbook shows whether ffmpeg is there.

## E. Before a demo at Infinity PC

16. Run 50 receipts with real people (with their OK), note which humor lines flop, and switch them off in Admin > Humor.
17. Change the default look (business name, logo) to the demo shop's.

## F. Watchdog (all UNVERIFIED on the real mini PC; written and simulated on a Linux test machine only)

18. `systemctl show rnf-kiosk -p Type -p WatchdogUSec` must say `Type=notify` and 30 s. After boot the service is `active (running)`.
19. Freeze test: `sudo kill -STOP $(systemctl show -p MainPID --value rnf-kiosk)`. Within about 35 seconds systemd must restart the booth (`journalctl -u rnf-kiosk` shows "Watchdog timeout" and a new start). The touch screen should show the first screen again by itself.
20. Screen helper: `sudo -u rnf sudo -n /usr/local/sbin/rnf-display-restart` must restart the browser without asking for a password. Then freeze the browser (`sudo pkill -STOP chromium`) and wait about 2 minutes: the screen must come back by itself and `/var/lib/rnf/watchdog.log` gets a `screen_restart` line. If it says `screen_restart_failed`, the sudoers file or helper is not installed.
21. Admin > Security > Watchdog shows the starts and problems. Press "Restart the booth software" while the screen is on the first screen: the booth comes back in a few seconds and you log in to Admin again.
22. Pull the USB cable of the webcam while the preview is open, plug it back: the picture must come back without restarting the booth (the 6 second frozen-picture check reopens it).
23. Not covered: a frozen PC or kernel hang. That needs a hardware or BIOS watchdog, which depends on the mini PC model (not checked).
