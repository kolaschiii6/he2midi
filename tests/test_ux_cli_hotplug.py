"""Unit and integration tests for Milestone 2.4: Smart Bind UX, Diagnostics CLI, Capture Round-Trip & Hotplug."""

from __future__ import annotations

import io
import json
from pathlib import Path
import sys
import tempfile
import unittest

from he2midi import __version__
from he2midi.cli import (
    _format_meter_lines,
    _parse_args,
    _render_hud,
    run_capture_command,
    run_devices_command,
    run_diagnose_command,
)
from he2midi.core.config import AppConfig, BindingConfig, DeviceBindingRef, DspConfig, MidiTargetConfig
from he2midi.core.diagnostics import (
    build_diagnostic_banner,
    capture_hid_jsonl,
    format_device_key_summary,
    format_tier_badge,
    format_travel_readout,
    parse_usb_hex_id,
    select_primary_diagnostic,
)
from he2midi.core.engine import SMART_BIND_AUTO_LOCK_DELTA, EngineSnapshot, MidiEngine
from he2midi.core.inputs.base import DeviceStatus, InputDeviceDescriptor, TransportMode
from he2midi.core.inputs.hardware_db import KEYCHRON_CUSTOM_FW_URL
from he2midi.core.inputs.hid_backend import HidBackend
from he2midi.core.inputs.hid_transport import HidDeviceInfo
from he2midi.core.inputs.manager import DeviceManager
from he2midi.gui.tray import (
    DBT_DEVICEARRIVAL,
    DBT_DEVICEREMOVECOMPLETE,
    DBT_DEVNODES_CHANGED,
    PBT_APMRESUMEAUTOMATIC,
    PBT_APMRESUMESUSPEND,
    WM_DEVICECHANGE,
    WM_POWERBROADCAST,
    classify_win32_system_event,
)

try:
    from tests.fakes import FakeHidHandle, FakeHidTransport, MockMidiOut
    from tests.hid_fixture_harness import VirtualClock, load_hid_fixture
    from tests.protocol_builders import build_wooting_v2_report
except ImportError:  # pragma: no cover
    from fakes import FakeHidHandle, FakeHidTransport, MockMidiOut  # type: ignore[no-redef]
    from hid_fixture_harness import VirtualClock, load_hid_fixture  # type: ignore[no-redef]
    from protocol_builders import build_wooting_v2_report  # type: ignore[no-redef]


def _make_wooting_v2_info(
    path: bytes = b"\\\\?\\hid#vid_31e3&pid_1312#7&secretguid",
    serial: str = "SECRET-SN-99999",
) -> HidDeviceInfo:
    return HidDeviceInfo(
        path=path,
        vendor_id=0x31E3,
        product_id=0x1312,
        usage_page=0xFF53,
        usage=1,
        interface_number=2,
        manufacturer_string="Wooting",
        product_string="Wooting 60HE+",
        serial_number=serial,
    )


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


