"""Unit tests for cross-platform MIDI backends, Phase 2 input abstractions, and import safety."""

from __future__ import annotations

import importlib
import unittest

from he2midi.core.config import AppConfig
from he2midi.core.engine import MidiEngine
from he2midi.core.inputs.base import (
    AnalogSample,
    DeviceBusyError,
    DeviceStatus,
    InputDeviceDescriptor,
    KeyId,
    TransportMode,
)
from he2midi.core.inputs.hid_transport import HidDeviceInfo
from he2midi.core.midi import MidiPortInfo
from he2midi.gui.tray import NullTrayController

try:
    from tests.fakes import FakeHidHandle, FakeHidTransport, MockMidiOut
except ImportError:  # pragma: no cover
    from fakes import FakeHidHandle, FakeHidTransport, MockMidiOut  # type: ignore[no-redef]


class TestMidiBackends(unittest.TestCase):
    def test_mock_midi_out_records_cc_and_learn_sweep(self) -> None:
        midi = MockMidiOut(
            ports=[
                MidiPortInfo(port_id="0", name="Microsoft GS Wavetable Synth"),
                MidiPortInfo(port_id="1", name="loopMIDI Port"),
            ]
        )
        preferred = midi.find_preferred_port()
        self.assertIsNotNone(preferred)
        assert preferred is not None
        self.assertEqual(preferred.name, "loopMIDI Port")

        opened = midi.open_port(preferred.port_id)
        self.assertTrue(midi.is_open)
        self.assertEqual(midi.active_port_name, "loopMIDI Port")
        self.assertEqual(opened.port_id, "1")

        midi.send_cc(channel=2, cc_number=11, value=64)
        midi.send_cc(channel=99, cc_number=200, value=-5)  # Clamping
        self.assertEqual(len(midi.messages), 2)
        self.assertEqual((midi.messages[0].channel, midi.messages[0].cc_number, midi.messages[0].value), (2, 11, 64))
        self.assertEqual((midi.messages[1].channel, midi.messages[1].cc_number, midi.messages[1].value), (16, 127, 0))

        midi.messages.clear()
        midi.send_learn_sweep(channel=1, cc_number=11)
        self.assertEqual(midi.messages[0].value, 0)
        self.assertEqual(midi.messages[-1].value, 0)
        self.assertIn(127, [m.value for m in midi.messages])

    def test_engine_connects_virtual_midi_port_when_supported(self) -> None:
        cfg = AppConfig()
        midi = MockMidiOut(ports=[], supports_virtual=True)
        engine = MidiEngine(cfg, midi=midi)

        self.assertTrue(engine.connect_midi())
        self.assertTrue(engine.snapshot.midi_connected)
        self.assertEqual(engine.snapshot.midi_port_name, "he2midi")


class TestPhase2InputAbstractions(unittest.TestCase):
    def test_key_id_roundtrip_and_validation(self) -> None:
        for raw in ("hid:07:e0", "hid:07:64", "hid:0c:e2", "vendor:sayo:0", "matrix:42", "gamepad:xinput:0:lt"):
            kid = KeyId.from_string(raw)
            self.assertEqual(kid.to_string(), raw)

        with self.assertRaises(ValueError):
            KeyId.from_string("invalid:123")
        with self.assertRaises(ValueError):
            KeyId.from_string("hid:")

    def test_descriptor_sample_and_error_types(self) -> None:
        desc = InputDeviceDescriptor(
            backend="hid",
            protocol_id="wooting_v2",
            device_id="hid:31e3:1312:SN001",
            os_path=b"/dev/hidraw0",
            vendor_id=0x31E3,
            product_id=0x1312,
            vendor_name="Wooting",
            product_name="Wooting 60HE",
            transport_mode=TransportMode.PUSH,
        )
        sample = AnalogSample(
            device_id=desc.device_id,
            key_id="hid:07:04",
            normalized=0.5,
            raw_value=512.0,
            raw_unit="u10",
            timestamp=123.456,
        )
        self.assertEqual(desc.status, DeviceStatus.READY)
        self.assertAlmostEqual(sample.normalized, 0.5)

        err = DeviceBusyError("Locked by WebHID")
        self.assertEqual(err.status, DeviceStatus.BUSY_IN_USE)

    def test_fake_hid_transport_enumerate_and_io(self) -> None:
        dev_info = HidDeviceInfo(
            path=b"fake://sayo0",
            vendor_id=0x8089,
            product_id=0x0009,
            usage_page=0xFF11,
            usage=0x0001,
            interface_number=2,
            manufacturer_string="SayoDevice",
            product_string="SayoDevice O3C",
            serial_number="SN001",
        )
        handle = FakeHidHandle(
            on_write=lambda pkt: [bytes([0x21, 0x03, 0x00, 0x00, 0x04, 0x00, 0x1C, pkt[7]])],
        )
        transport = FakeHidTransport(devices=[dev_info], handles={dev_info.path: handle})

        self.assertEqual(len(transport.enumerate(vendor_id=0x8089)), 1)
        self.assertEqual(len(transport.enumerate(vendor_id=0x31E3)), 0)

        h = transport.open_path(dev_info.path)
        h.set_nonblocking(True)
        h.write(bytes([0x21, 0x03, 0x00, 0x00, 0x04, 0x00, 0x1C, 0x01]))
        reply = h.read(64)
        self.assertEqual(reply[6], 0x1C)
        self.assertEqual(reply[7], 0x01)
        h.close()
        self.assertTrue(handle.closed)


class TestCrossPlatformImportSafety(unittest.TestCase):
    def test_core_cli_and_tray_modules_import_cleanly(self) -> None:
        modules = [
            "he2midi",
            "he2midi.core.config",
            "he2midi.core.dsp",
            "he2midi.core.engine",
            "he2midi.core.midi",
            "he2midi.core.midi.base",
            "he2midi.core.midi.winmm",
            "he2midi.core.midi.rtmidi_backend",
            "he2midi.core.inputs",
            "he2midi.core.inputs.base",
            "he2midi.core.inputs.hid_transport",
            "he2midi.core.inputs.hid_backend",
            "he2midi.core.inputs.hid_protocols",
            "he2midi.core.inputs.hid_protocols.base",
            "he2midi.core.inputs.hid_protocols.sayo_v2",
            "he2midi.core.inputs.hid_protocols.wooting",
            "he2midi.core.inputs.hid_protocols.drunkdeer",
            "he2midi.core.inputs.hid_protocols.nuphy",
            "he2midi.core.inputs.hid_protocols.keychron",
            "he2midi.core.inputs.hid_protocols.madlions",
            "he2midi.core.inputs.hid_protocols.razer_hid",
            "he2midi.core.inputs.hardware_db",
            "he2midi.core.inputs.keycodes",
            "he2midi.core.inputs.manager",
            "he2midi.core.inputs.gamepad_win",
            "he2midi.cli",
            "he2midi.gui.tray",
        ]
        for mod_name in modules:
            mod = importlib.import_module(mod_name)
            self.assertIsNotNone(mod)

    def test_null_tray_controller_is_safe_noop(self) -> None:
        tray = NullTrayController()
        self.assertFalse(tray.is_supported)
        tray.show()
        tray.hide()
        tray.stop()


if __name__ == "__main__":
    unittest.main()
