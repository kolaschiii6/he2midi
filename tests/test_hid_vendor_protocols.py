"""Comprehensive fixture replay, protocol parser, error-path, and Bind/Learn tests for Tier 1 HID adapters."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import unittest

from he2midi.core.config import (
    AppConfig,
    BindingConfig,
    DeviceBindingRef,
    DspConfig,
    MidiTargetConfig,
)
from he2midi.core.engine import MidiEngine
from he2midi.core.inputs.base import DeviceBackendError, DeviceStatus, TransportMode
from he2midi.core.inputs.gamepad_win import GamepadWinBackend
from he2midi.core.inputs.hid_backend import HidBackend
from he2midi.core.inputs.hid_protocols import (
    HID_PROTOCOL_ADAPTERS,
    DrunkDeerAdapter,
    KeychronAdapter,
    MadlionsAdapter,
    NuPhyAdapter,
    RazerHidAdapter,
    SayoV2Adapter,
    WootingV1Adapter,
    WootingV2Adapter,
)
from he2midi.core.inputs.hid_transport import HidDeviceInfo
from he2midi.core.inputs.manager import DeviceManager

try:
    from tests.fakes import FakeHidHandle, FakeHidTransport, MockMidiOut
    from tests.hid_fixture_harness import FakeGamepadPoller, VirtualClock, load_hid_fixture
    from tests.protocol_builders import (
        build_drunkdeer_reply_chunks,
        build_keychron_full_replies,
        build_keychron_single_reply,
        build_keychron_version_reply,
        build_madlions_reply_packet,
        build_nuphy_report,
        build_razer_v2_report,
        build_razer_v3_report,
        build_sayo_v2_reply_packet,
        build_wooting_v2_report,
    )
except ImportError:  # pragma: no cover
    from fakes import FakeHidHandle, FakeHidTransport, MockMidiOut  # type: ignore[no-redef]
    from hid_fixture_harness import FakeGamepadPoller, VirtualClock, load_hid_fixture  # type: ignore[no-redef]
    from protocol_builders import (  # type: ignore[no-redef]
        build_drunkdeer_reply_chunks,
        build_keychron_full_replies,
        build_keychron_single_reply,
        build_keychron_version_reply,
        build_madlions_reply_packet,
        build_nuphy_report,
        build_razer_v2_report,
        build_razer_v3_report,
        build_sayo_v2_reply_packet,
        build_wooting_v2_report,
    )

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "hid"


def _clean_dsp(**overrides) -> DspConfig:
    defaults = {
        "deadzone_start": 0.0,
        "deadzone_end": 0.0,
        "curve": "linear",
        "smoothing_ms": 0.0,
        "release_damping_ms": 0.0,
        "max_midi_hz": 0.0,
    }
    defaults.update(overrides)
    return DspConfig(**defaults)


def _make_binding(
    binding_id: str,
    device_id: str,
    protocol_id: str,
    key_id: str,
    channel: int = 1,
    cc_number: int = 11,
    raw_unit: str = "u8",
) -> BindingConfig:
    return BindingConfig(
        id=binding_id,
        name=binding_id,
        enabled=True,
        source=DeviceBindingRef(
            backend="hid",
            protocol_id=protocol_id,
            device_id=device_id,
            key_id=key_id,
            raw_unit=raw_unit,
            use_custom_range=False,
        ),
        dsp=_clean_dsp(),
        midi=MidiTargetConfig(channel=channel, cc_number=cc_number),
    )


class TestStaticRegistryAndDiscovery(unittest.TestCase):
    def test_static_registry_contains_all_vendor_adapters(self) -> None:
        ids = [a.protocol_id for a in HID_PROTOCOL_ADAPTERS]
        self.assertEqual(
            ids,
            [
                "sayo_v2",
                "wooting_v2",
                "wooting_v1",
                "drunkdeer",
                "nuphy",
                "keychron",
                "madlions",
                "razer_hid",
            ],
        )

    def test_wooting_v2_supersedes_v1_regardless_of_enumeration_order(self) -> None:
        # Expose v1 (0xFF54) BEFORE v2 (0xFF53) for the same physical Wooting board
        v1_if = HidDeviceInfo(
            path=b"fake://wooting-if-v1",
            vendor_id=0x31E3,
            product_id=0x1312,
            usage_page=0xFF54,
            usage=1,
            interface_number=3,
            manufacturer_string="Wooting",
            product_string="Wooting 60HE+",
            serial_number="W60-DUAL",
        )
        v2_if = HidDeviceInfo(
            path=b"fake://wooting-if-v2",
            vendor_id=0x31E3,
            product_id=0x1312,
            usage_page=0xFF53,
            usage=1,
            interface_number=2,
            manufacturer_string="Wooting",
            product_string="Wooting 60HE+",
            serial_number="W60-DUAL",
        )
        # Second distinct Wooting board with only v1 firmware must still be discovered
        other_v1 = HidDeviceInfo(
            path=b"fake://wooting-one",
            vendor_id=0x03EB,
            product_id=0xFF01,
            usage_page=0xFF54,
            usage=1,
            interface_number=2,
            manufacturer_string="Wooting",
            product_string="Wooting One",
            serial_number="W1-OLD",
        )
        backend = HidBackend(transport=FakeHidTransport(devices=[v1_if, v2_if, other_v1]), platform="win32")
        descs = backend.discover()
        self.assertEqual(len(descs), 2)
        by_id = {d.device_id: d for d in descs}
        self.assertEqual(by_id["hid:31e3:1312:W60-DUAL"].protocol_id, "wooting_v2")
        self.assertEqual(by_id["hid:31e3:1312:W60-DUAL"].raw_unit, "u10")
        self.assertEqual(by_id["hid:03eb:ff01:W1-OLD"].protocol_id, "wooting_v1")

    def test_non_he_keychron_and_razer_mouse_do_not_false_match(self) -> None:
        non_he_keychron = HidDeviceInfo(
            path=b"fake://keychron-q1-pro",
            vendor_id=0x3434,
            product_id=0x0610,  # Not a Keychron HE PID
            usage_page=0xFF60,
            usage=0x61,
            interface_number=1,
            manufacturer_string="Keychron",
            product_string="Keychron Q1 Pro",
            serial_number="KC-MECH",
        )
        razer_mouse = HidDeviceInfo(
            path=b"fake://razer-deathadder",
            vendor_id=0x1532,
            product_id=0x0084,
            usage_page=0x0001,
            usage=0x0000,
            interface_number=1,
            manufacturer_string="Razer",
            product_string="Razer DeathAdder V2",
            serial_number="RZ-MOUSE",
        )
        backend = HidBackend(
            transport=FakeHidTransport(devices=[non_he_keychron, razer_mouse]),
            platform="win32",
        )
        self.assertEqual(backend.discover(), [])

    def test_all_known_unsupported_boards_detected_and_never_written(self) -> None:
        unsupported_boards = [
            (0x1038, 0x1628, "SteelSeries", "SteelSeries Apex Pro TKL"),
            (0x1B1C, 0x1BF0, "Corsair", "Corsair K70 MAX"),
            (0x046D, 0xC354, "Logitech", "Logitech G PRO X TKL RAPID"),
            (0x363D, 0x0001, "Keydous", "Keydous HE Keyboard"),
            (0x3151, 0x4015, "Akko / MonsGeek", "Akko MOD 007 HE"),
        ]
        devices: list[HidDeviceInfo] = []
        handles: dict[bytes, FakeHidHandle] = {}
        for vid, pid, vendor, product in unsupported_boards:
            for iface in range(2):  # Duplicate interfaces must deduplicate to 1 diagnostic each
                path = f"fake://{vid:04x}-{pid:04x}-if{iface}".encode("utf-8")
                devices.append(
                    HidDeviceInfo(
                        path=path,
                        vendor_id=vid,
                        product_id=pid,
                        usage_page=0xFF00 + iface,
                        usage=1,
                        interface_number=iface,
                        manufacturer_string=vendor,
                        product_string=product,
                        serial_number=f"SN-{vid:04x}",
                    )
                )
                handles[path] = FakeHidHandle()

        backend = HidBackend(transport=FakeHidTransport(devices=devices, handles=handles), platform="win32")
        descs = backend.discover()
        self.assertEqual(len(descs), len(unsupported_boards))

        for desc in descs:
            self.assertEqual(desc.status, DeviceStatus.UNSUPPORTED_HARDWARE)
            self.assertEqual(desc.protocol_id, "diagnostic")
            with self.assertRaises(DeviceBackendError) as ctx:
                backend.create_session(desc)
            self.assertEqual(ctx.exception.status, DeviceStatus.UNSUPPORTED_HARDWARE)

        # Ensure zero packets were ever sent (critical for Akko digital-typing safety)
        for handle in handles.values():
            self.assertEqual(handle.written, [])
            self.assertEqual(handle.sent_feature_reports, [])


class TestWootingAdapters(unittest.TestCase):
    def test_wooting_v2_fixture_normal_press_and_release(self) -> None:
        loaded = load_hid_fixture(FIXTURES_DIR / "wooting_v2.jsonl", scenario="normal_press")
        clock = VirtualClock(0.0)
        handle = loaded.build_push_handle()
        backend = HidBackend(
            transport=FakeHidTransport(devices=[loaded.device_info], handles={loaded.device_info.path: handle}),
            clock=clock,
        )
        manager = DeviceManager([backend], clock=clock)
        midi = MockMidiOut(supports_virtual=True)
        cfg = AppConfig(
            bindings=[
                _make_binding(
                    "primary",
                    device_id="hid:31e3:1312:W60HE-FIXTURE-01",
                    protocol_id="wooting_v2",
                    key_id="hid:07:e0",
                    raw_unit="u10",
                )
            ],
            active_binding_id="primary",
        )
        engine = MidiEngine(cfg, midi=midi, device_manager=manager, clock=clock)
        self.assertTrue(engine.connect_midi())
        self.assertTrue(engine.connect_input(start_threads=False))

        for step in loaded.steps:
            clock.set(step.t_ms / 1000.0)
            loaded.feed_step(handle, step)
            manager.step_all_sessions(clock.now())
            engine.tick(clock.now())

        cc_vals = [m.value for m in midi.messages]
        self.assertEqual(cc_vals, [32, 64, 127, 0])
        self.assertEqual(engine.snapshot.cc_value, 0)
        self.assertEqual(engine.snapshot.key_label, "Left Ctrl")

    def test_wooting_v2_chord_iso_media_and_oem_keys(self) -> None:
        loaded = load_hid_fixture(FIXTURES_DIR / "wooting_v2.jsonl", scenario="chord_and_iso")
        clock = VirtualClock(0.0)
        handle = loaded.build_push_handle()
        backend = HidBackend(
            transport=FakeHidTransport(devices=[loaded.device_info], handles={loaded.device_info.path: handle}),
            clock=clock,
        )
        manager = DeviceManager([backend], clock=clock)
        midi = MockMidiOut(supports_virtual=True)
        did = "hid:31e3:1312:W60HE-FIXTURE-01"
        cfg = AppConfig(
            bindings=[
                _make_binding("ansi_bsls", did, "wooting_v2", "hid:07:31", channel=1, cc_number=11, raw_unit="u10"),
                _make_binding("iso_hash", did, "wooting_v2", "hid:07:32", channel=1, cc_number=12, raw_unit="u10"),
                _make_binding("iso_bsls", did, "wooting_v2", "hid:07:64", channel=1, cc_number=13, raw_unit="u10"),
                _make_binding("mute", did, "wooting_v2", "hid:0c:e2", channel=1, cc_number=14, raw_unit="u10"),
                _make_binding("fn", did, "wooting_v2", "vendor:oem:fn", channel=1, cc_number=15, raw_unit="u10"),
            ],
            active_binding_id="iso_bsls",
        )
        engine = MidiEngine(cfg, midi=midi, device_manager=manager, clock=clock)
        self.assertTrue(engine.connect_midi())
        self.assertTrue(engine.connect_input(start_threads=False))

        # Step 0: all 5 pressed simultaneously
        clock.set(loaded.steps[0].t_ms / 1000.0)
        loaded.feed_step(handle, loaded.steps[0])
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())
        snaps = engine.snapshot.binding_snapshots
        self.assertEqual(snaps["ansi_bsls"].cc_value, 64)
        self.assertEqual(snaps["iso_hash"].cc_value, 95)
        self.assertEqual(snaps["iso_bsls"].cc_value, 127)
        self.assertEqual(snaps["mute"].cc_value, 64)
        self.assertEqual(snaps["fn"].cc_value, 127)

        # Step 1: only ISO Backslash stays held; the other 4 release cleanly to 0
        clock.set(loaded.steps[1].t_ms / 1000.0)
        loaded.feed_step(handle, loaded.steps[1])
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())
        self.assertEqual(snaps["ansi_bsls"].cc_value, 0)
        self.assertEqual(snaps["iso_hash"].cc_value, 0)
        self.assertEqual(snaps["mute"].cc_value, 0)
        self.assertEqual(snaps["fn"].cc_value, 0)
        self.assertEqual(snaps["iso_bsls"].cc_value, 127)

        # Step 2: full release
        clock.set(loaded.steps[2].t_ms / 1000.0)
        loaded.feed_step(handle, loaded.steps[2])
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())
        self.assertEqual(snaps["iso_bsls"].cc_value, 0)

    def test_wooting_v2_burst_drain_and_unplug_safe_release(self) -> None:
        loaded = load_hid_fixture(FIXTURES_DIR / "wooting_v2.jsonl", scenario="burst_drain_and_unplug")
        clock = VirtualClock(0.0)
        handle = loaded.build_push_handle()
        backend = HidBackend(
            transport=FakeHidTransport(devices=[loaded.device_info], handles={loaded.device_info.path: handle}),
            clock=clock,
        )
        manager = DeviceManager([backend], clock=clock)
        midi = MockMidiOut(supports_virtual=True)
        cfg = AppConfig(
            bindings=[
                _make_binding("primary", "hid:31e3:1312:W60HE-FIXTURE-01", "wooting_v2", "hid:07:e0", raw_unit="u10")
            ],
            active_binding_id="primary",
        )
        engine = MidiEngine(cfg, midi=midi, device_manager=manager, clock=clock)
        engine.connect_midi()
        engine.connect_input(start_threads=False)

        # Step 0 has 3 queued reports (200, 600, 900); push drain keeps latest (900/1023 -> CC 112)
        clock.set(0.0)
        loaded.feed_step(handle, loaded.steps[0])
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())
        self.assertEqual([m.value for m in midi.messages], [112])

        # Step 1 simulates USB unplug -> DISCONNECTED + safe-release CC 0
        clock.set(0.01)
        loaded.feed_step(handle, loaded.steps[1])
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())
        self.assertEqual(engine.snapshot.device_status, DeviceStatus.DISCONNECTED)
        self.assertEqual(midi.messages[-1].value, 0)

    def test_wooting_v1_fixture_legacy_and_duplicate_scancodes(self) -> None:
        loaded = load_hid_fixture(FIXTURES_DIR / "wooting_v1.jsonl", scenario="normal_press")
        clock = VirtualClock(0.0)
        handle = loaded.build_push_handle()
        backend = HidBackend(
            transport=FakeHidTransport(devices=[loaded.device_info], handles={loaded.device_info.path: handle}),
            clock=clock,
        )
        manager = DeviceManager([backend], clock=clock)
        midi = MockMidiOut(supports_virtual=True)
        did = "hid:03eb:ff01:W1-FIXTURE-01"
        cfg = AppConfig(
            bindings=[
                _make_binding("key_a", did, "wooting_v1", "hid:07:04", channel=1, cc_number=11),
                _make_binding("iso_bsls", did, "wooting_v1", "hid:07:64", channel=1, cc_number=12),
            ],
            active_binding_id="key_a",
        )
        engine = MidiEngine(cfg, midi=midi, device_manager=manager, clock=clock)
        engine.connect_midi()
        engine.connect_input(start_threads=False)

        for step in loaded.steps:
            clock.set(step.t_ms / 1000.0)
            loaded.feed_step(handle, step)
            manager.step_all_sessions(clock.now())
            engine.tick(clock.now())

        cc11 = [m.value for m in midi.messages if m.cc_number == 11]
        cc12 = [m.value for m in midi.messages if m.cc_number == 12]
        # Duplicate A=(64, 128) -> last entry 128 (~64 CC), then 255 (127), then release (0)
        self.assertEqual(cc11, [64, 127, 0])
        self.assertEqual(cc12, [127, 0])


class TestDrunkDeerAdapter(unittest.TestCase):
    def test_drunkdeer_fixture_chord_iso_and_matrix_fallback(self) -> None:
        loaded = load_hid_fixture(FIXTURES_DIR / "drunkdeer_a75.jsonl", scenario="chord_and_iso")
        clock = VirtualClock(0.0)
        handle = loaded.build_handle()
        backend = HidBackend(
            transport=FakeHidTransport(devices=[loaded.device_info], handles={loaded.device_info.path: handle}),
            clock=clock,
        )
        manager = DeviceManager([backend], clock=clock)
        midi = MockMidiOut(supports_virtual=True)
        did = "hid:352d:2383:DD-A75-01"
        cfg = AppConfig(
            bindings=[
                _make_binding("a", did, "drunkdeer", "hid:07:04", channel=1, cc_number=11),
                _make_binding("bsls", did, "drunkdeer", "hid:07:31", channel=1, cc_number=12),
                _make_binding("iso_hash", did, "drunkdeer", "hid:07:32", channel=1, cc_number=13),
                _make_binding("iso_bsls", did, "drunkdeer", "hid:07:64", channel=1, cc_number=14),
                _make_binding("space", did, "drunkdeer", "hid:07:2c", channel=1, cc_number=15),
                _make_binding("extra", did, "drunkdeer", "matrix:130", channel=1, cc_number=16),
            ],
            active_binding_id="a",
        )
        engine = MidiEngine(cfg, midi=midi, device_manager=manager, clock=clock)
        engine.connect_midi()
        engine.connect_input(start_threads=False)

        for idx, step in enumerate(loaded.steps):
            clock.set(step.t_ms / 1000.0)
            manager.step_all_sessions(clock.now())
            engine.tick(clock.now())
            snaps = engine.snapshot.binding_snapshots
            if idx == 1:
                self.assertEqual(snaps["a"].cc_value, 64)
                self.assertEqual(snaps["bsls"].cc_value, 95)
                self.assertEqual(snaps["iso_hash"].cc_value, 127)
                self.assertEqual(snaps["iso_bsls"].cc_value, 127)
                self.assertEqual(snaps["space"].cc_value, 64)
                self.assertEqual(snaps["extra"].cc_value, 32)
            elif idx == 2:
                self.assertEqual(snaps["a"].cc_value, 127)
                self.assertEqual(snaps["space"].cc_value, 0)
                self.assertEqual(snaps["iso_bsls"].cc_value, 0)
            elif idx == 3:
                self.assertEqual(snaps["a"].cc_value, 0)

    def test_drunkdeer_rejects_non_report_id_04_and_keeps_idle_stability(self) -> None:
        # Non-0x04 / 63-byte stripped packets must be rejected rather than mis-decoded
        adapter = DrunkDeerAdapter()
        handle = FakeHidHandle(
            on_write=lambda _pkt: build_drunkdeer_reply_chunks({64: 20}, include_report_id=False)
        )
        res_bad = adapter.poll_once(handle, "hid:352d:2383:DD", watched_keys=None, timestamp=1.0)
        self.assertFalse(res_bad.responded)
        self.assertEqual(res_bad.samples, [])

        # Valid 64-byte Report ID 0x04 chunks decode cleanly with PollResult.responded=True
        ok_handle = FakeHidHandle(
            on_write=lambda _pkt: build_drunkdeer_reply_chunks({64: 20}, include_report_id=True)
        )
        res_ok = adapter.poll_once(ok_handle, "hid:352d:2383:DD", watched_keys=None, timestamp=1.0)
        self.assertTrue(res_ok.responded)
        self.assertEqual(len(res_ok.samples), 1)
        self.assertEqual(res_ok.samples[0].key_id, "hid:07:04")
        self.assertAlmostEqual(res_ok.samples[0].normalized, 0.5, places=4)

        # Idle valid replies (all zeros, watched_keys=None) must NOT trigger BUSY_IN_USE
        dev_info = HidDeviceInfo(
            path=b"fake://dd-idle",
            vendor_id=0x352D,
            product_id=0x2383,
            usage_page=0xFF00,
            usage=1,
            interface_number=1,
            manufacturer_string="DrunkDeer",
            product_string="DrunkDeer A75",
            serial_number="DD-IDLE",
        )
        idle_handle = FakeHidHandle(on_write=lambda _pkt: build_drunkdeer_reply_chunks({}))
        backend = HidBackend(transport=FakeHidTransport(devices=[dev_info], handles={dev_info.path: idle_handle}))
        manager = DeviceManager([backend])
        manager.open_all_ready(start_thread=False)
        for i in range(30):
            manager.step_all_sessions(float(i) * 0.005)
        st, _ = manager.get_device_status("hid:352d:2383:DD-IDLE")
        self.assertEqual(st, DeviceStatus.READY)

    def test_drunkdeer_webhid_busy_triggers_safe_release(self) -> None:
        loaded = load_hid_fixture(FIXTURES_DIR / "drunkdeer_a75.jsonl", scenario="webhid_busy")
        clock = VirtualClock(0.0)
        handle = loaded.build_handle()
        backend = HidBackend(
            transport=FakeHidTransport(devices=[loaded.device_info], handles={loaded.device_info.path: handle}),
            clock=clock,
        )
        manager = DeviceManager([backend], clock=clock)
        midi = MockMidiOut(supports_virtual=True)
        cfg = AppConfig(
            bindings=[_make_binding("a", "hid:352d:2383:DD-A75-01", "drunkdeer", "hid:07:04")],
            active_binding_id="a",
        )
        engine = MidiEngine(cfg, midi=midi, device_manager=manager, clock=clock)
        engine.connect_midi()
        engine.connect_input(start_threads=False)

        for step in loaded.steps:
            clock.set(step.t_ms / 1000.0)
            manager.step_all_sessions(clock.now())
            engine.tick(clock.now())

        self.assertEqual(engine.snapshot.device_status, DeviceStatus.BUSY_IN_USE)
        self.assertIn("antler", engine.snapshot.status_message.lower())
        self.assertEqual(midi.messages[-1].value, 0)


class TestNuPhyAdapter(unittest.TestCase):
    def test_nuphy_air75_fixture_chord_modifiers_and_iso(self) -> None:
        loaded = load_hid_fixture(FIXTURES_DIR / "nuphy_he.jsonl", scenario="chord_and_iso")
        clock = VirtualClock(0.0)
        handle = loaded.build_push_handle()
        backend = HidBackend(
            transport=FakeHidTransport(devices=[loaded.device_info], handles={loaded.device_info.path: handle}),
            clock=clock,
        )
        manager = DeviceManager([backend], clock=clock)
        midi = MockMidiOut(supports_virtual=True)
        did = "hid:19f5:6120:NUPHY-AIR75-01"
        cfg = AppConfig(
            bindings=[
                _make_binding("lctrl", did, "nuphy", "hid:07:e0", channel=1, cc_number=11, raw_unit="norm"),
                _make_binding("iso_bsls", did, "nuphy", "hid:07:64", channel=1, cc_number=12, raw_unit="norm"),
                _make_binding("rshift", did, "nuphy", "hid:07:e5", channel=1, cc_number=13, raw_unit="norm"),
                _make_binding("iso_hash", did, "nuphy", "hid:07:32", channel=1, cc_number=14, raw_unit="norm"),
                _make_binding("bsls", did, "nuphy", "hid:07:31", channel=1, cc_number=15, raw_unit="norm"),
                _make_binding("fn", did, "nuphy", "vendor:oem:fn", channel=1, cc_number=16, raw_unit="norm"),
            ],
            active_binding_id="lctrl",
        )
        engine = MidiEngine(cfg, midi=midi, device_manager=manager, clock=clock)
        engine.connect_midi()
        engine.connect_input(start_threads=False)

        snaps = engine.snapshot.binding_snapshots
        # Step 0: Left Ctrl 50% + ISO Backslash 100%
        clock.set(0.0)
        loaded.feed_step(handle, loaded.steps[0])
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())
        self.assertEqual(snaps["lctrl"].cc_value, 64)
        self.assertEqual(snaps["iso_bsls"].cc_value, 127)

        # Step 1: Additional chord keys arrive without clobbering existing held keys
        clock.set(0.01)
        loaded.feed_step(handle, loaded.steps[1])
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())
        self.assertEqual(snaps["rshift"].cc_value, 95)
        self.assertEqual(snaps["iso_hash"].cc_value, 127)
        self.assertEqual(snaps["bsls"].cc_value, 64)
        self.assertEqual(snaps["fn"].cc_value, 127)
        self.assertEqual(snaps["lctrl"].cc_value, 64)

        # Step 2: Releasing Left Ctrl keeps ISO Backslash held
        clock.set(0.02)
        loaded.feed_step(handle, loaded.steps[2])
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())
        self.assertEqual(snaps["lctrl"].cc_value, 0)
        self.assertEqual(snaps["iso_bsls"].cc_value, 127)

        # Step 3: Release ISO Backslash
        clock.set(0.03)
        loaded.feed_step(handle, loaded.steps[3])
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())
        self.assertEqual(snaps["iso_bsls"].cc_value, 0)

    def test_nuphy_field75_v2_mm_and_legacy_fallback_scaling(self) -> None:
        # Field75 HE V2 (0x6132): 0.01 mm travel / max_travel
        v2 = NuPhyAdapter(product_id=0x6132)
        pkt_v2 = build_nuphy_report(0x0004, travel_u16=160, max_travel_u16=320)
        samples = v2.parse_input_report(pkt_v2, "hid:19f5:6132:NF2", timestamp=1.0)
        self.assertEqual(len(samples), 1)
        self.assertEqual(samples[0].key_id, "hid:07:04")
        self.assertAlmostEqual(samples[0].normalized, 0.5, places=4)
        self.assertAlmostEqual(samples[0].raw_value, 1.6, places=4)
        self.assertEqual(samples[0].raw_unit, "mm")

        # Field75 HE V1 (0x6130): value_u16 / 800
        v1 = NuPhyAdapter(product_id=0x6130)
        pkt_v1 = build_nuphy_report(0x0004, value_u16=400)
        s1 = v1.parse_input_report(pkt_v1, "hid:19f5:6130:NF1", timestamp=1.0)
        self.assertAlmostEqual(s1[0].normalized, 0.5, places=4)

        # Fallback when bytes 4..5 are zero and firmware populates byte 7 (0..200)
        pkt_fb = build_nuphy_report(0x0004, value_u16=0, travel_u16=100)
        s_fb = v1.parse_input_report(pkt_fb, "hid:19f5:6130:NF1", timestamp=2.0)
        self.assertAlmostEqual(s_fb[0].normalized, 0.5, places=4)


class TestKeychronAdapter(unittest.TestCase):
    def test_keychron_stock_v4_polled_warning_noise_floor_and_v3_offset(self) -> None:
        loaded = load_hid_fixture(FIXTURES_DIR / "keychron_he.jsonl", scenario="stock_polled_v4")
        clock = VirtualClock(0.0)
        handle = loaded.build_handle()
        backend = HidBackend(
            transport=FakeHidTransport(devices=[loaded.device_info], handles={loaded.device_info.path: handle}),
            clock=clock,
        )
        manager = DeviceManager([backend], clock=clock)
        midi = MockMidiOut(supports_virtual=True)
        did = "hid:3434:0b11:KC-Q1ISO-01"
        cfg = AppConfig(
            bindings=[_make_binding("iso_bsls", did, "keychron", "hid:07:64")],
            active_binding_id="iso_bsls",
        )
        engine = MidiEngine(cfg, midi=midi, device_manager=manager, clock=clock)
        self.assertTrue(engine.connect_midi())
        self.assertTrue(engine.connect_input(start_threads=False))

        # Stock firmware keeps POLLING_STOCK_WARNING
        self.assertEqual(engine.snapshot.device_status, DeviceStatus.POLLING_STOCK_WARNING)
        self.assertIn("analogsense", engine.snapshot.status_message.lower())

        # Step 0 was consumed by initialize() handshake (0xA9:0x01); replay steps 1..4
        for step in loaded.steps[1:]:
            clock.set(step.t_ms / 1000.0)
            manager.step_all_sessions(clock.now())
            engine.tick(clock.now())

        # Verify watched-key polling queried ONLY row 4 col 1 (ISO Backslash on Q1 HE ISO)
        travel_writes = [w for w in handle.written if w[1] == 0xA9 and w[2] == 0x30]
        self.assertEqual(len(travel_writes), 4)
        for w in travel_writes:
            self.assertEqual((w[3], w[4]), (4, 1))

        # Noise floor (< 5 -> 0), then ~50% (64), 100% (127), release (0)
        self.assertEqual([m.value for m in midi.messages], [0, 64, 127, 0])

        # Also verify legacy am_version < 4 reads travel from byte offset 3
        v3_adapter = KeychronAdapter(vendor_id=0x3434, product_id=0x0B10)
        replies = [
            build_keychron_version_reply(am_version=3, custom_firmware=False),
            build_keychron_single_reply(travel=235, am_version=3),
        ]
        v3_handle = FakeHidHandle(on_write=lambda _pkt: [replies.pop(0)] if replies else [])
        v3_adapter.initialize(v3_handle)
        self.assertEqual(v3_adapter.am_version, 3)
        self.assertFalse(v3_adapter.has_custom_firmware)
        res = v3_adapter.poll_once(v3_handle, "hid:3434:0b10:V3", watched_keys={"hid:07:04"}, timestamp=1.0)
        self.assertTrue(res.responded)
        self.assertEqual(len(res.samples), 1)
        self.assertAlmostEqual(res.samples[0].normalized, 1.0, places=4)

    def test_keychron_custom_analogsense_firmware_upgrades_to_ready_and_push_parse(self) -> None:
        loaded = load_hid_fixture(FIXTURES_DIR / "keychron_he.jsonl", scenario="custom_analogsense_fw")
        clock = VirtualClock(0.0)
        handle = loaded.build_handle()
        backend = HidBackend(
            transport=FakeHidTransport(devices=[loaded.device_info], handles={loaded.device_info.path: handle}),
            clock=clock,
        )
        manager = DeviceManager([backend], clock=clock)
        midi = MockMidiOut(supports_virtual=True)
        did = "hid:3434:0b11:KC-Q1ISO-01"
        cfg = AppConfig(
            bindings=[
                _make_binding("a", did, "keychron", "hid:07:04", channel=1, cc_number=11),
                _make_binding("iso_hash", did, "keychron", "hid:07:32", channel=1, cc_number=12),
                _make_binding("iso_bsls", did, "keychron", "hid:07:64", channel=1, cc_number=13),
                _make_binding("space", did, "keychron", "hid:07:2c", channel=1, cc_number=14),
            ],
            active_binding_id="iso_bsls",
        )
        engine = MidiEngine(cfg, midi=midi, device_manager=manager, clock=clock)
        self.assertTrue(engine.connect_midi())
        self.assertTrue(engine.connect_input(start_threads=False))

        # Custom AnalogSense firmware (byte[31] == 0x45) seamlessly clears POLLING_STOCK_WARNING -> READY!
        st, msg = manager.get_device_status(did)
        self.assertEqual(st, DeviceStatus.READY)
        self.assertEqual(msg, "")
        self.assertEqual(engine.snapshot.device_status, DeviceStatus.READY)

        snaps = engine.snapshot.binding_snapshots
        # Replay full-matrix steps 1..3
        for idx, step in enumerate(loaded.steps[1:]):
            clock.set(step.t_ms / 1000.0)
            manager.step_all_sessions(clock.now())
            engine.tick(clock.now())
            if idx == 0:
                self.assertEqual(snaps["a"].cc_value, 64)
                self.assertEqual(snaps["iso_hash"].cc_value, 127)
                self.assertEqual(snaps["iso_bsls"].cc_value, 127)
                self.assertEqual(snaps["space"].cc_value, 127)
            elif idx == 1:
                self.assertEqual(snaps["a"].cc_value, 0)
                self.assertEqual(snaps["iso_hash"].cc_value, 0)
                self.assertEqual(snaps["space"].cc_value, 0)
                self.assertEqual(snaps["iso_bsls"].cc_value, 127)
            elif idx == 2:
                self.assertEqual(snaps["iso_bsls"].cc_value, 0)

        # Also verify polled full-matrix AnalogSense custom firmware on Lemokey P1 HE ISO
        lemokey = KeychronAdapter(vendor_id=0x362D, product_id=0x0611)
        lemokey_replies = [
            [build_keychron_version_reply(am_version=4, custom_firmware=True)],
            build_keychron_full_replies({61: 235, 57: 118}),
        ]
        lemokey_handle = FakeHidHandle(
            on_write=lambda _pkt: lemokey_replies.pop(0) if lemokey_replies else []
        )
        lemokey.initialize(lemokey_handle)
        self.assertTrue(lemokey.has_custom_firmware)
        res_lp1 = lemokey.poll_once(lemokey_handle, "hid:362d:0611:LP1", watched_keys=None, timestamp=1.0)
        self.assertTrue(res_lp1.responded)
        by_kid = {s.key_id: s for s in res_lp1.samples}
        self.assertAlmostEqual(by_kid["hid:07:64"].normalized, 1.0, places=4)
        self.assertAlmostEqual(by_kid["hid:07:32"].normalized, 118 / 235.0, places=4)

    def test_keychron_webhid_busy_triggers_safe_release(self) -> None:
        loaded = load_hid_fixture(FIXTURES_DIR / "keychron_he.jsonl", scenario="webhid_busy")
        clock = VirtualClock(0.0)
        handle = loaded.build_handle()
        backend = HidBackend(
            transport=FakeHidTransport(devices=[loaded.device_info], handles={loaded.device_info.path: handle}),
            clock=clock,
        )
        manager = DeviceManager([backend], clock=clock)
        midi = MockMidiOut(supports_virtual=True)
        cfg = AppConfig(
            bindings=[_make_binding("a", "hid:3434:0b11:KC-Q1ISO-01", "keychron", "hid:07:04")],
            active_binding_id="a",
        )
        engine = MidiEngine(cfg, midi=midi, device_manager=manager, clock=clock)
        engine.connect_midi()
        engine.connect_input(start_threads=False)

        for step in loaded.steps[1:]:
            clock.set(step.t_ms / 1000.0)
            manager.step_all_sessions(clock.now())
            engine.tick(clock.now())

        self.assertEqual(engine.snapshot.device_status, DeviceStatus.BUSY_IN_USE)
        self.assertIn("keychron launcher", engine.snapshot.status_message.lower())
        self.assertEqual(midi.messages[-1].value, 0)


class TestMadlionsAdapter(unittest.TestCase):
    def test_madlions_fixture_multi_chunk_chord_and_busy(self) -> None:
        loaded = load_hid_fixture(FIXTURES_DIR / "madlions_he.jsonl", scenario="chord_two_chunks")
        clock = VirtualClock(0.0)
        handle = loaded.build_handle()
        backend = HidBackend(
            transport=FakeHidTransport(devices=[loaded.device_info], handles={loaded.device_info.path: handle}),
            clock=clock,
        )
        manager = DeviceManager([backend], clock=clock)
        midi = MockMidiOut(supports_virtual=True)
        did = "hid:373b:1058:MAD68-01"
        cfg = AppConfig(
            bindings=[
                _make_binding("a", did, "madlions", "hid:07:04", channel=1, cc_number=11, raw_unit="mm"),
                _make_binding("space", did, "madlions", "hid:07:2c", channel=1, cc_number=12, raw_unit="mm"),
            ],
            active_binding_id="a",
        )
        engine = MidiEngine(cfg, midi=midi, device_manager=manager, clock=clock)
        engine.connect_midi()
        engine.connect_input(start_threads=False)

        # Each poll_once writes 2 chunks (offset 28 for A, offset 64 for Space)
        snaps = engine.snapshot.binding_snapshots
        for idx, t_ms in enumerate((0.0, 10.0, 20.0)):
            clock.set(t_ms / 1000.0)
            manager.step_all_sessions(clock.now())
            engine.tick(clock.now())
            if idx == 1:
                self.assertEqual(snaps["a"].cc_value, 64)
                self.assertAlmostEqual(snaps["a"].raw_value, 1.75, places=3)
                self.assertEqual(snaps["a"].raw_unit, "mm")
                self.assertEqual(snaps["space"].cc_value, 127)
            elif idx == 2:
                self.assertEqual(snaps["a"].cc_value, 127)
                self.assertEqual(snaps["space"].cc_value, 0)

        # Verify watched-key optimization only requested chunk offsets 28 and 64
        polled_offsets = [w[7] for w in handle.written]
        self.assertEqual(set(polled_offsets), {28, 64})

        # WebHID busy scenario
        busy_loaded = load_hid_fixture(FIXTURES_DIR / "madlions_he.jsonl", scenario="webhid_busy")
        busy_clock = VirtualClock(0.0)
        busy_handle = busy_loaded.build_handle()
        busy_backend = HidBackend(
            transport=FakeHidTransport(
                devices=[busy_loaded.device_info],
                handles={busy_loaded.device_info.path: busy_handle},
            ),
            clock=busy_clock,
        )
        busy_manager = DeviceManager([busy_backend], clock=busy_clock)
        busy_midi = MockMidiOut(supports_virtual=True)
        busy_cfg = AppConfig(
            bindings=[_make_binding("a", did, "madlions", "hid:07:04", raw_unit="mm")],
            active_binding_id="a",
        )
        busy_engine = MidiEngine(busy_cfg, midi=busy_midi, device_manager=busy_manager, clock=busy_clock)
        busy_engine.connect_midi()
        busy_engine.connect_input(start_threads=False)
        for step in busy_loaded.steps:
            busy_clock.set(step.t_ms / 1000.0)
            busy_manager.step_all_sessions(busy_clock.now())
            busy_engine.tick(busy_clock.now())
        self.assertEqual(busy_engine.snapshot.device_status, DeviceStatus.BUSY_IN_USE)
        self.assertEqual(busy_midi.messages[-1].value, 0)

    def test_madlions_unknown_pid_graceful_matrix_fallback(self) -> None:
        unknown_mad = HidDeviceInfo(
            path=b"fake://mad-new-variant",
            vendor_id=0x373B,
            product_id=0x10FF,  # Future / unmapped variant
            usage_page=0xFF60,
            usage=0x61,
            interface_number=1,
            manufacturer_string="Madlions",
            product_string="Madlions NANO68 Pro",
            serial_number="MAD-NEW-1",
        )
        handle = FakeHidHandle(
            on_write=lambda pkt: [
                build_madlions_reply_packet(
                    [0, 350, 0, 0] if pkt[7] == 4 else [0, 0, 0, 0],
                    offset=pkt[7],
                )
            ]
        )
        backend = HidBackend(transport=FakeHidTransport(devices=[unknown_mad], handles={unknown_mad.path: handle}))
        descs = backend.discover()
        self.assertEqual(len(descs), 1)
        self.assertEqual(descs[0].protocol_id, "madlions")

        manager = DeviceManager([backend])
        engine = MidiEngine(AppConfig(), midi=MockMidiOut(supports_virtual=True), device_manager=manager)
        engine.connect_input(start_threads=False)
        self.assertTrue(engine.begin_learn_capture(auto_lock_delta=0.35, start_threads=False))
        # Step chunks 0 (indices 0..3) and 4 (indices 4..7 -> index 5 pressed!)
        manager.step_all_sessions(0.01)
        manager.step_all_sessions(0.02)
        self.assertTrue(engine.is_learn_locked())
        ok, _ = engine.finish_learn_capture()
        self.assertTrue(ok)
        self.assertEqual(engine.config.active_binding.source.key_id, "matrix:5")
        self.assertEqual(engine.config.active_binding.source.key_label, "Matrix Key 5")


class TestRazerHidAdapter(unittest.TestCase):
    def test_razer_v2_and_v3_fixtures_windows_with_synapse(self) -> None:
        # Huntsman V2 Analog (Report ID 7, 2-byte entries)
        loaded = load_hid_fixture(FIXTURES_DIR / "razer_huntsman.jsonl", scenario="v2_chord_and_iso")
        clock = VirtualClock(0.0)
        handle = loaded.build_push_handle()
        razer_adapter = RazerHidAdapter(synapse_detector=lambda: True)
        backend = HidBackend(
            transport=FakeHidTransport(devices=[loaded.device_info], handles={loaded.device_info.path: handle}),
            adapters=[razer_adapter],
            clock=clock,
            platform="win32",
        )
        manager = DeviceManager([backend], clock=clock)
        midi = MockMidiOut(supports_virtual=True)
        did = "hid:1532:0266:RAZER-HV2-01"
        cfg = AppConfig(
            bindings=[
                _make_binding("a", did, "razer_hid", "hid:07:04", channel=1, cc_number=11),
                _make_binding("bsls", did, "razer_hid", "hid:07:31", channel=1, cc_number=12),
                _make_binding("iso_bsls", did, "razer_hid", "hid:07:64", channel=1, cc_number=13),
                _make_binding("lctrl", did, "razer_hid", "hid:07:e0", channel=1, cc_number=14),
            ],
            active_binding_id="lctrl",
        )
        engine = MidiEngine(cfg, midi=midi, device_manager=manager, clock=clock)
        self.assertTrue(engine.connect_midi())
        self.assertTrue(engine.connect_input(start_threads=False))
        self.assertEqual(engine.snapshot.device_status, DeviceStatus.READY)

        snaps = engine.snapshot.binding_snapshots
        # Step 0 has non-analog Report ID 1 (ignored) + Report ID 7 chord
        clock.set(0.0)
        loaded.feed_step(handle, loaded.steps[0])
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())
        self.assertEqual(snaps["a"].cc_value, 64)
        self.assertEqual(snaps["bsls"].cc_value, 100)
        self.assertEqual(snaps["iso_bsls"].cc_value, 127)
        self.assertEqual(snaps["lctrl"].cc_value, 127)

        # Step 1: only Left Ctrl remains pressed
        clock.set(0.01)
        loaded.feed_step(handle, loaded.steps[1])
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())
        self.assertEqual(snaps["a"].cc_value, 0)
        self.assertEqual(snaps["bsls"].cc_value, 0)
        self.assertEqual(snaps["iso_bsls"].cc_value, 0)
        self.assertEqual(snaps["lctrl"].cc_value, 127)

        # Step 2: full release
        clock.set(0.02)
        loaded.feed_step(handle, loaded.steps[2])
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())
        self.assertEqual(snaps["lctrl"].cc_value, 0)

        # Huntsman V3 Pro (0x02A6, Report ID 11, 3-byte entries)
        v3_loaded = load_hid_fixture(FIXTURES_DIR / "razer_huntsman.jsonl", scenario="v3_pro_chord")
        v3_info = replace(
            v3_loaded.device_info,
            path=b"fake://razer-hv3",
            product_id=0x02A6,
            product_string="Razer Huntsman V3 Pro",
            serial_number="RAZER-HV3-01",
        )
        v3_handle = v3_loaded.build_push_handle()
        v3_backend = HidBackend(
            transport=FakeHidTransport(devices=[v3_info], handles={v3_info.path: v3_handle}),
            adapters=[RazerHidAdapter(synapse_detector=lambda: True)],
            platform="win32",
        )
        v3_manager = DeviceManager([v3_backend])
        v3_manager.open_all_ready(start_thread=False)
        v3_loaded.feed_step(v3_handle, v3_loaded.steps[0])
        v3_manager.step_all_sessions(0.0)
        self.assertAlmostEqual(
            v3_manager.get_sample("hid:1532:02a6:RAZER-HV3-01", "hid:07:e0").normalized,  # type: ignore[union-attr]
            128 / 255.0,
            places=4,
        )
        self.assertAlmostEqual(
            v3_manager.get_sample("hid:1532:02a6:RAZER-HV3-01", "hid:07:64").normalized,  # type: ignore[union-attr]
            1.0,
            places=4,
        )
        v3_loaded.feed_step(v3_handle, v3_loaded.steps[1])
        v3_manager.step_all_sessions(0.01)
        self.assertAlmostEqual(
            v3_manager.get_sample("hid:1532:02a6:RAZER-HV3-01", "hid:07:64").normalized,  # type: ignore[union-attr]
            0.0,
            places=4,
        )

    def test_razer_synapse_absent_silent_recovery_and_non_windows_unsupported(self) -> None:
        razer_info = HidDeviceInfo(
            path=b"fake://razer-v2",
            vendor_id=0x1532,
            product_id=0x0266,
            usage_page=0x0001,
            usage=0x0000,
            interface_number=1,
            manufacturer_string="Razer",
            product_string="Razer Huntsman V2 Analog",
            serial_number="RZ-TEST",
        )

        # 1) Windows with Synapse explicitly absent -> NEEDS_VENDOR_SOFTWARE on discover
        win_no_synapse = HidBackend(
            transport=FakeHidTransport(devices=[razer_info]),
            adapters=[RazerHidAdapter(synapse_detector=lambda: False)],
            platform="win32",
        )
        descs_no_syn = win_no_synapse.discover()
        self.assertEqual(len(descs_no_syn), 1)
        self.assertEqual(descs_no_syn[0].status, DeviceStatus.NEEDS_VENDOR_SOFTWARE)
        self.assertIn("synapse", descs_no_syn[0].status_message.lower())

        # 2) Windows with unknown Synapse state -> empty idle reads must NOT trigger warning,
        #    non-analog packets (e.g. Report ID 1) trigger NEEDS_VENDOR_SOFTWARE,
        #    and incoming Report ID 7 auto-recovers to READY!
        handle = FakeHidHandle()
        win_unknown = HidBackend(
            transport=FakeHidTransport(devices=[razer_info], handles={razer_info.path: handle}),
            adapters=[RazerHidAdapter(synapse_detector=lambda: None, silent_read_limit=5)],
            platform="win32",
        )
        manager = DeviceManager([win_unknown])
        manager.open_all_ready(start_thread=False)
        for i in range(10):
            manager.step_all_sessions(float(i) * 0.01)
        st_idle, _ = manager.get_device_status("hid:1532:0266:RZ-TEST")
        self.assertEqual(st_idle, DeviceStatus.READY)

        # Non-analog Report ID 1 packets increment the non-analog counter -> NEEDS_VENDOR_SOFTWARE
        for i in range(5):
            handle.push_input_report(bytes([0x01, 0x00, 0x04, 0x00, 0x00, 0x00, 0x00, 0x00]))
            manager.step_all_sessions(0.10 + float(i) * 0.01)
        st, msg = manager.get_device_status("hid:1532:0266:RZ-TEST")
        self.assertEqual(st, DeviceStatus.NEEDS_VENDOR_SOFTWARE)
        self.assertIn("synapse", msg.lower())

        handle.push_input_report(build_razer_v2_report([(0x3A, 200)]))
        manager.step_all_sessions(0.20)
        st_rec, _ = manager.get_device_status("hid:1532:0266:RZ-TEST")
        self.assertEqual(st_rec, DeviceStatus.READY)

        # 3) Non-Windows (Linux & macOS) -> UNSUPPORTED_HARDWARE diagnostic descriptor
        for plat in ("linux", "darwin"):
            non_win = HidBackend(
                transport=FakeHidTransport(devices=[razer_info]),
                platform=plat,
            )
            descs = non_win.discover()
            self.assertEqual(len(descs), 1)
            self.assertEqual(descs[0].status, DeviceStatus.UNSUPPORTED_HARDWARE)
            self.assertEqual(descs[0].protocol_id, "diagnostic")
            self.assertIn("synapse", descs[0].status_message.lower())


class TestCrossVendorScaleNormalizedLearn(unittest.TestCase):
    def test_smart_bind_normalizes_scales_across_all_tiers_and_units(self) -> None:
        clock = VirtualClock(0.0)

        sayo_info = HidDeviceInfo(
            path=b"fake://sayo-sb",
            vendor_id=0x8089,
            product_id=0x0009,
            usage_page=0xFF11,
            usage=1,
            interface_number=2,
            manufacturer_string="SayoDevice",
            product_string="SayoDevice O3C",
            serial_number="SAYO-SB",
        )
        wooting_info = HidDeviceInfo(
            path=b"fake://wooting-sb",
            vendor_id=0x31E3,
            product_id=0x1312,
            usage_page=0xFF53,
            usage=1,
            interface_number=2,
            manufacturer_string="Wooting",
            product_string="Wooting 60HE+",
            serial_number="W60-SB",
        )
        drunkdeer_info = HidDeviceInfo(
            path=b"fake://dd-sb",
            vendor_id=0x352D,
            product_id=0x2383,
            usage_page=0xFF00,
            usage=1,
            interface_number=1,
            manufacturer_string="DrunkDeer",
            product_string="DrunkDeer A75",
            serial_number="DD-SB",
        )

        # SayoDevice has 4 um noise flicker (raw delta 4.0 >> normalized delta 0.001!)
        sayo_um = [0]
        sayo_handle = FakeHidHandle(
            on_write=lambda pkt: [build_sayo_v2_reply_packet(pkt[7], travel_um=sayo_um[0], max_travel_um=3950)]
        )
        wooting_handle = FakeHidHandle()
        dd_values: dict[int, int] = {}
        dd_handle = FakeHidHandle(on_write=lambda _pkt: build_drunkdeer_reply_chunks(dd_values))

        hid_backend = HidBackend(
            transport=FakeHidTransport(
                devices=[sayo_info, wooting_info, drunkdeer_info],
                handles={
                    sayo_info.path: sayo_handle,
                    wooting_info.path: wooting_handle,
                    drunkdeer_info.path: dd_handle,
                },
            ),
            clock=clock,
            platform="win32",
        )
        gp_poller = FakeGamepadPoller(
            xinput={0: {"lt": 0.0, "rt": 0.0, "lx": 0.5, "ly": 0.5, "rx": 0.5, "ry": 0.5}}
        )
        gp_backend = GamepadWinBackend(poller=gp_poller, clock=clock)

        manager = DeviceManager([hid_backend, gp_backend], clock=clock)
        midi = MockMidiOut(supports_virtual=True)
        cfg = AppConfig()
        engine = MidiEngine(cfg, midi=midi, device_manager=manager, clock=clock)
        engine.connect_midi()
        engine.connect_input(start_threads=False)

        # First bind: Wooting ISO Backslash pressed to 60% while Sayo flickers 4 um and sticks sit at 0.5
        self.assertTrue(engine.begin_learn_capture(auto_lock_delta=0.35, start_threads=False))
        manager.step_all_sessions(clock.now())  # Baselines
        self.assertFalse(engine.is_learn_locked())

        clock.advance(0.01)
        sayo_um[0] = 4
        wooting_handle.push_input_report(build_wooting_v2_report([(0x64, 614)]))  # ~60%
        manager.step_all_sessions(clock.now())
        self.assertTrue(engine.is_learn_locked())
        ok, msg = engine.finish_learn_capture()
        self.assertTrue(ok, msg)
        self.assertEqual(cfg.active_binding.source.protocol_id, "wooting_v2")
        self.assertEqual(cfg.active_binding.source.key_id, "hid:07:64")
        self.assertEqual(cfg.active_binding.source.key_label, "ISO Backslash")
        self.assertFalse(cfg.active_binding.source.use_custom_range)

        # Second bind: DrunkDeer Space pressed to 50% (20/40) beats idle Sayo/Gamepad/Wooting
        self.assertTrue(engine.begin_learn_capture(auto_lock_delta=0.35, start_threads=False))
        clock.advance(0.01)
        manager.step_all_sessions(clock.now())
        clock.advance(0.01)
        dd_values[111] = 20  # Space = row 5 col 6 = 111
        manager.step_all_sessions(clock.now())
        self.assertTrue(engine.is_learn_locked())
        ok2, msg2 = engine.finish_learn_capture()
        self.assertTrue(ok2, msg2)
        self.assertEqual(cfg.active_binding.source.protocol_id, "drunkdeer")
        self.assertEqual(cfg.active_binding.source.key_id, "hid:07:2c")
        self.assertEqual(cfg.active_binding.source.key_label, "Space")


if __name__ == "__main__":
    unittest.main()