class TestHeadlessFormattingAndBanners(unittest.TestCase):
    def test_travel_readout_shows_microns_only_for_um_unit(self) -> None:
        self.assertEqual(format_travel_readout(0.5, 1975.0, "um"), "50% (1975 µm)")
        self.assertEqual(format_travel_readout(0.5, 1975.0, "um", ascii_only=True), "50% (1975 um)")
        self.assertEqual(format_travel_readout(0.0, 0.0, "um", ascii_only=True, fixed_width=True), "  0% (   0 um)")
        self.assertEqual(format_travel_readout(0.5, 1975.0, "um", ascii_only=True, fixed_width=True), " 50% (1975 um)")
        self.assertEqual(format_travel_readout(1.0, 4000.0, "um", ascii_only=True, fixed_width=True), "100% (4000 um)")
        self.assertEqual(format_travel_readout(0.5, 512.0, "u10"), "50%")
        self.assertEqual(format_travel_readout(0.0, 0.0, "u10", ascii_only=True, fixed_width=True), "  0%")
        self.assertEqual(format_travel_readout(1.0, 1023.0, "u10", ascii_only=True, fixed_width=True), "100%")
        self.assertEqual(format_travel_readout(1.0, 1.0, "norm"), "100%")
        self.assertEqual(format_travel_readout(0.25, 0.25, "axis"), "25%")
        self.assertEqual(format_travel_readout(1.4, 9999.0, "norm"), "100%")
        self.assertEqual(format_travel_readout(-0.2, 0.0, "norm"), "0%")

    def test_tier_badge_and_device_key_summary(self) -> None:
        self.assertEqual(
            format_tier_badge("hid", "wooting_v2", transport_mode=TransportMode.PUSH),
            "Tier 1 · Wooting v2 (Push)",
        )
        self.assertEqual(
            format_tier_badge("hid", "keychron", transport_mode="polled", ascii_only=True),
            "Tier 1 | Keychron (Polled)",
        )
        self.assertEqual(format_tier_badge("gamepad_win", "xinput"), "Tier 3 · XInput")

        src = DeviceBindingRef(
            device_name="Wooting 60HE+",
            key_id="hid:07:e0",
            key_label="Left Ctrl",
            raw_unit="u10",
            use_custom_range=False,
        )
        self.assertEqual(
            format_device_key_summary(
                connected=True,
                device_name="Wooting 60HE+",
                key_label="Left Ctrl",
                source=src,
                status=DeviceStatus.READY,
            ),
            "Wooting 60HE+ · Left Ctrl",
        )

        # Custom range suffix appears only when use_custom_range=True
        src_cal = DeviceBindingRef(
            device_name="SayoDevice O3C",
            key_id="vendor:sayo:0",
            key_label="Sayo Key 1",
            raw_unit="um",
            raw_min=200.0,
            raw_max=3400.0,
            use_custom_range=True,
        )
        self.assertEqual(
            format_device_key_summary(
                connected=True,
                device_name="SayoDevice O3C",
                key_label="Sayo Key 1",
                source=src_cal,
                status=DeviceStatus.READY,
            ),
            "SayoDevice O3C · Sayo Key 1 (cal 200–3400 µm)",
        )

    def test_cli_two_bar_meter_unit_aware_curve_separated_and_jitter_free(self) -> None:
        cfg_wooting = AppConfig(
            bindings=[
                BindingConfig(
                    source=DeviceBindingRef(
                        backend="hid",
                        protocol_id="wooting_v2",
                        device_name="Wooting 60HE+",
                        key_id="hid:07:e0",
                        key_label="Left Ctrl",
                        raw_unit="u10",
                    ),
                    dsp=DspConfig(curve="exp"),
                    midi=MidiTargetConfig(channel=1, cc_number=11),
                )
            ]
        )
        # 50% real physical travel, but exp curve outputs CC 32 (~25%)
        snap_wooting = EngineSnapshot(
            raw_value=512.0,
            raw_unit="u10",
            normalized_travel=0.5,
            cc_value=32,
            input_connected=True,
            input_backend="wooting_v2",
            device_name="Wooting 60HE+",
            key_label="Left Ctrl",
        )
        lines = _format_meter_lines(snap_wooting, cfg_wooting, max_width=100)
        self.assertEqual(len(lines), 3)
        header, travel_line, cc_line = lines
        self.assertIn("Wooting 60HE+ | Left Ctrl", header)
        self.assertIn("(exp)", header)
        self.assertIn("50%", travel_line)
        self.assertNotIn("um", travel_line)
        self.assertIn("MIDI CC #11 (Ch 1)", cc_line)
        self.assertIn(" 32", cc_line)
        for ln in lines:
            self.assertLessEqual(len(ln), 100)

        # Two-bar separation: Travel bar reflects real 50% depth while CC bar reflects curved 32/127 (~25%)
        trv_bar = travel_line[travel_line.index("[") + 1 : travel_line.index("]")]
        cc_bar = cc_line[cc_line.index("[") + 1 : cc_line.index("]")]
        self.assertEqual(len(trv_bar), len(cc_bar))
        self.assertEqual(travel_line.index("["), cc_line.index("["))
        self.assertEqual(trv_bar.count("#"), 15)  # 50% of 30
        self.assertEqual(cc_bar.count("#"), 8)    # round(32/127 * 30)

        # SayoDevice with raw_unit="um": changing um digits (0 -> 45 -> 450 -> 1975 -> 4000) never moves the bars
        bar_positions: list[tuple[int, int, int, int]] = []
        for norm, raw_um, cc_val in [
            (0.0, 0.0, 0),
            (0.01, 45.0, 1),
            (0.11, 450.0, 10),
            (0.50, 1975.0, 32),
            (1.0, 4000.0, 127),
        ]:
            snap_sayo = EngineSnapshot(
                raw_value=raw_um,
                raw_unit="um",
                normalized_travel=norm,
                cc_value=cc_val,
                input_connected=True,
                input_backend="sayo_v2",
                device_name="SayoDevice O3C",
                key_label="Sayo Key 1",
            )
            sayo_lines = _format_meter_lines(snap_sayo, cfg_wooting, max_width=100)
            self.assertEqual(len(sayo_lines), 3)
            t_ln, c_ln = sayo_lines[1], sayo_lines[2]
            bar_positions.append((t_ln.index("["), t_ln.index("]"), c_ln.index("["), c_ln.index("]")))
            if raw_um == 1975.0:
                self.assertIn(" 50% (1975 um)", t_ln)
        self.assertEqual(len(set(bar_positions)), 1)

        # Narrow widths clamp cleanly across all 3 lines
        for width in (45, 30):
            narrow_lines = _format_meter_lines(snap_wooting, cfg_wooting, max_width=width)
            self.assertEqual(len(narrow_lines), 3)
            for ln in narrow_lines:
                self.assertLessEqual(len(ln), width)

    def test_cli_render_hud_moves_cursor_up_by_meter_line_count(self) -> None:
        buf = io.StringIO()
        orig_stdout = sys.stdout
        try:
            sys.stdout = buf
            _render_hud(["H", "T", "C"], "ready", 80, initialized=False)
            first = buf.getvalue()
            self.assertNotIn("\x1b[3A", first)
            buf.seek(0)
            buf.truncate(0)
            _render_hud(["H", "T", "C"], "ok", 80, initialized=True)
            redraw = buf.getvalue()
            self.assertIn("\r\x1b[3A", redraw)
        finally:
            sys.stdout = orig_stdout

    def test_diagnostic_banners_for_all_actionable_statuses(self) -> None:
        self.assertIsNone(build_diagnostic_banner(DeviceStatus.READY, ""))
        self.assertIsNone(build_diagnostic_banner(DeviceStatus.DISCONNECTED, ""))

        busy = build_diagnostic_banner(DeviceStatus.BUSY_IN_USE, "Close sayodevice.com tab.")
        assert busy is not None
        self.assertEqual(busy.severity, "warning")
        self.assertTrue(busy.can_reconnect)
        self.assertEqual(busy.action_label, "Reconnect")

        razer = build_diagnostic_banner(
            DeviceStatus.NEEDS_VENDOR_SOFTWARE,
            "",
            device_name="Razer Huntsman V3 Pro",
            vendor_id=0x1532,
            product_id=0x02A6,
            platform="win32",
        )
        assert razer is not None
        self.assertIn("Synapse", razer.message)
        self.assertTrue(razer.can_reconnect)

        keychron = build_diagnostic_banner(
            DeviceStatus.POLLING_STOCK_WARNING,
            "",
            device_name="Keychron Q1 HE",
            vendor_id=0x3434,
            product_id=0x0B10,
        )
        assert keychron is not None
        self.assertEqual(keychron.severity, "info")
        self.assertEqual(keychron.action_url, KEYCHRON_CUSTOM_FW_URL)
        self.assertEqual(keychron.action_label, "Custom Firmware")

        unsupported = build_diagnostic_banner(
            DeviceStatus.UNSUPPORTED_HARDWARE,
            "Apex Pro does not expose analog HID.",
            device_name="Apex Pro",
        )
        assert unsupported is not None
        self.assertEqual(unsupported.severity, "error")
        self.assertFalse(unsupported.can_reconnect)

    def test_select_primary_diagnostic_suppresses_unrelated_unsupported_when_connected(self) -> None:
        wooting_desc = InputDeviceDescriptor(
            backend="hid",
            protocol_id="wooting_v2",
            device_id="hid:31e3:1312:W1",
            os_path=b"fake://w1",
            vendor_id=0x31E3,
            product_id=0x1312,
            vendor_name="Wooting",
            product_name="Wooting 60HE+",
            transport_mode=TransportMode.PUSH,
            status=DeviceStatus.READY,
        )
        apex_desc = InputDeviceDescriptor(
            backend="hid",
            protocol_id="diagnostic",
            device_id="hid:1038:1610:if0",
            os_path=b"fake://apex",
            vendor_id=0x1038,
            product_id=0x1610,
            vendor_name="SteelSeries",
            product_name="Apex Pro",
            transport_mode=TransportMode.PUSH,
            status=DeviceStatus.UNSUPPORTED_HARDWARE,
            status_message="Apex Pro unsupported.",
        )
        statuses = {
            wooting_desc.device_id: (DeviceStatus.READY, ""),
            apex_desc.device_id: (DeviceStatus.UNSUPPORTED_HARDWARE, "Apex Pro unsupported."),
        }

        # When Wooting is connected, don't nag about an unrelated SteelSeries board
        self.assertIsNone(
            select_primary_diagnostic(
                [wooting_desc, apex_desc],
                statuses,
                active_device_id=wooting_desc.device_id,
                active_connected=True,
            )
        )
        # When no healthy device is connected, surface the unsupported hardware banner
        banner = select_primary_diagnostic([apex_desc], statuses, active_connected=False)
        assert banner is not None
        self.assertEqual(banner.status, DeviceStatus.UNSUPPORTED_HARDWARE)

    def test_win32_system_event_classification(self) -> None:
        self.assertEqual(classify_win32_system_event(WM_DEVICECHANGE, DBT_DEVICEARRIVAL), "device_change")
        self.assertEqual(classify_win32_system_event(WM_DEVICECHANGE, DBT_DEVICEREMOVECOMPLETE), "device_change")
        self.assertEqual(classify_win32_system_event(WM_DEVICECHANGE, DBT_DEVNODES_CHANGED), "device_change")
        self.assertEqual(classify_win32_system_event(WM_POWERBROADCAST, PBT_APMRESUMEAUTOMATIC), "power_resume")
        self.assertEqual(classify_win32_system_event(WM_POWERBROADCAST, PBT_APMRESUMESUSPEND), "power_resume")
        self.assertIsNone(classify_win32_system_event(WM_POWERBROADCAST, 0x0004))  # PBT_APMSUSPEND
        self.assertIsNone(classify_win32_system_event(0x0001, 0))


