#!/usr/bin/env python3

"""Print labels and read/change settings on a Nelko P21 (or P22) thermal label printer.

The printer speaks a small line-based command protocol over a Bluetooth Classic
serial connection (SPP / RFCOMM). Text commands and their replies end in CRLF;
two status commands are raw ESC byte sequences whose replies are raw bytes. See
README.md for the full protocol. This script implements the part needed to print
images and manage the printer.

Connect first, e.g.:
    rfcomm connect /dev/rfcomm0 XX:XX:XX:XX:XX:XX

On macOS there is no /dev/rfcomm0: use --ble (Bluetooth LE, needs `bleak`) or
--classic (RFCOMM channel 1 via IOBluetooth, needs `pyobjc-framework-IOBluetooth`).

Then, for example:
    p21_print.py --status                show the loaded label roll
    p21_print.py --ble --status          same, over Bluetooth LE (macOS)
    p21_print.py --classic --status      same, over Bluetooth Classic (macOS)
    p21_print.py --config                show DPI, versions, timer and beep
    p21_print.py --battery               show the battery level
    p21_print.py --image label.png       print an image on the loaded label
    p21_print.py --test-pattern          print a density test pattern
    p21_print.py --timeout 30            set auto power-off (0, 15, 30 or 60 min)
    p21_print.py --beep off              turn the beep off
    p21_print.py --selftest              print the built-in self-test page
    p21_print.py --check-firmware        ask Nelko's update server for newer firmware;
                                         after --image/--test-pattern, print one
                                         info label when an update exists
"""

import argparse
import asyncio
import json
import struct
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass
from enum import IntEnum

import serial
from PIL import Image, ImageEnhance, ImageOps

# --- Printer constants --------------------------------------------------------
BAUD = 115200
DEFAULT_DEVICE = "/dev/rfcomm0"
DEFAULT_DPI = 203          # the printer's real DPI is read from CONFIG?
HEAD_WIDTH_MM = 12         # the thermal head is 96 dots = 12 mm wide at 203 DPI;
                           # a wider bitmap is clipped by the head.

# Bluetooth LE fallback (macOS has no /dev/rfcomm0). Commands go to ff02 and
# replies arrive as notifications on ff01. macOS/CoreBluetooth delivers large
# writes far more reliably than many small ones: with 20-byte chunks at 12 ms
# print jobs were silently dropped, while min(MTU-3, 200) bytes at 15 ms print
# fine (verified on a P21).
BLE_PREFIX = "ble:"
BLE_FF01 = "0000ff01-0000-1000-8000-00805f9b34fb"
BLE_FF02 = "0000ff02-0000-1000-8000-00805f9b34fb"
BLE_CHUNK_MAX = 200
BLE_CHUNK_PAUSE = 0.015

# macOS classic fallback: /dev/tty.P21 never establishes an RFCOMM session, but
# IOBluetooth can open channel 1 directly (and a whole print job goes out in one
# write). Needs PyObjC: pip install pyobjc-framework-IOBluetooth.
IOBT_PREFIX = "iobt:"
IOBT_CHANNEL = 1

# On macOS, no transport flag means "pick the best one" (Classic, else BLE).
AUTO_DEVICE = "auto:"

# Auto power-off: the TIMER command takes a raw 0..3 byte; CONFIG? reports the same.
TIMER_TEXT = {0: "Never", 1: "15 minutes", 2: "30 minutes", 3: "60 minutes"}
MINUTES_TO_TIMER = {0: 0, 15: 1, 30: 2, 60: 3}

# Firmware update check: the endpoint the official app uses (plain HTTP).
FW_CHECK_URL = "http://app.nelko.net/api/firmware/verify"
FW_MODEL = "P21"

DEBUG = False
_port = None               # cached serial connection (see open_port)


# --- Enumerations from the protocol ------------------------------------------
class Status(IntEnum):
    """Printer status byte (reply to `ESC ! ?`, and byte 0 of the label block)."""

    READY = 0x00
    LID_OPEN = 0x01
    FEEDING = 0x02
    PAPER_ERROR = 0x03
    NO_PAPER = 0x04
    PAUSED = 0x10
    BUSY = 0x20
    OUT_OF_PAPER = 0x24
    LOW_BATTERY = 0x30
    OVERHEATED = 0x80
    NO_POWER = 0x90

    def __str__(self):
        return self.name.replace("_", " ").title()


