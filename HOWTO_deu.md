# Spickzettel – Nelko P21 von macOS drucken

*English version: [HOWTO_eng.md](HOWTO_eng.md)*

## Einmal einrichten

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Drucker einschalten und in **Systemeinstellungen → Bluetooth** mit `P21` koppeln.
Danach alle Befehle aus dem Repo-Ordner mit `.venv/bin/python` aufrufen.

## Verbindung

| Aufruf | Transport |
|---|---|
| ohne Flag | macOS: **Classic** (IOBluetooth), sonst automatisch BLE |
| `--classic [NAME]` | Bluetooth Classic, RFCOMM Kanal 1 (schnell, ~2 s/Job) |
| `--ble [NAME]` | Bluetooth LE, GATT `ff02` (langsamer, ~6 s/Job) |
| `--device /dev/rfcomm0` | Linux/BlueZ |

`NAME` ist optional und standardmäßig `P21`.

## Optionen

| Option | Bedeutung |
|---|---|
| `--status` | geladene Rolle: Typ, Größe, Farbe, Paper-Code |
| `--config` | DPI, Hard-/Firmware, Auto-Off, Beep |
| `--battery` | Akkustand (beim Laden immer 99 %) |
| `--check-firmware` | prüft bei Nelko, ob eine neue Firmware verfügbar ist (Internet nötig); mit `--image`/`--test-pattern` wird bei einem Update **ein** Info-Etikett gedruckt |
| `--model NAME` | Modellname für die Firmware-Prüfung (Standard `P21`) |
| `--image DATEI` | Bild drucken |
| `--test-pattern` | Dichtetestmuster (8 Bänder) |
| `--density N` | Druckintensität 1–15 (Standard 15) |
| `--copies N` | Anzahl Kopien (Standard 1) |
| `--label-size WxL` | Etikettengröße in mm erzwingen, z. B. `14x40` |
| `--timeout 0\|15\|30\|60` | Auto-Abschaltung in Minuten |
| `--beep on\|off` | Piepen ein/aus |
| `--selftest` | Selbsttestseite drucken |
| `--debug` | gesendete/empfangene Bytes und Transport anzeigen |

## Beispiele

```bash
.venv/bin/python p21_print.py --status
.venv/bin/python p21_print.py --check-firmware
.venv/bin/python p21_print.py --image test-template.png --check-firmware
.venv/bin/python p21_print.py --image test-template.png
.venv/bin/python p21_print.py --image logo.png --density 12 --copies 2
.venv/bin/python p21_print.py --test-pattern
.venv/bin/python p21_print.py --label-size 14x40 --image ohne-tag.png
.venv/bin/python p21_print.py --beep off
```

## Auflösung der Grafikdatei

- **Nativ: 96 × 320 px** für 14 × 40 mm (203 DPI ≈ 8 Dot/mm), Seitenverhältnis **3 : 10**.
  - **x max. 96** – der Druckkopf ist nur 12 mm breit, auch bei 14-mm-Rollen.
  - **y = Länge in mm × 203 / 25,4** (40 mm → 320, 30 mm → 240).
- Größere Dateien werden herunterskaliert (kein Detailgewinn), kleinere **nicht** hochskaliert.
- Querformat wird automatisch um 90° gedreht; Restflächen werden weiß aufgefüllt.
- PNG empfohlen; Farbe wird in Graustufen + 1 Bit (Floyd-Steinberg) umgewandelt.

## Etiketten

- `--status` zeigt Paper-Code, Größe, Typ (gapped/continuous) und Farbe.
- Ohne lesbaren NFC-Tag: Größe mit `--label-size 14x40` angeben.
- Die originale 14 × 40-mm-Rolle: Code `011203000301121215280F0E`, gapped, weiß.

## Typische Stolpersteine

- **`/dev/rfcomm0` fehlt** → macOS; einfach ohne Flag (Classic/BLE automatisch) oder `--classic` / `--ble`.
- **Beep bei jedem Aufruf** → normal: der Drucker piept beim Verbindungsauf- und -abbau.
- **Nur eine Verbindung** → App/anderes Gerät trennen; die LE-Seite wirbt nur, wenn kein Classic-Link steht.
- **„Print job sent“ aber kein Druck** → `--status` prüfen (Papier, Deckel), Etikett ansehen; BLE ggf. mit `--classic` wiederholen.
- **Auto-Off** kennt nur `0/15/30/60` Minuten. 5 Minuten sind in der Firmware nicht vorgesehen; undokumentierte Werte können den Drucker zum Abschalten/Absturz bringen.
- **USB-C** ist nur Laden + `ERROR0`, kein Druckkanal.

## Offline-Tests

```bash
.venv/bin/python -m unittest discover -s tests -t . -v
```