class TestEngineSmartBindAndHotplugReconnect(unittest.TestCase):
    def test_smart_bind_preview_auto_lock_and_separate_calibrate_range(self) -> None:
        clock = VirtualClock(0.0)
        info = _make_wooting_v2_info(path=b"fake://w-bind", serial="W-BIND")
        handle = FakeHidHandle()
        transport = FakeHidTransport(devices=[info], handles={info.path: handle})
        manager = DeviceManager([HidBackend(transport=transport, clock=clock)], clock=clock)
        midi = MockMidiOut(supports_virtual=True)
        cfg = AppConfig()
        engine = MidiEngine(cfg, midi=midi, device_manager=manager, clock=clock)
        engine.connect_midi()
        engine.connect_input(start_threads=False)

        # Smart Bind: below 0.35 shows live preview without locking
        self.assertTrue(
            engine.begin_learn_capture(auto_lock_delta=SMART_BIND_AUTO_LOCK_DELTA, start_threads=False)
        )
        handle.push_input_report(build_wooting_v2_report([(0x00E0, 200)]))  # ~19.5%
        manager.step_all_sessions(clock.now())
        self.assertFalse(engine.is_learn_locked())
        preview = engine.get_learn_preview()
        self.assertIsNotNone(preview)
        assert preview is not None
        self.assertEqual(preview[0], "Wooting 60HE+")
        self.assertEqual(preview[1], "Left Ctrl")
        self.assertAlmostEqual(preview[2], 200 / 1023.0, places=3)

        # Cross 0.35 -> immediate lock!
        handle.push_input_report(build_wooting_v2_report([(0x00E0, 400)]))  # ~39.1%
        manager.step_all_sessions(clock.now())
        self.assertTrue(engine.is_learn_locked())

        ok, msg = engine.finish_learn_capture()
        self.assertTrue(ok, msg)
        self.assertEqual(msg, "Bound Wooting 60HE+ · Left Ctrl")
        self.assertFalse(cfg.active_binding.source.use_custom_range)
        self.assertEqual(engine.snapshot.input_tier, 1)
        self.assertEqual(engine.snapshot.transport_mode, "push")

        # Separate optional Calibrate Range sets force_custom_range=True for partial-travel mapping
        self.assertTrue(engine.begin_learn_capture(auto_lock_delta=None, start_threads=False))
        handle.push_input_report(build_wooting_v2_report([(0x00E0, 512)]))
        manager.step_all_sessions(clock.now())
        ok2, msg2 = engine.finish_learn_capture(force_custom_range=True)
        self.assertTrue(ok2, msg2)
        self.assertTrue(cfg.active_binding.source.use_custom_range)
        self.assertIn("Calibrated", msg2)

    def test_hotplug_unplug_and_debounced_reconnect_plus_power_resume(self) -> None:
        clock = VirtualClock(0.0)
        info1 = _make_wooting_v2_info(path=b"fake://w-port1", serial="W-HOTPLUG")
        handle1 = FakeHidHandle()
        transport = FakeHidTransport(devices=[info1], handles={info1.path: handle1})
        manager = DeviceManager([HidBackend(transport=transport, clock=clock)], clock=clock)
        midi = MockMidiOut(supports_virtual=True)

        cfg = AppConfig(
            bindings=[
                BindingConfig(
                    id="primary",
                    enabled=True,
                    source=DeviceBindingRef(
                        backend="hid",
                        protocol_id="wooting_v2",
                        device_id="hid:31e3:1312:W-HOTPLUG",
                        key_id="hid:07:e0",
                        key_label="Left Ctrl",
                        raw_unit="u10",
                    ),
                    dsp=_make_clean_dsp(),
                    midi=MidiTargetConfig(channel=1, cc_number=11),
                )
            ]
        )
        engine = MidiEngine(cfg, midi=midi, device_manager=manager, clock=clock)
        self.assertTrue(engine.connect_midi())
        self.assertTrue(engine.connect_input(start_threads=False))

        # Press to 100%, then unplug -> safe release to 0
        handle1.push_input_report(build_wooting_v2_report([(0x00E0, 1023)]))
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())
        self.assertEqual(engine.snapshot.cc_value, 127)

        clock.advance(0.01)
        handle1.push_input_report(OSError("USB removed"))
        transport.devices.clear()
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())
        self.assertFalse(engine.snapshot.input_connected)
        self.assertEqual(engine.snapshot.device_status, DeviceStatus.DISCONNECTED)
        self.assertEqual(midi.messages[-1].value, 0)

        # Replug device on a NEW OS path and fire WM_DEVICECHANGE signal
        info2 = _make_wooting_v2_info(path=b"fake://w-port2", serial="W-HOTPLUG")
        handle2 = FakeHidHandle()
        transport.devices.append(info2)
        transport.handles[info2.path] = handle2
        engine.notify_device_change(debounce_sec=0.25)

        # Before debounce expires -> does not reconnect yet
        clock.advance(0.10)
        self.assertFalse(engine.process_pending_hotplug(clock.now(), start_threads=False))
        self.assertFalse(engine.snapshot.input_connected)

        # After debounce expires -> reconnects seamlessly and emits CC again!
        clock.advance(0.20)
        self.assertTrue(engine.process_pending_hotplug(clock.now(), start_threads=False))
        self.assertTrue(engine.snapshot.input_connected)
        self.assertEqual(engine.snapshot.device_status, DeviceStatus.READY)

        handle2.push_input_report(build_wooting_v2_report([(0x00E0, 512)]))
        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())
        self.assertEqual(engine.snapshot.cc_value, 64)

        # Power resume increments recovery count and refreshes smoothly
        engine.notify_power_resume()
        self.assertTrue(engine.process_pending_hotplug(clock.now(), start_threads=False))
        self.assertEqual(engine.snapshot.resume_recovery_count, 1)