class Color(IntEnum):
    """Label colour (byte 4 of the label block)."""

    UNKNOWN = 0
    TRANSPARENT = 2
    WHITE = 3
    PINK = 4
    BLUE = 5
    YELLOW = 6

    def __str__(self):
        return self.name.title()


class Style(IntEnum):
    """Label paper type (byte 7 of the label block)."""

    CONTINUOUS = 0
    GAPPED = 1
    BLACKMARK = 2

    def __str__(self):
        return self.name.title()


def _safe_enum(enum_cls, value, default):
    """Return the enum member for ``value``, or ``default`` if it is unknown."""
    try:
        return enum_cls(value)
    except ValueError:
        return default


def describe_status(byte):
    """Human-readable text for a status byte (falls back to hex for unknown codes)."""
    if byte is None:
        return "No response (printer off, out of range, or wrong device)"
    try:
        return str(Status(byte))
    except ValueError:
        return f"Unknown (0x{byte:02x})"


# --- Decoded responses --------------------------------------------------------
@dataclass
class Config:
    """Device configuration, decoded from the 10-byte `CONFIG?` payload."""

    dpi: int
    hardware_version: str
    firmware_version: str
    timer: int          # raw 0..3, see TIMER_TEXT
    beep: bool

    def __str__(self):
        return (
            f"DPI: {self.dpi}\n"
            f"Hardware version: {self.hardware_version}\n"
            f"Firmware version: {self.firmware_version}\n"
            f"Auto power-off: {TIMER_TEXT.get(self.timer, self.timer)}\n"
            f"Beep: {'On' if self.beep else 'Off'}"
        )


@dataclass
class Battery:
    """Battery status, decoded from the 2-byte `BATTERY?` payload."""

    percent: int
    charging: bool

    def __str__(self):
        text = f"Battery: {self.percent}% ({'charging' if self.charging else 'not charging'})"
        if self.charging:
            # The printer always reports 99 % while charging.
            text += "\n(Unplug the printer for a real battery reading.)"
        return text


@dataclass
class Label:
    """Loaded label roll, decoded from the 16-byte `ESC ! o` block."""

    width_mm: int
    length_mm: int
    gap_mm: int
    color: Color
    style: Style
    paper_code: str      # the 12 tag bytes as hex, or "" when no tag is readable

    def __str__(self):
        if not self.paper_code:
            return "No readable label tag"
        return (
            f"{self.width_mm}x{self.length_mm} mm, {self.style}, {self.color}, "
            f"gap {self.gap_mm} mm (paper code {self.paper_code})"
        )


# --- Response parsing ---------------------------------------------------------
def crc16(data):
    """CRC16/MODBUS (poly 0xA001, init 0xFFFF) as a 2-byte big-endian digest."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc.to_bytes(2, "big")


def _strip(reply, prefix, length):
    """Strip a text reply's ``prefix`` and trailing CRLF, checking the payload length."""
    body = reply[len(prefix):-2]
    if not reply.startswith(prefix) or len(body) != length:
        raise IOError(f"unexpected reply: {reply.hex()}")
    return body


def parse_config(payload):
    """Decode the 10-byte `CONFIG?` payload (see README 'CONFIG payload')."""
    dpi = struct.unpack(">H", payload[0:2])[0]
    return Config(
        dpi=dpi,
        hardware_version=f"{payload[2]}.{payload[3]}.{payload[4]}",
        firmware_version=f"{payload[5]}.{payload[6]}.{payload[7]}",
        timer=payload[8],
        beep=bool(payload[9]),
    )


def parse_battery(payload):
    """Decode the 2-byte `BATTERY?` payload: level in BCD, then a charging flag."""
    level = ((payload[0] >> 4) & 0x0F) * 10 + (payload[0] & 0x0F)
    return Battery(percent=level, charging=bool(payload[1]))


