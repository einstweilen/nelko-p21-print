#!/usr/bin/env python3

"""Offline tests for the protocol helpers in p21_print.py (no printer needed).

Run from the repository root:

    python -m unittest discover -s tests -t . -v
"""

import argparse
import json
import sys
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import p21_print as p  # noqa: E402

LABEL_BLOCK = bytes.fromhex("000c011203000301121215280f0eed03")
CONFIG_PAYLOAD = bytes.fromhex("00cb00020204020e0201")
BATTERY_PAYLOAD = bytes.fromhex("9901")


class TestCrc(unittest.TestCase):
    def test_known_vector(self):
        # Vector used by test.py: label tag bytes without the two CRC bytes.
        self.assertEqual(p.crc16(bytes.fromhex("200c011203000301121215280f0e")), b"\x0d\x22")

    def test_label_block_crc(self):
        self.assertEqual(p.crc16(LABEL_BLOCK[:14]), LABEL_BLOCK[14:])


class TestParsers(unittest.TestCase):
    def test_config(self):
        config = p.parse_config(CONFIG_PAYLOAD)
        self.assertEqual(config.dpi, 203)
        self.assertEqual(config.hardware_version, "0.2.2")
        self.assertEqual(config.firmware_version, "4.2.14")
        self.assertEqual(config.timer, 2)
        self.assertTrue(config.beep)

    def test_battery(self):
        battery = p.parse_battery(BATTERY_PAYLOAD)
        self.assertEqual(battery.percent, 99)
        self.assertTrue(battery.charging)

    def test_label(self):
        label = p.parse_label(LABEL_BLOCK)
        self.assertEqual((label.width_mm, label.length_mm), (14, 40))
        self.assertEqual(label.gap_mm, 5)
        self.assertIs(label.color, p.Color.WHITE)
        self.assertIs(label.style, p.Style.GAPPED)
        self.assertEqual(label.paper_code, "011203000301121215280F0E")

    def test_short_label_block_is_not_fatal(self):
        label = p.parse_label(b"")
        self.assertEqual(label.paper_code, "")
        self.assertIn("No readable label tag", str(label))

    def test_status(self):
        self.assertEqual(p.describe_status(0), "Ready")
        self.assertIn("Unknown", p.describe_status(0x55))
        self.assertIn("No response", p.describe_status(None))


class TestImageSize(unittest.TestCase):
    def label(self, width_mm=14, length_mm=40):
        return p.Label(width_mm, length_mm, 5, p.Color.WHITE, p.Style.GAPPED, "TAG")

    def test_full_label(self):
        self.assertEqual(p.image_size(self.label(), 203), (96, 320))

    def test_head_is_capped_at_12_mm(self):
        # A 20 mm wide label still prints on the 96-dot / 12 mm head.
        self.assertEqual(p.image_size(self.label(width_mm=20), 203)[0], 96)

    def test_shorter_label(self):
        self.assertEqual(p.image_size(self.label(length_mm=30), 203), (96, 240))


class TestJob(unittest.TestCase):
    def test_build_job(self):
        label = p.Label(14, 40, 5, p.Color.WHITE, p.Style.GAPPED, "TAG")
        image = bytes(12 * 320)
        job = p.build_job(label, image, 96, 320, 15, 1)
        header = job[: len(job) - len(image) - len(b"\r\nPRINT 1\r\n")]
        self.assertTrue(header.startswith(b"\r\nSIZE 14 mm,40 mm\r\nGAP 5 mm,0 mm\r\n"))
        self.assertIn(b"DENSITY 15\r\nCLS\r\nBITMAP 0,0,12,320,1,", header)
        self.assertTrue(job.endswith(b"\r\nPRINT 1\r\n"))
        self.assertEqual(len(job), len(header) + len(image) + len(b"\r\nPRINT 1\r\n"))


class TestFirmwareCheck(unittest.TestCase):
    def test_update_available(self):
        body = json.dumps({
            "ret": 200, "msg": "success",
            "data": {"needToUpdate": True, "name": "4.2.15", "content": "fixes",
                     "remind": None, "versionAttachment": "http://example/fw.bin",
                     "md5": "abc"},
        }).encode()
        data = p.parse_firmware_check(body)
        self.assertTrue(data["needToUpdate"])
        self.assertEqual(data["name"], "4.2.15")

    def test_up_to_date(self):
        body = b'{"ret":200,"msg":"success","data":{"needToUpdate":false}}'
        self.assertFalse(p.parse_firmware_check(body)["needToUpdate"])

    def test_error_reply(self):
        with self.assertRaises(IOError):
            p.parse_firmware_check(b'{"ret":500,"msg":"error","data":null}')

    def test_clean_strips_control_characters(self):
        self.assertEqual(p._clean("a\x1b[31mb\nc"), "a [31mb c")


class TestFirmwareLabel(unittest.TestCase):
    def setUp(self):
        self.label = p.Label(14, 40, 5, p.Color.WHITE, p.Style.GAPPED, "TAG")
        self.config = p.Config(203, "0.2.2", "4.2.14", 2, True)
        self.args = argparse.Namespace(model="P21", density=15, copies=5)

    def test_no_label_when_up_to_date(self):
        with mock.patch.object(p, "check_firmware", return_value={"needToUpdate": False}), \
             mock.patch.object(p, "send") as send, \
             mock.patch("builtins.print"):
            p.print_firmware_note("ble:P21", self.label, self.args, self.config)
        send.assert_not_called()

    def test_exactly_one_label_when_update_available(self):
        info = {"needToUpdate": True, "name": "4.2.15"}
        with mock.patch.object(p, "check_firmware", return_value=info), \
             mock.patch.object(p, "get_status", return_value=p.Status.READY), \
             mock.patch.object(p, "send") as send, \
             mock.patch("builtins.print"):
            p.print_firmware_note("ble:P21", self.label, self.args, self.config)
        self.assertEqual(send.call_count, 1)
        job = send.call_args.args[1]
        self.assertTrue(job.endswith(b"\r\nPRINT 1\r\n"))   # one copy, even with --copies 5

    def test_no_label_when_printer_not_ready(self):
        info = {"needToUpdate": True, "name": "4.2.15"}
        with mock.patch.object(p, "check_firmware", return_value=info), \
             mock.patch.object(p, "get_status", return_value=p.Status.NO_PAPER), \
             mock.patch.object(p, "send") as send, \
             mock.patch("builtins.print"):
            p.print_firmware_note("ble:P21", self.label, self.args, self.config)
        send.assert_not_called()

    def test_render_text_size(self):
        data = p.render_text(["FIRMWARE", "UPDATE", "4.2.15"], 96, 320)
        self.assertEqual(len(data), 12 * 320)
        self.assertNotEqual(data, b"\xff" * (12 * 320))


if __name__ == "__main__":
    unittest.main()
