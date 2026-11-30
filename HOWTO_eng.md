# Cheat sheet – printing with a Nelko P21 from macOS

*German version: [HOWTO_deu.md](HOWTO_deu.md)*

## One-time setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Turn the printer on and pair it with `P21` in **System Settings → Bluetooth**.
After that, run all commands from the repo folder with `.venv/bin/python`.

## Connection

| Call | Transport |
|---|---|
| no flag | macOS: **Classic** (IOBluetooth), otherwise BLE automatically |
| `--classic [NAME]` | Bluetooth Classic, RFCOMM channel 1 (fast, ~2 s/job) |
| `--ble [NAME]` | Bluetooth LE, GATT `ff02` (slower, ~6 s/job) |
| `--device /dev/rfcomm0` | Linux/BlueZ |

`NAME` is optional and defaults to `P21`.

## Options

| Option | Meaning |
|---|---|
| `--status` | loaded roll: type, size, colour, paper code |
| `--config` | DPI, hardware/firmware versions, auto-off, beep |
| `--battery` | charge level (always 99 % while charging) |
| `--check-firmware` | asks Nelko whether newer firmware is available (needs internet); with `--image`/`--test-pattern`, an update prints **one** info label |
| `--model NAME` | model name for the firmware check (default `P21`) |
| `--image FILE` | print an image |
| `--test-pattern` | density test pattern (8 bands) |
| `--density N` | print darkness 1–15 (default 15) |
| `--copies N` | number of copies (default 1) |
| `--label-size WxL` | force the label size in mm, e.g. `14x40` |
| `--timeout 0\|15\|30\|60` | auto power-off in minutes |
| `--beep on\|off` | beep on/off |
| `--selftest` | print the self-test page |
| `--debug` | show sent/received bytes and the transport |

## Examples

```bash
.venv/bin/python p21_print.py --status
.venv/bin/python p21_print.py --check-firmware
.venv/bin/python p21_print.py --image test-template.png --check-firmware
.venv/bin/python p21_print.py --image test-template.png
.venv/bin/python p21_print.py --image logo.png --density 12 --copies 2
.venv/bin/python p21_print.py --test-pattern
.venv/bin/python p21_print.py --label-size 14x40 --image no-tag.png
.venv/bin/python p21_print.py --beep off
```

## Image resolution

- **Native: 96 × 320 px** for 14 × 40 mm (203 DPI ≈ 8 dots/mm), aspect ratio **3 : 10**.
  - **x max. 96** – the print head is only 12 mm wide, even on 14 mm rolls.
  - **y = length in mm × 203 / 25.4** (40 mm → 320, 30 mm → 240).
- Larger files are downscaled (no gain in detail); smaller ones are **not** upscaled.
- Landscape images are rotated by 90° automatically; the remaining area is filled white.
- PNG recommended; colour is converted to grayscale + 1 bit (Floyd–Steinberg).

## Labels

- `--status` shows the paper code, size, type (gapped/continuous) and colour.
- Without a readable NFC tag: give the size with `--label-size 14x40`.
- The original 14 × 40 mm roll: code `011203000301121215280F0E`, gapped, white.

## Common pitfalls

- **`/dev/rfcomm0` is missing** → macOS; just run without a flag (Classic/BLE automatic) or use `--classic` / `--ble`.
- **Beep on every call** → normal: the printer beeps when the connection is opened and closed.
- **Only one connection** → disconnect the app/other device; the LE side only advertises while no Classic link is up.
- **"Print job sent" but nothing prints** → check `--status` (paper, lid), look at the label; retry with `--classic` if using BLE.
- **Auto-off** only knows `0/15/30/60` minutes. 5 minutes is not provided by the firmware; undocumented values can make the printer shut down or crash.
- **USB-C** is charging + `ERROR0` only, not a print channel.

## Offline tests

```bash
.venv/bin/python -m unittest discover -s tests -t . -v
```
