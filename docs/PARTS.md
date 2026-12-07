# Parts list

Prices are not filled in until checked on Shopee (then Lazada).

| Part | Spec | Price | Link | Status |
|---|---|---|---|---|
| Touch screen | APILL 7" capacitive HDMI, 1024x600 | PHP 1,859 (seen) | | picked |
| Mini PC | x86, 4-8 GB RAM, 128 GB SSD, 3+ USB | ? | | to buy |
| Thermal printer | owner's used Xprinter / Star (ESC/POS) | 0 (owned) | | measure |
| Webcam | USB (UVC), good low-light | ? | | to buy |
| Light ring | USB or 5 V | ? | | to buy |
| Power supply | for mini PC, screen, printer | ? | | to buy |
| Thermal paper | width matches the printer | ? | | to buy |
| USB hub, cables | | ? | | to buy |
| Box | about 38 x 25 x 25 cm | ? | | to build |
| USB Wi-Fi adapter | ONLY for the colored copy. Must support AP (access point) mode on Linux. Check the chipset and `iw list` before buying many. | ? | | to buy and test |
| Coin acceptor + ESP32 | coin version only; ESP32 sends `COIN <pesos>` lines over USB serial | ? | | later |

Notes:
- No part above has been tested together yet. The Wi-Fi adapter is the riskiest: many cheap USB adapters cannot act as an access point on Linux.
- The ESP32 coin firmware is not written yet. The booth only expects one text line per coin (`COIN 1`, `COIN 5`, `COIN 10` or `COIN 20`).