class TestCliSubcommandsAndCaptureRoundTrip(unittest.TestCase):
    def test_cli_arg_parsing_and_hex_ids(self) -> None:
        self.assertEqual(parse_usb_hex_id("0x31e3"), 0x31E3)
        self.assertEqual(parse_usb_hex_id("31e3"), 0x31E3)
        self.assertEqual(parse_usb_hex_id("8089"), 0x8089)
        self.assertEqual(parse_usb_hex_id("0xFF53"), 0xFF53)
        with self.assertRaises(ValueError):
            parse_usb_hex_id("")
        with self.assertRaises(ValueError):
            parse_usb_hex_id("10000")

        args_default = _parse_args([])
        self.assertIsNone(args_default.command)
        self.assertFalse(args_default.reset_config)

        args_reset = _parse_args(["--reset-config"])
        self.assertIsNone(args_reset.command)
        self.assertTrue(args_reset.reset_config)

        args_dev = _parse_args(["devices", "--json"])
        self.assertEqual(args_dev.command, "devices")
        self.assertTrue(args_dev.as_json)

        args_diag = _parse_args(["diagnose", "--json"])
        self.assertEqual(args_diag.command, "diagnose")
        self.assertTrue(args_diag.as_json)

        args_cap = _parse_args(
            [
                "capture",
                "--vid",
                "0x31e3",
                "--pid",
                "1312",
                "--usage-page",
                "ff53",
                "--interface",
                "2",
                "--duration",
                "3.5",
                "--max-packets",
                "200",
                "--out",
                "wooting_dump.jsonl",
            ]
        )
        self.assertEqual(args_cap.command, "capture")
        self.assertEqual(args_cap.vid, 0x31E3)
        self.assertEqual(args_cap.pid, 0x1312)
        self.assertEqual(args_cap.usage_page, 0xFF53)
        self.assertEqual(args_cap.interface_number, 2)
        self.assertAlmostEqual(args_cap.duration, 3.5)
        self.assertEqual(args_cap.max_packets, 200)
        self.assertEqual(args_cap.out, Path("wooting_dump.jsonl"))

    def test_devices_and_diagnose_commands_text_and_json(self) -> None:
        wooting = _make_wooting_v2_info()
        apex = HidDeviceInfo(
            path=b"fake://apex",
            vendor_id=0x1038,
            product_id=0x1610,
            usage_page=0xFF00,
            usage=1,
            interface_number=1,
            manufacturer_string="SteelSeries",
            product_string="Apex Pro",
            serial_number="APEX-SECRET",
        )
        transport = FakeHidTransport(devices=[wooting, apex])
        manager = DeviceManager([HidBackend(transport=transport)])
        midi = MockMidiOut(supports_virtual=True)

        # devices --json
        buf_json = io.StringIO()
        rc = run_devices_command(as_json=True, device_manager=manager, stream=buf_json)
        self.assertEqual(rc, 0)
        parsed = json.loads(buf_json.getvalue())
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]["protocol_id"], "wooting_v2")
        self.assertEqual(parsed[0]["status"], "ready")
        self.assertEqual(parsed[1]["status"], "unsupported")

        # devices text
        buf_txt = io.StringIO()
        rc_txt = run_devices_command(as_json=False, device_manager=manager, stream=buf_txt)
        self.assertEqual(rc_txt, 0)
        self.assertIn(f"he2midi v{__version__}", buf_txt.getvalue())
        self.assertIn("Wooting 60HE+", buf_txt.getvalue())
        self.assertIn("Apex Pro", buf_txt.getvalue())

        # diagnose --json
        buf_diag = io.StringIO()
        rc_diag = run_diagnose_command(
            as_json=True,
            device_manager=manager,
            midi=midi,
            hid_transport=transport,
            stream=buf_diag,
        )
        self.assertEqual(rc_diag, 0)
        diag = json.loads(buf_diag.getvalue())
        self.assertEqual(diag["version"], __version__)
        self.assertTrue(diag["hid"]["ok"])
        self.assertEqual(diag["hid"]["total_interfaces"], 2)
        self.assertEqual(len(diag["hid"]["vendor_interfaces"]), 2)
        self.assertIn("wooting_v2", diag["registered_hid_protocols"])
        # Raw serial numbers must not appear in vendor_interfaces
        self.assertNotIn("SECRET-SN-99999", json.dumps(diag["hid"]))

        # diagnose text
        buf_diag_txt = io.StringIO()
        self.assertEqual(
            run_diagnose_command(
                as_json=False,
                device_manager=manager,
                midi=midi,
                hid_transport=transport,
                stream=buf_diag_txt,
            ),
            0,
        )
        self.assertIn("HIDAPI      : OK", buf_diag_txt.getvalue())
        self.assertIn("Wooting 60HE+", buf_diag_txt.getvalue())

    def test_capture_jsonl_sanitizes_privacy_and_roundtrips_into_fake_hid_transport(self) -> None:
        clock = VirtualClock(0.0)
        raw_info = _make_wooting_v2_info(
            path=b"\\\\?\\hid#vid_31e3&pid_1312#7&secretguid",
            serial="SECRET-SN-99999",
        )
        packets = [
            build_wooting_v2_report([(0x00E0, 512)]),   # 50%
            build_wooting_v2_report([(0x00E0, 1023)]),  # 100%
            build_wooting_v2_report([]),                # release 0%
        ]
        src_handle = FakeHidHandle(read_queue=packets)
        src_transport = FakeHidTransport(devices=[raw_info], handles={raw_info.path: src_handle})

        with tempfile.TemporaryDirectory() as tmpdir:
            out_path = Path(tmpdir) / "wooting_capture.jsonl"
            res = capture_hid_jsonl(
                vendor_id=0x31E3,
                out_path=out_path,
                duration_sec=0.05,
                transport=src_transport,
                clock=clock,
                sleep_fn=lambda dt: clock.advance(dt),
            )
            self.assertEqual(res.packet_count, 3)
            self.assertTrue(out_path.is_file())

            # Privacy check: real serial number and OS path GUID must never be written
            raw_text = out_path.read_text(encoding="utf-8")
            self.assertNotIn("SECRET-SN-99999", raw_text)
            self.assertNotIn("secretguid", raw_text)
            self.assertIn('"serial":"REDACTED"', raw_text)
            self.assertIn('"path":"capture://hid0"', raw_text)

            # Round-trip: load captured JSONL back into FakeHidTransport -> HidBackend -> MidiEngine -> MockMidiOut!
            loaded = load_hid_fixture(out_path)
            self.assertEqual(loaded.device_info.vendor_id, 0x31E3)
            self.assertEqual(loaded.device_info.product_id, 0x1312)
            self.assertEqual(loaded.device_info.usage_page, 0xFF53)
            self.assertEqual(len(loaded.steps), 3)

            replay_clock = VirtualClock(0.0)
            replay_handle = loaded.build_push_handle()
            replay_transport = FakeHidTransport(
                devices=[loaded.device_info],
                handles={loaded.device_info.path: replay_handle},
            )
            manager = DeviceManager([HidBackend(transport=replay_transport, clock=replay_clock)], clock=replay_clock)
            midi = MockMidiOut(supports_virtual=True)
            cfg = AppConfig(
                bindings=[
                    BindingConfig(
                        id="primary",
                        enabled=True,
                        source=DeviceBindingRef(
                            backend="hid",
                            protocol_id="wooting_v2",
                            key_id="hid:07:e0",
                            key_label="Left Ctrl",
                            raw_unit="u10",
                        ),
                        dsp=_make_clean_dsp(),
                        midi=MidiTargetConfig(channel=1, cc_number=11),
                    )
                ]
            )
            engine = MidiEngine(cfg, midi=midi, device_manager=manager, clock=replay_clock)
            self.assertTrue(engine.connect_midi())
            self.assertTrue(engine.connect_input(start_threads=False))

            for idx, step in enumerate(loaded.steps):
                replay_clock.set((idx + 1) * 0.01)
                loaded.feed_step(replay_handle, step)
                manager.step_all_sessions(replay_clock.now())
                engine.tick(replay_clock.now())

            cc_values = [m.value for m in midi.messages]
            self.assertEqual(cc_values, [64, 127, 0])

    def test_capture_command_returns_error_code_when_no_device_matches(self) -> None:
        buf = io.StringIO()
        with tempfile.TemporaryDirectory() as tmpdir:
            rc = run_capture_command(
                vid=0x9999,
                out_path=Path(tmpdir) / "empty.jsonl",
                duration_sec=0.05,
                transport=FakeHidTransport(devices=[]),
                stream=buf,
            )
        self.assertEqual(rc, 1)
        self.assertIn("No matching HID interface found", buf.getvalue())


if __name__ == "__main__":
    unittest.main()