def parse_label(block):
    """Decode the 16-byte `ESC ! o` block (see README 'Label block')."""
    if len(block) != 16:
        if DEBUG:
            print(f"  (short/again label block: {block.hex()})")
        return Label(0, 0, 5, Color.UNKNOWN, Style.CONTINUOUS, "")
    if crc16(block[:14]) != block[14:16]:
        if DEBUG:
            print(f"  (bad label block CRC: {block.hex()})")
    fmt = block[3] >> 4                      # tag format version (high nibble of byte 3)
    # byte 7 is the paper type; for format >= 2 its high nibble is cable orientation.
    style_byte = block[7] & 0x0F if fmt >= 2 else block[7]
    tag = block[2:14]
    return Label(
        width_mm=block[13],
        length_mm=block[11],
        # byte 8 is the gap only for tag format >= 2; the stock gapped roll uses 5 mm.
        gap_mm=block[8] if (fmt >= 2 and block[8]) else 5,
        color=_safe_enum(Color, block[4], Color.UNKNOWN),
        style=_safe_enum(Style, style_byte, Style.CONTINUOUS),
        paper_code=tag.hex().upper() if any(tag) else "",
    )


# --- Serial / BLE I/O ---------------------------------------------------------
class BlePort:
    """Serial-like wrapper around the printer's Bluetooth LE GATT channel.

    Only implements the small part of pyserial's API that ``send`` uses, so the
    rest of the script works unchanged. Commands are written to ``ff02`` and
    replies arrive as notifications on ``ff01``; both are buffered here. Used
    with ``ble:NAME`` device strings (e.g. ``ble:P21``) - this is the only
    transport on macOS, which has no ``/dev/rfcomm0``.

    BLE needs the optional ``bleak`` package (``pip install bleak``).
    """

    def __init__(self, name="P21", timeout=1.0):
        self.name = name
        self.timeout = timeout
        self._buffer = bytearray()
        self._reply = threading.Condition()
        self._client = None
        self._chunk = 20
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, daemon=True).start()
        self._run(self._connect())

    def _run(self, coro, timeout=30):
        """Run a coroutine on the background loop and wait for its result."""
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    async def _connect(self):
        try:
            from bleak import BleakClient, BleakScanner
        except ImportError as error:
            raise IOError("Bluetooth LE needs the 'bleak' package: pip install bleak") from error

        device = await BleakScanner.find_device_by_filter(
            lambda found, _adv: (found.name or "").upper() == self.name.upper(),
            timeout=15,
        )
        if device is None:
            raise IOError(
                f"BLE device {self.name!r} not found - is the printer on? "
                "It only advertises LE while no Classic link is up."
            )
        self._client = BleakClient(device)
        await self._client.connect()
        await self._client.start_notify(BLE_FF01, self._on_notify)
        # Large writes are what actually get through on macOS; small ones are
        # dropped. Clamp to the negotiated MTU where the stack reports one.
        mtu = getattr(self._client, "mtu_size", 23) or 23
        self._chunk = max(20, min(mtu - 3, BLE_CHUNK_MAX))

    def _on_notify(self, _sender, data):
        with self._reply:
            self._buffer.extend(data)
            self._reply.notify_all()

    @property
    def is_open(self):
        return bool(self._client and self._client.is_connected)

    def reset_input_buffer(self):
        with self._reply:
            self._buffer.clear()

    def write(self, data):
        self._run(self._write(bytes(data)))

    async def _write(self, data):
        for start in range(0, len(data), self._chunk):
            await self._client.write_gatt_char(
                BLE_FF02, data[start:start + self._chunk], response=False
            )
            await asyncio.sleep(BLE_CHUNK_PAUSE)

    def read(self, size=1):
        """Return up to ``size`` buffered bytes, waiting at most ``timeout``."""
        deadline = time.monotonic() + self.timeout
        with self._reply:
            while len(self._buffer) < size:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._reply.wait(remaining)
            data = bytes(self._buffer[:size])
            del self._buffer[:size]
            return data

    def readline(self):
        """Return buffered bytes up to and including the next newline."""
        deadline = time.monotonic() + self.timeout
        with self._reply:
            while b"\n" not in self._buffer:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._reply.wait(remaining)
            end = self._buffer.find(b"\n") + 1 or len(self._buffer)
            data = bytes(self._buffer[:end])
            del self._buffer[:end]
            return data

    def close(self):
        if self._client is not None:
            try:
                self._run(self._client.disconnect(), timeout=5)
            except Exception:
                pass
        self._loop.call_soon_threadsafe(self._loop.stop)


