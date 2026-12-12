# Third-party code

## murphynd/Receipt-Photobooth (concept only, no code copied)

- Source: https://github.com/murphynd/Receipt-Photobooth
- License: MIT. Copyright (c) 2026 Natalie Murphy.
- Status: no code from it is in this repo. The booth software was written fresh (the upstream was only the starting concept: a Raspberry Pi receipt photobooth). If any of its code is ever copied or adapted, keep this notice and include the full license text below with it.

```
MIT License

Copyright (c) 2026 Natalie Murphy

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

Its art-specific assets (fortune text, mascot, voice clips, artist QR) must not be shipped in a product.

## haliknihudas666/open-piso-wifi (possible reference for the coin module)

- Source: https://github.com/haliknihudas666/open-piso-wifi
- License: MIT. Not copied. Check its LICENSE file for the copyright line before reusing anything.

## DejaVu Sans Mono (bundled font)

- Files: `app/fonts/DejaVuSansMono*.ttf`, license text in `app/fonts/LICENSE.txt`.
- Source: https://dejavu-fonts.github.io/ . Bitstream Vera / DejaVu license (free to use and redistribute, may be sold as part of a larger package; the fonts must keep their names if unmodified).
- Why: the receipt is drawn with this font. Windows does not ship it, so it is bundled; the booth looks the same on Windows and Linux.

## DM Sans (bundled font, screens)
- Files: `ui/fonts/DMSans-var.woff2` (Latin subset of the variable font), license text in `ui/fonts/OFL-DMSans.txt`.
- Source: https://fonts.google.com/specimen/DM+Sans . SIL Open Font License 1.1: free to use, embed and redistribute inside a product that is sold; the font itself may not be sold on its own.

## Liberation Mono (bundled font, optional receipt font)

- Files: `app/fonts/LiberationMono-*.ttf`, license text in `app/fonts/LICENSE-LiberationMono.txt`.
- Source: https://github.com/liberationfonts . SIL Open Font License 1.1 (free to use, embed and redistribute with the product, even when sold; the fonts may not be sold on their own).

## MediaPipe selfie segmentation model (Google, Apache-2.0)

- Source: https://github.com/google-ai-edge/mediapipe (model `selfie_segmentation.tflite`, taken from the `mediapipe` 0.10.18 Python wheel).
- License: Apache License 2.0. The full text is in `app/models/LICENSE-mediapipe-Apache-2.0.txt`.
- Modification: the model was converted from TFLite to ONNX (same weights, float16 stored as float32) with `tools/convert_selfie_seg.py`, so it runs with OpenCV `cv2.dnn`. The result is `app/models/selfie_seg.onnx`, used by the Event background changer. Checked against the original: largest output difference 0.00005.
- Keep this notice and the license file when the model is shipped.

## Handwriting and script fonts (bundled, optional title fonts)

- Files: `app/fonts/Pacifico-Regular.ttf`, `GreatVibes-Regular.ttf`, `Cookie-Regular.ttf`, `Courgette-Regular.ttf`, `Kalam-Regular.ttf`, `Handlee-Regular.ttf`, `PatrickHand-Regular.ttf`. License texts in `app/fonts/licenses/OFL-*.txt`.
- Source: Google Fonts (https://fonts.google.com). All are SIL Open Font License 1.1: free to use, embed and redistribute inside a product that is sold; the fonts may not be sold on their own. Keep the license files with the fonts.
- Used for the receipt title / business name and the event template titles (chosen in the hidden admin screen).

## Magazine cover display fonts (bundled)
- Files: `app/fonts/Anton-Regular.ttf`, `AbrilFatface-Regular.ttf`, `ArchivoBlack-Regular.ttf`, `BebasNeue-Regular.ttf`. License texts in `app/fonts/licenses/OFL-anton.txt`, `OFL-abrilfatface.txt`, `OFL-archivoblack.txt`, `OFL-bebasneue.txt`.
- Source: the Google Fonts repository (github.com/google/fonts). All are SIL Open Font License 1.1: free to use, embed and redistribute inside a product that is sold; the fonts may not be sold on their own. Keep the license files with the fonts.
- Used only for the magazine cover layouts (masthead, cover lines, price). Static font files (not variable fonts) so they draw the same on every Pillow build. Only Anton has the peso sign; the code swaps it for "P" in the others.
- The magazine names on the covers (GANDA, SIKAT, PANALO, ASENSO, LAKBAY, CHIKA, Kilig) are plain Tagalog words picked for this booth. They are not copies of any real magazine's name, logo or look.
