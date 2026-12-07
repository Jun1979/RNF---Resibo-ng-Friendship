# Windows test copy

Para ma-test mo ang **totoong app** (hindi lang ang HTML demo) sa Windows PC bago ang Linux booth build.
Walang terminal commands: i-pull lang ang repo, tapos double-click.

> **Unverified:** wala akong Windows machine dito. Na-test ko ang lahat ng pwedeng i-test sa Linux (302 tests,
> screenshots ng Windows-mode admin at sample receipt). Ang mga ito ay HINDI pa napatunayan sa totoong Windows:
> Python 3.14 wheels (numpy / opencv), ang webcam (DirectShow), ang Windows printing (RAW sa spooler), firewall prompt.

## Paano
1. Pull ang repo gamit ang Git Pull Manager mo (folder: `I:\projects\...`).
2. Double-click **`run_windows.bat`**.
3. First run lang: nagse-setup (kailangan ng internet, ilang minuto). Gumagawa ito ng `.venv-win` sa loob ng folder.
4. Magbubukas ang booth sa isang 1024x600 na window (Chrome o Edge kung meron; kung wala, default browser).
5. I-close ang black console window para i-stop.

## Ano ang gumagana
| Feature | Sa Windows |
|---|---|
| Buong flow (idle, bilang ng tao, countdown, retake, print, done) | Oo |
| Humor engine, receipt, admin, rotate | Oo |
| Camera | Test pattern lagi. Kung na-install ang `opencv-python-headless`, lalabas ang webcam sa Admin > Camera |
| Printer | **Simulator (default):** may button na "SIMULATED PRINTER: TAP TO SEE THE RECEIPT" sa done screen. **Windows printer:** Admin > Printer > "Windows printer" |
| Colored copy | Oo, sa parehong Wi-Fi/LAN ng PC. Admin > Digital copy: piliin ang address ng PC; ilagay sa "Booth Wi-Fi name/password" ang totoong Wi-Fi mo para mag-join ang phone sa unang QR. May firewall prompt ang Windows: Allow (Private network) |
| Coin module | Wala (Linux booth lang) |
| Wi-Fi hotspot helper | Wala (Linux booth lang) |

## Windows printer tips
- I-install muna ang printer sa Windows. Pinakaligtas ang driver na **"Generic / Text Only"** kasi hindi ginagalaw ang bytes.
- Ang receipt ay larawan na ipinapadala bilang ESC/POS RAW. Kung may lumabas na kakaibang characters, hindi RAW-friendly ang driver.
- Una, subukan ang **Print test page** sa Admin > Printer.

## Admin
Tap ang maliit na **Admin** button sa unang screen. Unang beses: gagawa ka ng PIN (hindi ito nase-save sa repo).

## Kung may problema
- "Port 8765 is busy": may bukas nang booth. I-close ito.
- Walang webcam sa listahan: isara ang ibang app na gumagamit ng camera; Windows Settings > Privacy > Camera: allow desktop apps.
- Hindi ma-install ang opencv: tuloy pa rin ang booth gamit ang test pattern.