_IOBT_DELEGATE = None


def _iobt_delegate_class():
    """Build the IOBluetooth RFCOMM delegate class once (PyObjC, macOS only)."""
    global _IOBT_DELEGATE
    if _IOBT_DELEGATE is None:
        import objc
        from Foundation import NSObject

        class Delegate(NSObject):
            def initWithPort_(self, port):
                self = objc.super(Delegate, self).init()
                if self is None:
                    return None
                self._port = port
                return self

            def rfcommChannelData_data_length_(self, _channel, data, length):
                self._port._on_data(bytes(data[:length]))

            def rfcommChannelOpenComplete_status_(self, _channel, status):
                self._port._open_status = status

            def rfcommChannelClosed_(self, _channel):
                self._port._closed = True

        _IOBT_DELEGATE = Delegate
    return _IOBT_DELEGATE


class IoBluetoothPort:
    """Serial-like wrapper around an RFCOMM channel opened via IOBluetooth.

    macOS creates ``/dev/tty.P21`` (and ``/dev/cu.P21``) for the paired printer,
    but never establishes an RFCOMM session on those nodes, so commands get no
    answer. Opening channel 1 through the IOBluetooth framework works and is the
    fastest transport: a full ~3.9 KB print job goes out in one write.

    Needs PyObjC (``pip install pyobjc-framework-IOBluetooth``); macOS only.
    """

    def __init__(self, name="P21", timeout=1.0):
        if sys.platform != "darwin":
            raise IOError("--classic (IOBluetooth) only works on macOS")
        try:
            from IOBluetooth import IOBluetoothDevice
        except ImportError as error:
            raise IOError(
                "Bluetooth Classic needs PyObjC: "
                "pip install pyobjc-framework-IOBluetooth"
            ) from error

        self.name = name
        self.timeout = timeout
        self._rx = bytearray()
        self._lock = threading.Lock()
        self._closed = False
        self._open_status = None

        devices = [
            device for device in IOBluetoothDevice.pairedDevices()
            if (device.getName() or "").upper() == name.upper()
        ]
        if not devices:
            raise IOError(
                f"no paired device {name!r} - pair the printer in System Settings > Bluetooth first"
            )
        self._device = devices[0]
        self._delegate = _iobt_delegate_class().alloc().initWithPort_(self)
        status, channel = self._device.openRFCOMMChannelSync_withChannelID_delegate_(
            None, IOBT_CHANNEL, self._delegate
        )
        if status != 0 or channel is None:
            raise IOError(f"could not open RFCOMM channel {IOBT_CHANNEL} on {name!r} (error {status})")
        self._channel = channel

    def _pump(self, seconds):
        """Run the thread's run loop so IOBluetooth callbacks can fire."""
        from CoreFoundation import CFRunLoopRunInMode, kCFRunLoopDefaultMode

        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            CFRunLoopRunInMode(kCFRunLoopDefaultMode, min(0.05, deadline - time.monotonic()), False)

    def _on_data(self, chunk):
        with self._lock:
            self._rx.extend(chunk)

    @property
    def is_open(self):
        return self._channel is not None and self._channel.isOpen()

    def reset_input_buffer(self):
        with self._lock:
            self._rx.clear()

    def write(self, data):
        if self._closed:
            raise IOError("RFCOMM channel closed")
        data = bytes(data)
        for start in range(0, len(data), 512):
            chunk = data[start:start + 512]
            status = self._channel.writeSync_length_(chunk, len(chunk))
            if status != 0:
                raise IOError(f"RFCOMM write failed (error {status})")

    def read(self, size=1):
        deadline = time.monotonic() + self.timeout
        while not self._closed and time.monotonic() < deadline:
            with self._lock:
                if len(self._rx) >= size:
                    break
            self._pump(0.02)
        with self._lock:
            data = bytes(self._rx[:size])
            del self._rx[:size]
        return data

    def readline(self):
        deadline = time.monotonic() + self.timeout
        while not self._closed and time.monotonic() < deadline:
            with self._lock:
                if b"\n" in self._rx:
                    break
            self._pump(0.02)
        with self._lock:
            end = self._rx.find(b"\n") + 1 or len(self._rx)
            data = bytes(self._rx[:end])
            del self._rx[:end]
        return data

    def close(self):
        if self._channel is not None:
            self._channel.closeChannel()
            self._channel = None


