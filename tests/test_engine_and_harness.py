"""Hardware-free replay & integration tests for SayoV2, Gamepad, DeviceManager, and MidiEngine."""

from __future__ import annotations

from pathlib import Path
import unittest

from he2midi.core.config import AppConfig, BindingConfig, DeviceBindingRef, DspConfig, MidiTargetConfig
from he2midi.core.engine import MidiEngine
from he2midi.core.inputs.base import (
    AnalogSample,
    DeviceStatus,
    InputDeviceDescriptor,
    TransportMode,
)
from he2midi.core.inputs.gamepad_win import GamepadWinBackend
from he2midi.core.inputs.hid_backend import HidBackend
from he2midi.core.inputs.hid_protocols.base import HidProtocolAdapter, build_stable_hid_device_id
from he2midi.core.inputs.hid_protocols.sayo_v2 import SayoV2Adapter
from he2midi.core.inputs.hid_transport import HidDeviceInfo
from he2midi.core.inputs.manager import DeviceManager

try:
    from tests.fakes import FakeHidHandle, FakeHidTransport, MockMidiOut
    from tests.hid_fixture_harness import FakeGamepadPoller, VirtualClock, load_hid_fixture
    from tests.protocol_builders import build_sayo_v2_reply_packet
except ImportError:  # pragma: no cover
    from fakes import FakeHidHandle, FakeHidTransport, MockMidiOut  # type: ignore[no-redef]
    from hid_fixture_harness import FakeGamepadPoller, VirtualClock, load_hid_fixture  # type: ignore[no-redef]
    from protocol_builders import build_sayo_v2_reply_packet  # type: ignore[no-redef]

SAYO_FIXTURE_PATH = Path(__file__).parent / "fixtures" / "hid" / "sayo_o3c.jsonl"


def _make_clean_dsp(**overrides) -> DspConfig:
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


class _DummyPushAdapter(HidProtocolAdapter):
    """Minimal push-mode adapter for verifying PUSH-drain & baseline=0.0 Smart Bind."""

    protocol_id = "dummy_push"
    vendor_name = "DummyPush"
    transport_mode = TransportMode.PUSH

    def match(self, info: HidDeviceInfo) -> InputDeviceDescriptor | None:
        if info.vendor_id != 0x31E3:
            return None
        return InputDeviceDescriptor(
            backend="hid",
            protocol_id=self.protocol_id,
            device_id=build_stable_hid_device_id(info),
            os_path=info.path,
            vendor_id=info.vendor_id,
            product_id=info.product_id,
            vendor_name=self.vendor_name,
            product_name=info.product_string or "Dummy Push KB",
            transport_mode=TransportMode.PUSH,
            status=DeviceStatus.READY,
            is_precalibrated=True,
            raw_unit="u8",
        )

    def initialize(self, handle) -> None:
        handle.set_nonblocking(True)

    def parse_input_report(
        self,
        report: bytes,
        device_id: str,
        timestamp: float,
    ) -> list[AnalogSample]:
        if len(report) < 2:
            return []
        usage = report[0]
        val = report[1]
        return [
            AnalogSample(
                device_id=device_id,
                key_id=f"hid:07:{usage:02x}",
                normalized=val / 255.0,
                raw_value=float(val),
                raw_unit="u8",
                timestamp=timestamp,
            )
        ]


