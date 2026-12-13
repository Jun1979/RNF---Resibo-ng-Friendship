# Windows test copy

Para ma-test mo ang **totoong app** (hindi lang ang HTML demo) sa Windows PC bago ang Linux booth build.
Walang terminal commands: i-pull lang ang repo, tapos double-click.

> **Unverified:** wala akong Windows machine dito. Na-test ko ang lahat ng pwedeng i-test sa Linux (302 tests,
> screenshots ng Windows-mode admin at sample receipt). Ang mga ito ay HINDI pa napatunayan sa totoong Windows:
> Python 3.14 wheels (numpy / opencv), ang webcam (DirectShow), ang Windows printing (RAW sa spooler), ang automatic Windows Firewall rule.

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
| Printer | **Simulator (default):** may button na "SIMULATED PRINTER: TAP TO SEE THE RECEIPT" sa done screen. **Windows thermal printer:** Admin > Printer > "Windows thermal receipt printer (ESC/POS)". **Inkjet/laser (halimbawa Canon):** "Normal printer", ipi-print ang receipt bilang larawan sa gitna ng papel, para makita ang itsura |
| Colored copy | Oo, sa parehong Wi-Fi/LAN ng PC. Admin > Digital copy: piliin ang address ng PC; ilagay sa "Booth Wi-Fi name/password" ang totoong Wi-Fi mo para mag-join ang phone sa unang QR. Pag-start ng booth, kusa nitong ina-allow ang share port sa Windows Firewall (isang Windows "Yes/No" prompt lang, press **Yes**) |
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

## Soft colored copy (QR)
1. Admin > Digital copy: i-check ang "Offer a soft colored copy", piliin ang address ng PC (halimbawa 192.168.x.x), ilagay ang Wi-Fi name/password ng router mo, Save.
2. Sa booth: pagkatapos ng print, tap "WANT A SOFT COLORED COPY? SCAN THIS".
3. QR 1: sumali ang phone sa Wi-Fi (kung nasa Wi-Fi na, laktawan). QR 2: bubukas ang link ng photo. Dapat parehong network ang phone at PC.
4. Windows Firewall: sa install at sa unang start, magtatanong ang Windows "Do you want to allow this app to make changes to your device?". Press **Yes**, para ma-open ang share port sa lahat ng network (bahay, shop, public). Photo ay nasa memory lang at nabubura ang link pagkalipas ng ilang minuto o pag-DONE.
5. Kung blank page pa rin sa phone: pindutin ang **Ctrl+Shift+Alt+S** sa Admin, tapos sa card na "Windows Firewall" pindutin ang **Allow phones through Windows Firewall** (o **Check again** para makita ang status). Kung "Phones can reach the share port" na pero blank pa rin, baka ang router ang humaharang (guest Wi-Fi o "AP isolation") o may ibang antivirus firewall.

## Receipt look (Admin > Business > Receipt look)
Layout (Short / Full), Photo size, Side margin, Text size, at "Each item on one line with its price". Save, tapos Printer tab > Print sample receipt. Ang **Full** layout ang pinaka-resibo ang itsura (subtotal, barcode).

## Test ng QR
- **Colored copy:** tingnan ang "Soft colored copy (QR)" sa taas. Sa 1st QR, "WIFI:..." ang laman; sa 2nd QR, ang link na `http://<IP ng PC>:<port>/c/...`.
- **Promo QR sa receipt:** Admin > Business > "Promo link", ilagay ang https:// link, at lalabas ang QR sa baba ng receipt.

## On-screen keyboard
Lalabas sa ilalim ng admin screen kapag tinap ang kahit anong text field (ABC, 123/simbolo, ₱, ñ). Numeric pad sa mga number field. Hindi ito lumalabas sa PIN screen (may sariling number pad). `OK` = tapos, `▼` = itago.

## Full screen at auto-start (Windows)
Admin > Business > **Windows kiosk**:
- *Open the booth full screen*: sa susunod na start, full screen na (labas gamit ang Alt+F4).
- *Start the booth automatically when Windows starts*: gumagawa ng `RNF Booth.vbs` sa Startup folder ng Windows. Patayin ang check para tanggalin.
Unverified sa totoong Windows. Gawin lang pagkatapos ng test, kapag dedicated na ang PC.

## Stickers (para sa lahat ng bilang ng tao)
Sa live camera, may lumulutang na stickers (hanggang 3 sa umpisa, nababago sa admin). Ang customer ay: **hihila** para ilipat, **dalawang daliri** para lakihan o paliitin, **mag-swipe palayo** para tanggalin, **+ STICKER** para magdagdag. Tapos **SNAP!** (may countdown pagkatapos mag-SNAP, 0 = agad). Dumidikit ang natira sa photo, receipt at colored copy, at may linyang "With you: ..." sa receipt.
Admin > Business: *How the photo is taken* (Customer taps SNAP / Countdown starts by itself), *Countdown seconds after SNAP*, at ang card na **Stickers**: on/off, bilang sa umpisa, check/uncheck bawat sticker, at **Browse for picture…** para sa sarili mong sticker (inaalis na ang baked-in na checkerboard). Original drawings ang built-in; walang artista o kilalang cartoon character.
Hindi pa verified: ang pinch sa totoong touch screen (nasubukan ko lang ang drag at swipe sa browser).