def _open_auto_port():
    """Connect on macOS without an explicit transport: Classic first, then BLE."""
    try:
        port = IoBluetoothPort("P21")
        if DEBUG:
            print("  (auto transport: Bluetooth Classic)")
        return port
    except Exception as classic_error:
        try:
            port = BlePort("P21")
            if DEBUG:
                print("  (auto transport: Bluetooth LE)")
            return port
        except Exception as ble_error:
            raise IOError(
                f"no printer reachable. Classic: {classic_error}. BLE: {ble_error}. "
                "Check that it is on and paired/charged."
            ) from ble_error


def open_port(device):
    """Open and cache one connection for the whole run.

    ``device`` is a serial path (Linux: ``/dev/rfcomm0``), ``ble:NAME`` for
    Bluetooth LE (macOS, or any host with ``bleak``), ``iobt:NAME`` for
    Bluetooth Classic via IOBluetooth (macOS), or ``auto:`` to try Classic
    first and fall back to BLE (the macOS default). The connection is reused
    because closing an rfcomm tty can tear down the underlying Bluetooth link.
    """
    global _port
    if _port is None or not _port.is_open:
        if device == AUTO_DEVICE:
            _port = _open_auto_port()
            time.sleep(0.2)
        elif device.startswith(BLE_PREFIX):
            _port = BlePort(device[len(BLE_PREFIX):])
            time.sleep(0.2)
        elif device.startswith(IOBT_PREFIX):
            _port = IoBluetoothPort(device[len(IOBT_PREFIX):])
            time.sleep(0.2)
        else:
            _port = serial.Serial(device, BAUD, timeout=1)
            time.sleep(0.5)
    return _port


def send(device, payload, reply_len=None):
    """Send a command and return the printer's reply.

    ``payload`` may be a str (encoded and CRLF-terminated, for text commands) or
    raw bytes (sent as-is, for ESC sequences and print jobs). ``reply_len``:
      - ``None``: read one CRLF-terminated line  (CONFIG?, BATTERY?)
      - an int:   read exactly that many raw bytes (status 1, label block 16)
      - ``0``:    do not read a reply
    """
    if isinstance(payload, str):
        payload = (payload + "\r\n").encode()
    port = open_port(device)
    port.reset_input_buffer()
    port.write(payload)
    if reply_len is None:
        reply = port.readline()
    elif reply_len == 0:
        reply = b""
    else:
        reply = port.read(reply_len)
    if DEBUG:
        shown = payload[:48] + (b"..." if len(payload) > 48 else b"")
        print(f"  >> {shown!r}\n  << {reply.hex()}")
    return reply


def get_status(device):
    """Return the current printer status byte (`ESC ! ?`)."""
    reply = send(device, b"\x1b!?\r\n", reply_len=1)
    return reply[0] if reply else None


def get_label(device):
    """Return the loaded label roll (`ESC ! o`)."""
    return parse_label(send(device, b"\x1b!o\r\n", reply_len=16))


def get_config(device):
    """Return the device configuration (`CONFIG?`)."""
    return parse_config(_strip(send(device, "CONFIG?"), b"CONFIG ", 10))


def get_battery(device):
    """Return the battery status (`BATTERY?`)."""
    return parse_battery(_strip(send(device, "BATTERY?"), b"BATTERY ", 2))


# --- Firmware update check ----------------------------------------------------
def _clean(value, limit=400):
    """Make an untrusted server string safe for one line of terminal output."""
    text = "" if value is None else str(value)
    text = "".join(char if char.isprintable() else " " for char in text)
    return " ".join(text.split())[:limit]


def parse_firmware_check(body):
    """Decode the update server's JSON reply and return its ``data`` dict."""
    reply = json.loads(body)
    if not isinstance(reply, dict) or reply.get("ret") != 200:
        raise IOError(f"unexpected firmware server reply: {_clean(body, 200)}")
    data = reply.get("data")
    if not isinstance(data, dict):
        raise IOError("firmware server reply has no data")
    return data