class TestSayoV2Adapter(unittest.TestCase):
    def test_parses_firmware_max_travel_and_fallback(self) -> None:
        adapter = SayoV2Adapter()

        # Custom 3400 um switch reported in field[9]
        pkt_custom = build_sayo_v2_reply_packet(key_index=1, travel_um=1700, max_travel_um=3400)
        sample = adapter.parse_reply_packet(pkt_custom, device_id="hid:8089:0009:SN1", timestamp=1.0)
        self.assertIsNotNone(sample)
        assert sample is not None
        self.assertEqual(sample.key_id, "vendor:sayo:1")
        self.assertAlmostEqual(sample.normalized, 0.5, places=4)
        self.assertAlmostEqual(sample.raw_value, 1700.0)
        self.assertEqual(sample.raw_unit, "um")

        # Fallback to 3950 um if field[9] is 0
        pkt_zero_max = build_sayo_v2_reply_packet(key_index=0, travel_um=3950, max_travel_um=0)
        sample2 = adapter.parse_reply_packet(pkt_zero_max, device_id="hid:8089:0009:SN1", timestamp=2.0)
        self.assertIsNotNone(sample2)
        assert sample2 is not None
        self.assertAlmostEqual(sample2.normalized, 1.0, places=4)

        # Heartbeat 0xFF packet is ignored
        self.assertIsNone(adapter.parse_reply_packet(bytes([0xFF] * 64), "hid:8089:0009:SN1", 3.0))

    def test_multiple_sayo_devices_discovered_with_unique_ids(self) -> None:
        # Two SayoDevices WITHOUT serial numbers on the same interface number must get distinct IDs
        d1 = HidDeviceInfo(
            path=b"fake://sayo-a",
            vendor_id=0x8089,
            product_id=0x0009,
            usage_page=0xFF11,
            usage=1,
            interface_number=2,
            manufacturer_string="SayoDevice",
            product_string="SayoDevice O3C",
            serial_number="",
        )
        d2 = HidDeviceInfo(
            path=b"fake://sayo-b",
            vendor_id=0x8089,
            product_id=0x0009,
            usage_page=0xFF11,
            usage=1,
            interface_number=2,
            manufacturer_string="SayoDevice",
            product_string="SayoDevice O3C",
            serial_number="",
        )
        backend = HidBackend(transport=FakeHidTransport(devices=[d1, d2]))
        descs = backend.discover()
        self.assertEqual(len(descs), 2)
        self.assertNotEqual(descs[0].device_id, descs[1].device_id)
        self.assertEqual(descs[0].os_path, b"fake://sayo-a")
        self.assertEqual(descs[1].os_path, b"fake://sayo-b")

    def test_watched_keys_restricts_polled_packets(self) -> None:
        adapter = SayoV2Adapter(num_keys=3)
        handle = FakeHidHandle(
            on_write=lambda pkt: [build_sayo_v2_reply_packet(pkt[7], travel_um=1975, max_travel_um=3950)]
        )
        result = adapter.poll_once(handle, "hid:8089:0009:SN1", watched_keys={"vendor:sayo:2"}, timestamp=1.0)
        self.assertTrue(result.responded)
        self.assertEqual(len(handle.written), 1)
        self.assertEqual(handle.written[0][7], 2)
        self.assertEqual(len(result.samples), 1)
        self.assertEqual(result.samples[0].key_id, "vendor:sayo:2")


