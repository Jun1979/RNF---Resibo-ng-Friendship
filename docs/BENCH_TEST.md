# Bench test steps

Do these in order on the mini PC. Stop and note the result at each step.

1. Printer: measure paper width (58 or 80 mm). Write the model number of each printer (Xprinter, Star).
2. Printer on Linux: print a plain text test, then an image 576 px wide. Note whether the Star needs ESC/POS emulation.
3. Webcam: capture a frame with OpenCV at 640x480 and at the highest supported size. Check lighting in the final box position.
4. Dither: print one photo with the Atkinson dither. Judge the face quality on the paper.
5. Receipt: print the short and the long layout. Check the length on the roll (the long sample was about 1,470 px tall).
6. Touch screen: set display and touch rotation. Check that taps land in the right place.
7. Kiosk: boot straight into the app with no desktop. Pull the power cord and boot again. The system must recover.
8. Humor: print 20 receipts and check that lines vary and fit the paper.
9. Coin (only for the coin version): count pulses from the acceptor through the ESP32 over USB serial.

Record all results in `docs/BENCH_RESULTS.md`.
