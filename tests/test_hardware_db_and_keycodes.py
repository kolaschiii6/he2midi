"""Unit tests for USB HID keycode labels (ANSI + ISO) and the HE hardware database."""

from __future__ import annotations

import unittest

from he2midi.core.inputs.base import DeviceStatus
from he2midi.core.inputs.hardware_db import build_diagnostic_descriptor, lookup_hardware
from he2midi.core.inputs.hid_backend import HidBackend
from he2midi.core.inputs.hid_transport import HidDeviceInfo
from he2midi.core.inputs.keycodes import (
    analogsense_scancode_to_key_id,
    format_hid_usage_label,
    format_key_label,
    hid_key_id,
)

try:
    from tests.fakes import FakeHidTransport
except ImportError:  # pragma: no cover
    from fakes import FakeHidTransport  # type: ignore[no-redef]


class TestKeycodes(unittest.TestCase):
    def test_ansi_and_iso_keyboard_usages(self) -> None:
        self.assertEqual(hid_key_id(0x07, 0x04), "hid:07:04")
        self.assertEqual(format_key_label("hid:07:04"), "A")
        self.assertEqual(format_key_label("hid:07:e0"), "Left Ctrl")
        self.assertEqual(format_key_label("hid:07:e4"), "Right Ctrl")
        self.assertEqual(format_key_label("hid:07:31"), "Backslash")
        self.assertEqual(format_key_label("hid:07:32"), "ISO Hash")
        self.assertEqual(format_key_label("hid:07:64"), "ISO Backslash")
        self.assertEqual(format_key_label("hid:07:68"), "F13")
        self.assertEqual(format_key_label("hid:07:73"), "F24")

    def test_consumer_vendor_matrix_and_gamepad_labels(self) -> None:
        self.assertEqual(format_key_label("hid:0c:e2"), "Mute")
        self.assertEqual(format_key_label("hid:0c:cd"), "Play / Pause")
        self.assertEqual(format_key_label("vendor:sayo:0"), "Sayo Key 1")
        self.assertEqual(format_key_label("vendor:sayo:2"), "Sayo Key 3")
        self.assertEqual(format_key_label("matrix:42"), "Matrix Key 42")
        self.assertEqual(format_key_label("gamepad:xinput:0:lt"), "XInput 1 · LT")
        self.assertEqual(format_key_label("gamepad:xinput:1:rx"), "XInput 2 · Right Stick X")
        self.assertEqual(format_key_label("gamepad:dinput:0:x"), "Joystick 1 · Axis X")
        self.assertEqual(format_hid_usage_label(0x07, 0xFF), "HID 07:FF")
        self.assertEqual(analogsense_scancode_to_key_id(0x04), "hid:07:04")
        self.assertEqual(analogsense_scancode_to_key_id(0x64), "hid:07:64")
        self.assertEqual(analogsense_scancode_to_key_id(0x3CD), "hid:0c:cd")
        self.assertEqual(analogsense_scancode_to_key_id(0x394), "hid:0c:194")
        self.assertEqual(analogsense_scancode_to_key_id(0x409), "vendor:oem:fn")
        self.assertEqual(format_key_label("vendor:oem:fn"), "Fn")
        self.assertEqual(format_key_label("vendor:oem:profile1"), "Profile 1")


class TestHardwareDb(unittest.TestCase):
    def test_native_caveat_and_unsupported_entries(self) -> None:
        sayo = lookup_hardware(0x8089, 0x0009, platform="win32")
        self.assertIsNotNone(sayo)
        assert sayo is not None
        self.assertEqual(sayo.support_level, "native")
        self.assertEqual(sayo.default_status, DeviceStatus.READY)

        keychron = lookup_hardware(0x3434, 0x0B10, platform="linux")
        self.assertIsNotNone(keychron)
        assert keychron is not None
        self.assertEqual(keychron.default_status, DeviceStatus.POLLING_STOCK_WARNING)
        self.assertIn("AnalogSense", keychron.status_message)

        # Razer: NEEDS_VENDOR_SOFTWARE on Windows, UNSUPPORTED_HARDWARE on Linux/macOS
        razer_win = lookup_hardware(0x1532, 0x0266, platform="win32")
        self.assertIsNotNone(razer_win)
        assert razer_win is not None
        self.assertEqual(razer_win.default_status, DeviceStatus.NEEDS_VENDOR_SOFTWARE)
        self.assertIn("Synapse", razer_win.status_message)

        razer_linux = lookup_hardware(0x1532, 0x0266, platform="linux")
        self.assertIsNotNone(razer_linux)
        assert razer_linux is not None
        self.assertEqual(razer_linux.default_status, DeviceStatus.UNSUPPORTED_HARDWARE)

        # Known unsupported boards
        for vid, pid, vendor in (
            (0x1038, 0x1628, "SteelSeries"),
            (0x1B1C, 0x1BF0, "Corsair"),
            (0x046D, 0xC354, "Logitech"),
            (0x3151, 0x4015, "Akko / MonsGeek"),
        ):
            entry = lookup_hardware(vid, pid, platform="win32")
            self.assertIsNotNone(entry, f"Expected hardware_db entry for {vendor}")
            assert entry is not None
            self.assertEqual(entry.default_status, DeviceStatus.UNSUPPORTED_HARDWARE)

    def test_hid_backend_emits_deduplicated_diagnostic_descriptor(self) -> None:
        # SteelSeries Apex Pro exposes multiple HID interfaces; discovery should emit 1 diagnostic entry
        infos = [
            HidDeviceInfo(
                path=f"fake://apex-if{i}".encode("utf-8"),
                vendor_id=0x1038,
                product_id=0x1628,
                usage_page=0xFF00 + i,
                usage=1,
                interface_number=i,
                manufacturer_string="SteelSeries",
                product_string="SteelSeries Apex Pro TKL",
                serial_number="APEX01",
            )
            for i in range(3)
        ]
        backend = HidBackend(transport=FakeHidTransport(devices=infos), platform="win32")
        discovered = backend.discover()
        self.assertEqual(len(discovered), 1)
        self.assertEqual(discovered[0].status, DeviceStatus.UNSUPPORTED_HARDWARE)
        self.assertIn("Apex Pro", discovered[0].product_name)

        diag = build_diagnostic_descriptor(infos[0], platform="win32")
        self.assertIsNotNone(diag)


if __name__ == "__main__":
    unittest.main()