class TestSayoFixtureReplayIntegration(unittest.TestCase):
    def _build_fixture_engine(
        self,
        scenario: str,
        dsp_cfg: DspConfig | None = None,
    ) -> tuple[MidiEngine, DeviceManager, MockMidiOut, VirtualClock, tuple]:
        loaded = load_hid_fixture(SAYO_FIXTURE_PATH, scenario=scenario)
        clock = VirtualClock(0.0)
        handle = loaded.build_handle()
        transport = FakeHidTransport(
            devices=[loaded.device_info],
            handles={loaded.device_info.path: handle},
        )
        hid_backend = HidBackend(transport=transport, clock=clock)
        manager = DeviceManager([hid_backend], clock=clock)
        midi = MockMidiOut(supports_virtual=True)

        cfg = AppConfig(
            bindings=[
                BindingConfig(
                    id="primary",
                    name="Expression",
                    enabled=True,
                    source=DeviceBindingRef(
                        backend="hid",
                        protocol_id="sayo_v2",
                        device_id="hid:8089:0009:SAYO-FIXTURE-01",
                        key_id="vendor:sayo:0",
                        key_label="Sayo Key 1",
                        raw_unit="um",
                        use_custom_range=False,
                    ),
                    dsp=dsp_cfg or _make_clean_dsp(),
                    midi=MidiTargetConfig(channel=1, cc_number=11),
                )
            ],
            active_binding_id="primary",
        )
        engine = MidiEngine(cfg, midi=midi, device_manager=manager, clock=clock)
        self.assertTrue(engine.connect_midi())
        self.assertTrue(engine.connect_input(start_threads=False))
        return engine, manager, midi, clock, loaded.steps

    def test_replay_normal_press(self) -> None:
        engine, manager, midi, clock, steps = self._build_fixture_engine("normal_press")
        for step in steps:
            clock.set(step.t_ms / 1000.0)
            manager.step_all_sessions(clock.now())
            engine.tick(clock.now())

        values = [m.value for m in midi.messages]
        self.assertEqual(values[0], 0)
        self.assertIn(64, values)
        self.assertIn(127, values)
        self.assertEqual(values[-1], 0)
        self.assertEqual(engine.snapshot.cc_value, 0)
        self.assertTrue(engine.snapshot.input_connected)

    def test_replay_heartbeat_0xff_noise(self) -> None:
        engine, manager, midi, clock, steps = self._build_fixture_engine("heartbeat_noise")
        for step in steps:
            clock.set(step.t_ms / 1000.0)
            manager.step_all_sessions(clock.now())
            engine.tick(clock.now())

        values = [m.value for m in midi.messages]
        self.assertEqual(values, [0, 64, 127, 0])
        self.assertEqual(engine.snapshot.device_status, DeviceStatus.READY)

    def test_replay_unplug_mid_press_emits_safe_release(self) -> None:
        dsp = _make_clean_dsp(gate_enabled=True, gate_cc=12, gate_threshold=0.05, gate_holdoff_ms=250.0)
        engine, manager, midi, clock, steps = self._build_fixture_engine("unplug_mid_press", dsp_cfg=dsp)

        for step in steps:
            clock.set(step.t_ms / 1000.0)
            manager.step_all_sessions(clock.now())
            engine.tick(clock.now())

        self.assertEqual(engine.snapshot.device_status, DeviceStatus.DISCONNECTED)
        self.assertFalse(engine.snapshot.input_connected)
        self.assertEqual(engine.snapshot.cc_value, 0)
        self.assertEqual(engine.snapshot.gate_value, 0)

        cc11_vals = [m.value for m in midi.messages if m.cc_number == 11]
        gate_vals = [m.value for m in midi.messages if m.cc_number == 12]
        # Reached ~85% (108), then immediately released to 0 on unplug
        self.assertGreater(max(cc11_vals), 100)
        self.assertEqual(cc11_vals[-1], 0)
        self.assertEqual(gate_vals[0], 127)
        self.assertEqual(gate_vals[-1], 0)

    def test_replay_webhid_busy_timeout_and_safe_release(self) -> None:
        engine, manager, midi, clock, steps = self._build_fixture_engine("webhid_busy")

        for step in steps:
            clock.set(step.t_ms / 1000.0)
            manager.step_all_sessions(clock.now())
            engine.tick(clock.now())

        self.assertEqual(engine.snapshot.device_status, DeviceStatus.BUSY_IN_USE)
        self.assertIn("sayodevice.com", engine.snapshot.status_message.lower())
        self.assertFalse(engine.snapshot.input_connected)
        self.assertEqual(engine.snapshot.cc_value, 0)
        self.assertEqual(midi.messages[-1].value, 0)

    def test_replay_sleep_resume_jump_recovers_cleanly(self) -> None:
        dsp = _make_clean_dsp(smoothing_ms=20.0, release_damping_ms=200.0)
        engine, manager, midi, clock, steps = self._build_fixture_engine("sleep_resume", dsp_cfg=dsp)

        for step in steps:
            clock.set(step.t_ms / 1000.0)
            manager.step_all_sessions(clock.now())
            engine.tick(clock.now())

        self.assertEqual(engine.snapshot.resume_recovery_count, 1)
        # On wake at t=5020ms, switch was released to 0 -> reset_smoothing snapped EMA immediately to 0!
        values = [m.value for m in midi.messages]
        self.assertIn(0, values)
        # Final step at t=5030ms pressed to 50% (1975/3950)
        self.assertGreater(engine.snapshot.normalized_travel, 0.45)