def check_firmware(config, model=FW_MODEL, timeout=10):
    """Ask Nelko's update server whether a newer firmware exists.

    This is the check the official app performs: it sends the hardware version,
    model and current firmware version, and gets back update metadata. The
    firmware itself can only be installed by the app (JieLi OTA).
    """
    payload = json.dumps({
        "hardwareName": config.hardware_version,
        "dev": model,
        "firmwareName": config.firmware_version,
    }).encode()
    request = urllib.request.Request(
        FW_CHECK_URL, data=payload, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
    except OSError as error:
        raise IOError(f"could not reach the update server: {error}") from error
    try:
        return parse_firmware_check(body)
    except ValueError as error:
        raise IOError(f"invalid firmware server reply: {error}") from error


def print_firmware_check(config, model=FW_MODEL):
    """Print the firmware update status on stdout; True when up to date."""
    print(f"Firmware check: {model} hardware {config.hardware_version}, "
          f"firmware {config.firmware_version}")
    info = check_firmware(config, model)
    if not info.get("needToUpdate"):
        print("Firmware is up to date.")
        return True
    print(f"Update available: {_clean(info.get('name')) or 'unknown version'}")
    for key in ("content", "remind", "versionAttachment", "md5"):
        value = _clean(info.get(key))
        if value:
            print(f"  {key}: {value}")
    print("Install it with the Nelko app (Settings -> Firmware Update).")
    return False


# --- Image rendering ----------------------------------------------------------
def image_size(label, dpi):
    """Return the print image size in dots for ``label``.

    Width is capped at the 12 mm / 96-dot head and rounded to whole bytes. The
    full label length is printable.
    """
    width = round(min(label.width_mm, HEAD_WIDTH_MM) / 25.4 * dpi / 8) * 8
    height = round(label.length_mm / 25.4 * dpi)
    return width, height


def render_image(path, width, height):
    """Load an image file and return it as the printer's 1-bpp bitmap.

    The data is MSB-first, ``width // 8`` bytes per row, where a 0 bit prints
    black. Pipeline: grayscale, autocontrast, rotate to portrait if needed, scale
    to fit, thermal-bleed correction, centre on white, Floyd-Steinberg dither.
    """
    img = ImageOps.autocontrast(ImageOps.grayscale(Image.open(path)))
    img = ImageEnhance.Contrast(img).enhance(2)
    if img.width > img.height:            # the label is portrait (narrow, tall)
        img = img.rotate(90, expand=True)
    img.thumbnail((width, height), Image.Resampling.NEAREST)

    # Thermal heads over-darken mid-tones; this piecewise curve lifts shadows so
    # the print matches the source. Tuned on a linear ramp to map 16/255 -> 81/255
    # while keeping 0 and 255 fixed (slopes 5.0625 then ~0.728).
    lut = [int(i * 5.0625) if i <= 16 else int(81 + (i - 16) * 0.728) for i in range(256)]
    img = img.point(lut)

    canvas = Image.new("L", (width, height), 255)   # white canvas of the exact size
    canvas.paste(img, ((width - img.width) // 2, (height - img.height) // 2))
    bitmap = canvas.convert("1", dither=Image.Dither.FLOYDSTEINBERG)

    data = bitmap.tobytes()
    return data.ljust((width // 8) * height, b"\xff")   # pad with white if short


FONT_CANDIDATES = (
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)


def _load_font(size):
    """Load a bold TrueType font, falling back to Pillow's built-in bitmap font."""
    from PIL import ImageFont

    for path in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def render_text(lines, width, height):
    """Render short text lines black-on-white as the printer's 1-bpp bitmap.

    Picks the largest font size that fits the label, e.g. for the firmware
    update note. Returns ``width // 8 * height`` bytes (0 = black).
    """
    from PIL import ImageDraw

    canvas = Image.new("1", (width, height), 1)      # 1 = white
    draw = ImageDraw.Draw(canvas)
    for size in range(28, 9, -1):
        font = _load_font(size)
        boxes = [font.getbbox(line) for line in lines]
        widths = [right - left for left, _top, right, _bottom in boxes]
        heights = [bottom - top for _left, top, _right, bottom in boxes]
        gap = max(2, size // 6)
        total = sum(heights) + gap * (len(lines) - 1)
        if max(widths) <= width - 8 and total <= height - 16:
            break
    top = (height - total) // 2
    for line, box, line_height in zip(lines, boxes, heights):
        left, _top, right, _bottom = box
        draw.text(((width - (right - left)) // 2 - left, top - box[1]),
                  line, font=font, fill=0)
        top += line_height + gap
    return canvas.tobytes()


def build_test_pattern(width, height):
    """Return a 1-bpp density test pattern: eight bands of fill levels and line grids."""
    image = Image.new("1", (width, height), 1)        # 1 = white
    band = height // 8
    for index in range(8):
        top = index * band
        for y in range(top + 2, top + band - 2):
            for x in range(width):
                match index:
                    case 0: black = True                       # solid black
                    case 1: black = x % 2 == 0 or y % 2 == 0    # ~75 %
                    case 2: black = (x + y) % 2 == 0            # 50 % checkerboard
                    case 3: black = x % 2 == 0 and y % 2 == 0   # ~25 %
                    case 4: black = (y - top) % 2 == 0          # 1 px horizontal lines
                    case 5: black = x % 2 == 0                  # 1 px vertical lines
                    case 6: black = ((y - top) // 2) % 2 == 0   # 2 px horizontal lines
                    case _: black = (x // 2) % 2 == 0           # 2 px vertical lines
                if black:
                    image.putpixel((x, y), 0)
    return image.tobytes()


def build_job(label, image, width, height, density, copies):
    """Build the TSPL print sequence: SIZE, GAP, DIRECTION, DENSITY, CLS, BITMAP, PRINT."""
    header = (
        f"\r\nSIZE {label.width_mm} mm,{label.length_mm} mm\r\n"
        f"GAP {label.gap_mm} mm,0 mm\r\n"
        "DIRECTION 1,1\r\n"
        f"DENSITY {density}\r\n"
        "CLS\r\n"
        f"BITMAP 0,0,{width // 8},{height},1,"
    ).encode()
    return header + image + f"\r\nPRINT {copies}\r\n".encode()


# --- High-level actions -------------------------------------------------------
def wait_ready(device, timeout=20):
    """Wait until the printer is ready again (e.g. after feeding a label)."""
    deadline = time.monotonic() + timeout
    status = get_status(device)
    while status in (Status.BUSY, Status.FEEDING) and time.monotonic() < deadline:
        time.sleep(0.5)
        status = get_status(device)
    return status


def print_firmware_note(device, label, args, config):
    """Check for a newer firmware and print at most one info label.

    Runs after a print job. A label is only used when an update actually exists;
    if the check fails (offline) or the printer is not ready, nothing is printed.
    """
    try:
        info = check_firmware(config, args.model, timeout=5)
    except IOError as error:
        print(f"Firmware check failed: {error}")
        return
    if not info.get("needToUpdate"):
        print("Firmware is up to date; no firmware label printed.")
        return

    version = _clean(info.get("name")) or "new version"
    width, height = image_size(label, config.dpi)
    lines = ["FIRMWARE", "UPDATE", version,
             f"from {config.firmware_version}", "install via", "Nelko app"]
    image = render_text(lines, width, height)

    status = wait_ready(device)
    if status != Status.READY:
        print(f"Not printing the firmware label: {describe_status(status)}")
        return
    print(f"Firmware {version} available - printing one info label.")
    send(device, build_job(label, image, width, height, args.density, 1), reply_len=16)


def do_print(device, args):
    """Render and print an image or the test pattern on the loaded label."""
    status = get_status(device)
    if status != Status.READY:
        print(f"Printer not ready: {describe_status(status)}")
        return

    label = get_label(device)
    if args.label_size:                     # override the tag-reported size
        width_mm, length_mm = (int(v) for v in args.label_size.lower().split("x"))
        label.width_mm, label.length_mm = width_mm, length_mm
    if not label.width_mm or not label.length_mm:
        print("No readable label tag; pass the size with --label-size WxL, e.g. --label-size 14x40.")
        return

    config = get_config(device)
    width, height = image_size(label, config.dpi)
    source = "test pattern" if args.test_pattern else args.image
    print(f"Printing {source} at {width}x{height} dots on a {label.width_mm}x{label.length_mm} mm label")

    image = build_test_pattern(width, height) if args.test_pattern else render_image(args.image, width, height)
    reply = send(device, build_job(label, image, width, height, args.density, args.copies), reply_len=16)

    # A successful job normally gets no reply; a valid 16-byte block carries a status.
    if len(reply) == 16 and crc16(reply[:14]) == reply[14:16] and reply[0] != Status.READY:
        print(f"Printer reported: {describe_status(reply[0])}")
    print("Print job sent.")
    if args.check_firmware:
        print_firmware_note(device, label, args, config)


def main():
    """Parse arguments and run the requested action."""
    parser = argparse.ArgumentParser(description="Print and manage a Nelko P21/P22 label printer.")
    parser.add_argument("--device", default=DEFAULT_DEVICE, help="serial device (default %(default)s)")
    transport = parser.add_mutually_exclusive_group()
    transport.add_argument("--ble", nargs="?", const="P21", metavar="NAME",
                           help="use Bluetooth LE instead of a serial port (macOS); "
                                "optional printer name, default P21")
    transport.add_argument("--classic", nargs="?", const="P21", metavar="NAME",
                           help="use Bluetooth Classic RFCOMM via IOBluetooth (macOS); "
                                "optional printer name, default P21")
    parser.add_argument("--image", help="image file to print on the loaded label")
    parser.add_argument("--test-pattern", action="store_true", help="print a 1-bit density test pattern")
    parser.add_argument("--density", type=int, default=15, help="print darkness 1-15 (default 15)")
    parser.add_argument("--copies", type=int, default=1, help="number of copies (default 1)")
    parser.add_argument("--label-size", metavar="WxL",
                        help="override label size in mm, e.g. 14x40 (needed when no tag is readable)")
    parser.add_argument("--status", action="store_true", help="show the loaded label roll")
    parser.add_argument("--config", action="store_true", help="show DPI, versions, timer and beep")
    parser.add_argument("--battery", action="store_true", help="show the battery level")
    parser.add_argument("--check-firmware", action="store_true",
                        help="check Nelko's update server (needs internet); with a print "
                             "job, also print one info label when an update exists")
    parser.add_argument("--model", default=FW_MODEL, metavar="NAME",
                        help="model name for the firmware check (default %(default)s)")
    parser.add_argument("--timeout", type=int, choices=[0, 15, 30, 60], help="set auto power-off (minutes)")
    parser.add_argument("--beep", choices=["on", "off"], help="turn the beep on or off")
    parser.add_argument("--selftest", action="store_true", help="print the built-in self-test page")
    parser.add_argument("--debug", action="store_true", help="print the raw bytes sent and received")
    args = parser.parse_args()

    if len(sys.argv) == 1:
        parser.print_help()
        return

    global DEBUG
    DEBUG = args.debug
    if args.ble:
        device = f"{BLE_PREFIX}{args.ble}"
    elif args.classic:
        device = f"{IOBT_PREFIX}{args.classic}"
    elif args.device != DEFAULT_DEVICE or sys.platform != "darwin":
        device = args.device
    else:
        device = AUTO_DEVICE          # macOS: Classic first, then BLE

    try:
        if args.image or args.test_pattern:
            do_print(device, args)
        elif args.status:
            print(f"Status: {describe_status(get_status(device))}")
            print(f"Label: {get_label(device)}")
        elif args.config:
            print(get_config(device))
        elif args.battery:
            print(get_battery(device))
        elif args.check_firmware:
            try:
                print_firmware_check(get_config(device), args.model)
            except IOError as error:
                print(f"Firmware check failed: {error}")
                sys.exit(1)
        elif args.timeout is not None:
            send(device, f"TIMER {chr(MINUTES_TO_TIMER[args.timeout])}", reply_len=0)
            print(get_config(device))
        elif args.beep is not None:
            send(device, f"BEEP {chr(1 if args.beep == 'on' else 0)}", reply_len=0)
            print(get_config(device))
        elif args.selftest:
            print("Printing self-test page...")
            send(device, "SELFTEST", reply_len=0)
    except (serial.SerialException, IOError, OSError) as error:
        print(f"Error talking to the printer: {error}")
        sys.exit(1)
    except Exception as error:      # bleak raises its own exception types
        print(f"Error talking to the printer: {error}")
        if DEBUG:
            raise
        sys.exit(1)


if __name__ == "__main__":
    main()
