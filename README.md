# Nelko P21 label printer — Mac-specific notes

> [!NOTE]
> **This is a fork with additions.** It adds **macOS support** (Bluetooth Classic
> and LE) and a **firmware update check** to the upstream project, plus a
> **browser-based version** described below. The macOS and firmware additions are
> grouped under [Fork additions](#fork-additions).<br>
> For the protocol documentation see **[Merlin Schumacher's repo](https://github.com/merlinschumacher/nelko-p21-print)**.<br>
> 
> [**Spickzettel** – von macOS auf dem Nelko P21 drucken](HOWTO_deu.md)<br>
> [**Cheat sheet** – printing with a Nelko P21 from macOS](HOWTO_eng.md)
> 
> Parts of this fork were written with **DeepSeek** as an AI coding assistant — see the
> [AI disclaimer](#disclaimer-regarding-ai-assistance).

## Print labels from your web browser

No additional software is needed.

- Visit **[nelko-p21.pages.dev](https://nelko-p21.pages.dev/)** with a Chromium-based browser like Chrome, Edge, Opera, etc.
- Connect the printer via Bluetooth.
- Drag & drop an image (PNG, JPEG, WebP, GIF, BMP, AVIF) or use the text editor for short notes.

<details>
<summary><strong>Sample screenshots</strong></summary>

![Online version: connect printer and status](web-version/p21-01.png)

![Online version: text editor](web-version/p21-02.png)

![Online version: print and log](web-version/p21-03.png)

</details>

## Print labels with Python

The Nelko P21 is a small Bluetooth thermal label printer. The [upstream repository](https://github.com/merlinschumacher/nelko-p21-print) documents its communication protocol so you can print and query it without the official app, describes the hardware inside it, and ships a Python script (`p21_print.py`) plus a Wireshark capture (`nelko_bt_capture.pcapng`) of a real session — a connection and a print of the default template on a 14 × 40 mm label.

The **Nelko P22 uses the same command protocol and data formats** — it is the same printer firmware family and differs only in label geometry and version numbering, so everything below applies to it too.

### Script usage

Pair the printer and open an RFCOMM connection (see the upstream [Bluetooth Classic notes](https://github.com/merlinschumacher/nelko-p21-print#bluetooth-classic-spp--rfcomm)), create a virtualenv, install `requirements.txt` with `pip`, and run `p21_print.py` — it prints a help screen on start. On macOS there is no RFCOMM node — see [Fork additions](#fork-additions) for the two transports available there.
Common uses:

```bash
$ python3 p21_print.py --status                 # loaded roll: type, size, colour, paper code
$ python3 p21_print.py --config                 # DPI, versions, timer, beep
$ python3 p21_print.py --battery                # charge level
$ python3 p21_print.py --image label.png        # print an image on the loaded label
```

### Fork additions

This fork lives at
[einstweilen/nelko-p21-print](https://github.com/einstweilen/nelko-p21-print).
Everything in this section is added by the fork and is not part of the upstream
project. The upstream protocol documentation is linked at the top of this README.

| Addition | Use |
|---|---|
| macOS Bluetooth Classic transport (IOBluetooth, RFCOMM channel 1) | `--classic [NAME]`, or no transport flag on macOS |
| macOS Bluetooth LE transport (bleak, GATT `ff02`) | `--ble [NAME]` |
| Firmware update check against Nelko's update server | `--check-firmware`, `--model NAME` |
| Prints one info label after a print job when an update exists | `--image … --check-firmware` |
| Offline test suite (19 tests, no printer needed) | `.venv/bin/python -m unittest discover -s tests -t . -v` |

#### Firmware updates

Firmware can only be installed through the official Nelko app (Settings →
Firmware Update), which uses JieLi's OTA channel. The script can at least tell
you when a newer version exists — the result goes to stdout, so it also works
from a wrapper or a cron job:

```bash
$ python3 p21_print.py --check-firmware
Firmware check: P21 hardware 0.2.2, firmware 4.2.14
Firmware is up to date.
```

It sends the versions read by `CONFIG?` to
`http://app.nelko.net/api/firmware/verify`, the same plain-HTTP endpoint the
app uses. Pass `--model P22` when checking a P22.

![Example firmware update info label, 96 × 320 dots](preview/firmware-label-96x320.png)

Combined with a print job, the check runs after the job and — only when an
update exists — prints one extra label with the new version, so you cannot miss
it. Nothing is printed when the printer is already up to date, and the info
label is always a single copy regardless of `--copies`:

```bash
$ python3 p21_print.py --image label.png --check-firmware
```

#### macOS

macOS has no `/dev/rfcomm0` (that is a Linux/BlueZ device), so the serial
transport cannot be used there. With no transport flag the script uses Bluetooth
Classic when the printer is paired and falls back to BLE; `--classic` and `--ble` force one of the two.

**Bluetooth LE** — install `bleak` and pass `--ble` (optionally with the
printer's name, default `P21`):

```bash
$ pip install bleak
$ python3 p21_print.py --ble --status
$ python3 p21_print.py --ble --image label.png
```

The script writes in `min(MTU-3, 200)`-byte chunks paced at 15 ms. On macOS,
many small 20-byte writes are silently dropped by CoreBluetooth and print jobs
never arrive — the larger chunks are what make printing work over BLE.

**Bluetooth Classic via IOBluetooth** — install the PyObjC framework and pass
`--classic`:

```bash
$ pip install pyobjc-framework-IOBluetooth
$ python3 p21_print.py --classic --status
$ python3 p21_print.py --classic --image label.png
```

This opens RFCOMM channel 1 directly and hands a whole ~3.9 KB print job to the
stack in one write, so it is faster than BLE (no scan, no ATT chunking). Both
transports send exactly the same command bytes and produce identical output.

macOS does create serial nodes for the paired printer (`/dev/tty.P21` and
`/dev/cu.P21`), but they are not usable: opening them succeeds while no RFCOMM
session is established, so commands get no answer (verified on `tty` and `cu`).
CoreBluetooth also identifies devices by a per-host UUID rather than the
Bluetooth address, which is why `--ble` scans for the name `P21`.

## DISCLAIMER regarding AI assistance

Parts of this fork were written with **DeepSeek** as an AI coding assistant:
the `deepseek-flash` model, used through the DeepSeek Harness coding agent.
This covers:

- the macOS transports in `p21_print.py` (`BlePort`, `IoBluetoothPort` and the
  automatic Classic/BLE fallback),
- the firmware update check (`--check-firmware`, `--model`) and the info label
  printed after a print job,
- the offline tests in `tests/`, the German `HOWTO_deu.md`, the English
  `HOWTO_eng.md` and the fork-specific parts of this README.

The changes were tested on a real Nelko P21 (hardware 0.2.2, firmware 4.2.14):
`--status`, `--config`, `--battery`, and print jobs over both Classic and BLE.
The firmware info label has so far only been validated offline, because no
firmware update was available to trigger it. The upstream protocol
documentation and the upstream parts of the script were not AI-generated;
decisions and responsibility for this fork remain with its maintainer.

## Do You Want To Know More?

Visit [Merlin Schumacher's repo](https://github.com/merlinschumacher/nelko-p21-print) to learn more about the printer's Bluetooth transports, the full command set and data formats, the NFC label rolls (including the app-side DRM), and the chips inside the printer.