class TestConcurrentMultiDeviceAndLearnCapture(unittest.TestCase):
    def test_concurrent_sayo_and_gamepad_multi_binding(self) -> None:
        clock = VirtualClock(0.0)

        # SayoDevice on HID Tier 1
        sayo_info = HidDeviceInfo(
            path=b"fake://sayo-multi",
            vendor_id=0x8089,
            product_id=0x0009,
            usage_page=0xFF11,
            usage=1,
            interface_number=2,
            manufacturer_string="SayoDevice",
            product_string="SayoDevice O3C",
            serial_number="SAYO-M1",
        )
        sayo_travel = [0]
        sayo_handle = FakeHidHandle(
            on_write=lambda pkt: [build_sayo_v2_reply_packet(pkt[7], travel_um=sayo_travel[0], max_travel_um=3950)]
        )
        hid_backend = HidBackend(
            transport=FakeHidTransport(devices=[sayo_info], handles={sayo_info.path: sayo_handle}),
            clock=clock,
        )

        # XInput Controller on Gamepad Tier 3
        gp_poller = FakeGamepadPoller(
            xinput={0: {"lt": 0.0, "rt": 0.0, "lx": 0.5, "ly": 0.5, "rx": 0.5, "ry": 0.5}}
        )
        gp_backend = GamepadWinBackend(poller=gp_poller, clock=clock)

        manager = DeviceManager([hid_backend, gp_backend], clock=clock)
        midi = MockMidiOut(supports_virtual=True)

        cfg = AppConfig(
            bindings=[
                BindingConfig(
                    id="b_sayo",
                    name="Wah",
                    enabled=True,
                    source=DeviceBindingRef(
                        backend="hid",
                        protocol_id="sayo_v2",
                        device_id="hid:8089:0009:SAYO-M1",
                        key_id="vendor:sayo:0",
                        key_label="Sayo Key 1",
                        raw_unit="um",
                    ),
                    dsp=_make_clean_dsp(),
                    midi=MidiTargetConfig(channel=1, cc_number=11),
                ),
                BindingConfig(
                    id="b_gp",
                    name="Mod Wheel",
                    enabled=True,
                    source=DeviceBindingRef(
                        backend="gamepad_win",
                        protocol_id="xinput",
                        device_id="gamepad:xinput:0",
                        key_id="gamepad:xinput:0:lt",
                        key_label="XInput 1 · LT",
                        raw_unit="axis",
                    ),
                    dsp=_make_clean_dsp(),
                    midi=MidiTargetConfig(channel=2, cc_number=1),
                ),
            ],
            active_binding_id="b_sayo",
        )

        engine = MidiEngine(cfg, midi=midi, device_manager=manager, clock=clock)
        self.assertTrue(engine.connect_midi())
        self.assertTrue(engine.connect_input(start_threads=False))

        # Tick 1: both at rest
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())

        # Tick 2: Sayo pressed 100%, Gamepad LT pressed 50%
        clock.advance(0.01)
        sayo_travel[0] = 3950
        gp_poller.xinput[0]["lt"] = 0.5
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())

        ch1_cc11 = [m.value for m in midi.messages if m.channel == 1 and m.cc_number == 11]
        ch2_cc1 = [m.value for m in midi.messages if m.channel == 2 and m.cc_number == 1]
        self.assertEqual(ch1_cc11, [0, 127])
        self.assertEqual(ch2_cc1, [0, 64])
        self.assertEqual(engine.snapshot.binding_snapshots["b_sayo"].cc_value, 127)
        self.assertEqual(engine.snapshot.binding_snapshots["b_gp"].cc_value, 64)

        # Unplug Gamepad while Sayo stays connected -> only Gamepad releases to 0
        clock.advance(0.01)
        gp_poller.xinput.pop(0)
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())

        ch2_cc1_after = [m.value for m in midi.messages if m.channel == 2 and m.cc_number == 1]
        self.assertEqual(ch2_cc1_after[-1], 0)
        self.assertEqual(engine.snapshot.binding_snapshots["b_sayo"].cc_value, 127)

    def test_lock_free_learn_capture_is_scale_invariant_and_ignores_idle_sticks(self) -> None:
        clock = VirtualClock(0.0)

        # SayoDevice has tiny 2 um sensor flicker (old engine would compare 2.0 > 0.5 and pick Sayo!)
        sayo_info = HidDeviceInfo(
            path=b"fake://sayo-flicker",
            vendor_id=0x8089,
            product_id=0x0009,
            usage_page=0xFF11,
            usage=1,
            interface_number=2,
            manufacturer_string="SayoDevice",
            product_string="SayoDevice O3C",
            serial_number="SAYO-FLICKER",
        )
        sayo_um = [0]
        sayo_handle = FakeHidHandle(
            on_write=lambda pkt: [build_sayo_v2_reply_packet(pkt[7], travel_um=sayo_um[0], max_travel_um=3950)]
        )
        hid_backend = HidBackend(
            transport=FakeHidTransport(devices=[sayo_info], handles={sayo_info.path: sayo_handle}),
            clock=clock,
        )

        # Gamepad has idle thumbsticks sitting at 0.5 and LT pressed to 0.60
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

        self.assertTrue(engine.begin_learn_capture(auto_lock_delta=0.35, start_threads=False))

        # Baseline sample: sticks sit at 0.5, Sayo at 0 um
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())
        self.assertFalse(engine.is_learn_locked())
        self.assertEqual(len(midi.messages), 0)  # MIDI muted during LEARN_CAPTURE

        # Sayo flickers by 2 um, Gamepad LT presses to 0.60
        clock.advance(0.01)
        sayo_um[0] = 2
        gp_poller.xinput[0]["lt"] = 0.60
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())

        self.assertTrue(engine.is_learn_locked())
        ok, msg = engine.finish_learn_capture()
        self.assertTrue(ok, msg)
        self.assertEqual(cfg.active_binding.source.key_id, "gamepad:xinput:0:lt")
        self.assertEqual(cfg.active_binding.source.key_label, "XInput 1 · LT")
        self.assertEqual(len(midi.messages), 0)  # Still zero leaked MIDI during capture

    def test_push_keyboard_learn_capture_uses_zero_baseline(self) -> None:
        clock = VirtualClock(0.0)
        kb_info = HidDeviceInfo(
            path=b"fake://wooting",
            vendor_id=0x31E3,
            product_id=0x1312,
            usage_page=0xFF53,
            usage=1,
            interface_number=2,
            manufacturer_string="Wooting",
            product_string="Wooting 60HE",
            serial_number="W60-01",
        )
        # Push keyboard only emits packets once pressed (starts at 0x40 ~ 0.25, peaks at 0xC0 ~ 0.75)
        handle = FakeHidHandle(read_queue=[bytes([0xE0, 0x40]), bytes([0xE0, 0xC0])])
        hid_backend = HidBackend(
            transport=FakeHidTransport(devices=[kb_info], handles={kb_info.path: handle}),
            adapters=[_DummyPushAdapter()],
            clock=clock,
        )
        manager = DeviceManager([hid_backend], clock=clock)
        engine = MidiEngine(AppConfig(), midi=MockMidiOut(supports_virtual=True), device_manager=manager, clock=clock)
        engine.connect_input(start_threads=False)

        self.assertTrue(engine.begin_learn_capture(auto_lock_delta=0.35, start_threads=False))
        manager.step_all_sessions(clock.now())

        self.assertTrue(engine.is_learn_locked())
        ok, msg = engine.finish_learn_capture()
        self.assertTrue(ok, msg)
        self.assertEqual(engine.config.active_binding.source.key_id, "hid:07:e0")
        self.assertEqual(engine.config.active_binding.source.key_label, "Left Ctrl")
        self.assertFalse(engine.config.active_binding.source.use_custom_range)
        self.assertIn("Left Ctrl", msg)

    def test_detect_and_calibrate_concurrent_with_running_engine_thread(self) -> None:
        """Verify lock-free LEARN_CAPTURE runs safely while MidiEngine._run_loop is live."""
        sayo_info = HidDeviceInfo(
            path=b"fake://sayo-threaded",
            vendor_id=0x8089,
            product_id=0x0009,
            usage_page=0xFF11,
            usage=1,
            interface_number=2,
            manufacturer_string="SayoDevice",
            product_string="SayoDevice O3C",
            serial_number="SAYO-THR",
        )
        poll_count = [0]

        def _on_write(pkt: bytes) -> list[bytes]:
            key_idx = pkt[7]
            poll_count[0] += 1
            # Key 2 ramps up after initial resting baseline polls
            um = 3200 if (key_idx == 2 and poll_count[0] > 6) else 0
            return [build_sayo_v2_reply_packet(key_idx, travel_um=um, max_travel_um=3950)]

        handle = FakeHidHandle(on_write=_on_write)
        hid_backend = HidBackend(
            transport=FakeHidTransport(devices=[sayo_info], handles={sayo_info.path: handle})
        )
        manager = DeviceManager([hid_backend])
        midi = MockMidiOut(supports_virtual=True)
        cfg = AppConfig()
        engine = MidiEngine(cfg, midi=midi, device_manager=manager)
        engine.connect_midi()
        engine.connect_input(start_threads=True)
        engine.start()
        try:
            ok, msg = engine.detect_and_calibrate(duration_sec=0.5, auto_lock_delta=0.35)
            self.assertTrue(ok, msg)
            self.assertEqual(cfg.active_binding.source.key_id, "vendor:sayo:2")
            self.assertEqual(cfg.active_binding.source.key_label, "Sayo Key 3")
        finally:
            engine.stop()

    def test_directinput_joystick_and_webhid_busy_recovery(self) -> None:
        clock = VirtualClock(0.0)
        gp_poller = FakeGamepadPoller(
            dinput={0: {"x": 0.25, "y": 0.5, "z": 0.0, "r": 0.0, "u": 0.0, "v": 0.0}}
        )
        gp_backend = GamepadWinBackend(poller=gp_poller, clock=clock)
        descs = gp_backend.discover()
        self.assertEqual(len(descs), 1)
        self.assertEqual(descs[0].protocol_id, "dinput")
        self.assertFalse(descs[0].is_precalibrated)

        # Verify SayoDevice recovers from BUSY_IN_USE once replies resume
        sayo_info = HidDeviceInfo(
            path=b"fake://sayo-recover",
            vendor_id=0x8089,
            product_id=0x0009,
            usage_page=0xFF11,
            usage=1,
            interface_number=2,
            manufacturer_string="SayoDevice",
            product_string="SayoDevice O3C",
            serial_number="SAYO-REC",
        )
        replies_enabled = [False]
        handle = FakeHidHandle(
            on_write=lambda pkt: (
                [build_sayo_v2_reply_packet(pkt[7], travel_um=1975, max_travel_um=3950)]
                if replies_enabled[0]
                else []
            )
        )
        hid_backend = HidBackend(
            transport=FakeHidTransport(devices=[sayo_info], handles={sayo_info.path: handle}),
            clock=clock,
        )
        manager = DeviceManager([hid_backend, gp_backend], clock=clock)
        manager.open_all_ready(start_thread=False)

        # 20 empty polls trigger BUSY_IN_USE
        for _ in range(20):
            clock.advance(0.005)
            manager.step_all_sessions(clock.now())
        st, _ = manager.get_device_status("hid:8089:0009:SAYO-REC")
        self.assertEqual(st, DeviceStatus.BUSY_IN_USE)

        # Replies resume -> status recovers to READY and dinput axis emits canonical key_id
        replies_enabled[0] = True
        clock.advance(0.005)
        manager.step_all_sessions(clock.now())
        st2, _ = manager.get_device_status("hid:8089:0009:SAYO-REC")
        self.assertEqual(st2, DeviceStatus.READY)
        dinput_sample = manager.get_sample("gamepad:dinput:0", "gamepad:dinput:0:x")
        self.assertIsNotNone(dinput_sample)
        assert dinput_sample is not None
        self.assertAlmostEqual(dinput_sample.normalized, 0.25, places=4)


if __name__ == "__main__":
    unittest.main()
