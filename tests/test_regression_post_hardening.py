"""Focused regression tests."""

from __future__ import annotations

import ast
from contextlib import redirect_stdout
import ctypes
import errno
import io
import json
import os
from pathlib import Path
import queue
import sys
import tempfile
import unittest
from unittest.mock import patch

import main as app_main
from he2midi.cli import run_capture_command
from he2midi.core.config import (
    AppConfig,
    BindingConfig,
    DeviceBindingRef,
    DspConfig,
    MidiTargetConfig,
)
from he2midi.core.diagnostics import DiagnosticBanner, select_primary_diagnostic
from he2midi.core.engine import SMART_BIND_AUTO_LOCK_DELTA, MidiEngine
from he2midi.core.inputs.base import DeviceBackendError, DeviceBusyError, DeviceStatus
from he2midi.core.inputs.gamepad_win import GamepadWinBackend
from he2midi.core.inputs.hid_backend import HidBackend
from he2midi.core.inputs.hid_protocols import (
    DrunkDeerAdapter,
    KeychronAdapter,
    MadlionsAdapter,
    NuPhyAdapter,
    PollResult,
    RazerHidAdapter,
    SayoV2Adapter,
    WootingV1Adapter,
    WootingV2Adapter,
)
from he2midi.core.inputs.hid_protocols.base import DEFAULT_POLL_TIMEOUT_MS, drain_stale_input
from he2midi.core.inputs.hid_protocols.keychron import (
    KEYCHRON_HANDSHAKE_TIMEOUT_MS,
    LAYOUT_KEYCHRON_K2_HE_ISO,
    LAYOUT_KEYCHRON_Q1_HE_ISO,
    LAYOUT_LEMOKEY_P1_HE_ISO,
)
from he2midi.core.inputs.hid_protocols.wooting import WOOTING_V2_USAGE_PAGE, WOOTING_VID
from he2midi.core.inputs.hid_transport import HidApiTransport, HidDeviceInfo
from he2midi.core.inputs.keycodes import SC
from he2midi.core.inputs.manager import DeviceManager
from he2midi.core.inputs.wooting_sdk import (
    WootingSdkBackend,
    WootingSdkDeviceInfo,
)
from he2midi.core.midi.base import MidiOutputBackend, MidiPortInfo

try:
    from tests.fakes import FakeHidHandle, FakeHidTransport, FakeWootingSdkClient, MockMidiOut
    from tests.hid_fixture_harness import FakeGamepadPoller, VirtualClock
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
    )
except ImportError:  # pragma: no cover
    from fakes import FakeHidHandle, FakeHidTransport, FakeWootingSdkClient, MockMidiOut  # type: ignore[no-redef]
    from hid_fixture_harness import FakeGamepadPoller, VirtualClock  # type: ignore[no-redef]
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
    )


class TestPolledHidFramingAndTimeouts(unittest.TestCase):
    def test_sayo_v2_pre_write_drain_empty_watch_and_distinct_session_adapters(self) -> None:
        # Stale reply for key 0 queued before poll must be drained so fresh reply wins
        stale = build_sayo_v2_reply_packet(key_index=0, travel_um=3950, max_travel_um=3950)
        fresh = build_sayo_v2_reply_packet(key_index=0, travel_um=790, max_travel_um=3950)
        handle = FakeHidHandle(read_queue=[stale], on_write=lambda _pkt: [fresh])

        adapter = SayoV2Adapter(num_keys=3)
        res = adapter.poll_once(handle, "hid:8089:0009:SN1", watched_keys={"vendor:sayo:0"}, timestamp=1.0)
        self.assertIsInstance(res, PollResult)
        self.assertTrue(res.responded)
        self.assertEqual(len(res.samples), 1)
        self.assertAlmostEqual(res.samples[0].raw_value, 790.0)
        self.assertIn(DEFAULT_POLL_TIMEOUT_MS, handle.read_timeouts)

        # Non-matching watched keys -> no packet sent, responded=True (no false BUSY_IN_USE miss)
        handle.written.clear()
        empty_res = adapter.poll_once(handle, "hid:8089:0009:SN1", watched_keys={"hid:07:04"}, timestamp=2.0)
        self.assertTrue(empty_res.responded)
        self.assertEqual(empty_res.samples, [])
        self.assertEqual(handle.written, [])

        # Two plugged-in SayoDevices receive distinct adapter instances
        d1 = HidDeviceInfo(b"fake://sayo1", 0x8089, 0x0009, 0xFF11, 1, 2, "Sayo", "Sayo O3C", "S1")
        d2 = HidDeviceInfo(b"fake://sayo2", 0x8089, 0x0009, 0xFF11, 1, 2, "Sayo", "Sayo O3C", "S2")
        backend = HidBackend(transport=FakeHidTransport(devices=[d1, d2]))
        descs = backend.discover()
        sess1 = backend.create_session(descs[0])
        sess2 = backend.create_session(descs[1])
        self.assertIsNot(sess1._adapter, sess2._adapter)

    def test_madlions_validates_header_offset_drains_stale_and_prunes_active_keys(self) -> None:
        # MAD68HE: key A = idx 31 -> chunk offset 28 (slot 3); Space = idx 66 -> chunk offset 64 (slot 2)
        adapter = MadlionsAdapter(product_id=0x1058)

        # Queue a stale packet BEFORE write, plus unrelated/wrong-offset replies AFTER write
        stale_before_write = build_madlions_reply_packet([350, 350, 350, 350], offset=28)
        bad_header = bytes([0x99, 0x00, 0x00] + [0] * 29)
        wrong_offset = build_madlions_reply_packet([350, 350, 350, 350], offset=64)
        short_pkt = bytes([0x02, 0x96, 0x1C, 0, 0, 0, 28, 0, 0])
        valid_reply = build_madlions_reply_packet([0, 0, 0, 175], offset=28)

        handle = FakeHidHandle(
            read_queue=[stale_before_write],
            on_write=lambda _pkt: [bad_header, wrong_offset, short_pkt, valid_reply],
        )
        res = adapter.poll_once(handle, "hid:373b:1058:M1", watched_keys={"hid:07:04"}, timestamp=1.0)
        self.assertTrue(res.responded)
        self.assertEqual(len(res.samples), 1)
        self.assertEqual(res.samples[0].key_id, "hid:07:04")
        self.assertAlmostEqual(res.samples[0].normalized, 0.5, places=4)
        self.assertIn(DEFAULT_POLL_TIMEOUT_MS, handle.read_timeouts)
        self.assertIn("hid:07:04", adapter._active_keys)

        # Switching watched_keys prunes previously active unwatched key from _active_keys
        handle2 = FakeHidHandle(
            on_write=lambda pkt: [build_madlions_reply_packet([0, 0, 0, 0], offset=pkt[7])]
        )
        res2 = adapter.poll_once(handle2, "hid:373b:1058:M1", watched_keys={"hid:07:2c"}, timestamp=2.0)
        self.assertTrue(res2.responded)
        self.assertNotIn("hid:07:04", adapter._active_keys)

        # Rejects completely mismatched replies -> responded=False
        bad_only_handle = FakeHidHandle(on_write=lambda _pkt: [bad_header, wrong_offset])
        res_fail = adapter.poll_once(bad_only_handle, "hid:373b:1058:M1", watched_keys={"hid:07:04"}, timestamp=3.0)
        self.assertFalse(res_fail.responded)
        self.assertEqual(res_fail.samples, [])

    def test_drunkdeer_torn_frames_pre_write_drain_and_secondary_usage_guard(self) -> None:
        # match() accepts usage 0x0000 (Linux/hidraw) and 0x0001 (Windows), rejects >= 0x0002
        adapter = DrunkDeerAdapter()
        for usage, should_match in ((0x0000, True), (0x0001, True), (0x0002, False), (0x0080, False)):
            info = HidDeviceInfo(b"fake://dd", 0x352D, 0x2383, 0xFF00, usage, 1, "DrunkDeer", "A75", "DD1")
            matched = adapter.match(info)
            self.assertEqual(matched is not None, should_match, f"usage=0x{usage:04x}")

        valid_chunks = build_drunkdeer_reply_chunks({64: 20}, include_report_id=True)
        torn_sequences = [
            [valid_chunks[0], valid_chunks[2]],                    # 0 -> 2 (skipped chunk 1)
            [valid_chunks[1], valid_chunks[2], valid_chunks[0]],   # 1 -> 2 -> 0 (shifted frame)
            [valid_chunks[0], valid_chunks[1], valid_chunks[0]],   # 0 -> 1 -> 0 (restarted frame)
        ]
        for seq in torn_sequences:
            handle = FakeHidHandle(on_write=lambda _pkt, s=seq: list(s))
            res = adapter.poll_once(handle, "hid:352d:2383:DD1", watched_keys=None, timestamp=1.0)
            self.assertFalse(res.responded, f"Expected torn sequence to fail: {[p[4] for p in seq]}")
            self.assertEqual(res.samples, [])
            # Trailing chunks from torn frame must be drained so handle queue is empty
            self.assertEqual(handle.read(64, timeout_ms=0), [])

        # Stale pre-queued chunks are drained before writing fresh poll
        stale_chunks = build_drunkdeer_reply_chunks({64: 40}, include_report_id=True)
        fresh_chunks = build_drunkdeer_reply_chunks({64: 10}, include_report_id=True)
        handle_drain = FakeHidHandle(read_queue=list(stale_chunks), on_write=lambda _pkt: list(fresh_chunks))
        res_ok = adapter.poll_once(handle_drain, "hid:352d:2383:DD1", watched_keys=None, timestamp=2.0)
        self.assertTrue(res_ok.responded)
        self.assertEqual(len(res_ok.samples), 1)
        self.assertAlmostEqual(res_ok.samples[0].normalized, 0.25, places=4)
        self.assertIn(DEFAULT_POLL_TIMEOUT_MS, handle_drain.read_timeouts)

    def test_keychron_timeouts_pre_write_drain_watched_pruning_and_iso_diffs(self) -> None:
        # Verify compact ISO diff overrides match expected cells (2,13)=ENT, (3,12)=NUHS, (4,1)=NUBS
        for layout in (LAYOUT_KEYCHRON_Q1_HE_ISO, LAYOUT_KEYCHRON_K2_HE_ISO, LAYOUT_LEMOKEY_P1_HE_ISO):
            self.assertEqual(layout.cells[2 * layout.cols + 13], SC.ENT)
            self.assertEqual(layout.cells[3 * layout.cols + 12], SC.NUHS)
            self.assertEqual(layout.cells[4 * layout.cols + 1], SC.NUBS)

        # Dead parse_input_report override should be removed (falls back to base empty no-op)
        self.assertNotIn("parse_input_report", KeychronAdapter.__dict__)

        adapter = KeychronAdapter(vendor_id=0x3434, product_id=0x0B10)
        stale_reply = build_keychron_single_reply(travel=235, am_version=4)
        replies = [
            [build_keychron_version_reply(am_version=4, custom_firmware=False)],
            [build_keychron_single_reply(travel=120, am_version=4)],
            [build_keychron_single_reply(travel=0, am_version=4)],
        ]
        handle = FakeHidHandle(
            read_queue=[stale_reply],
            on_write=lambda _pkt: replies.pop(0) if replies else [],
        )
        adapter.initialize(handle)
        self.assertIn(KEYCHRON_HANDSHAKE_TIMEOUT_MS, handle.read_timeouts)
        self.assertEqual(KEYCHRON_HANDSHAKE_TIMEOUT_MS, 50)

        # Queue another stale packet before polling key A -> drained before write
        handle.read_timeouts.clear()
        handle.push_input_report(build_keychron_single_reply(travel=235, am_version=4))
        res1 = adapter.poll_once(handle, "hid:3434:0b10:K1", watched_keys={"hid:07:04"}, timestamp=1.0)
        self.assertTrue(res1.responded)
        self.assertEqual(len(res1.samples), 1)
        self.assertAlmostEqual(res1.samples[0].raw_value, 120.0)
        self.assertIn(DEFAULT_POLL_TIMEOUT_MS, handle.read_timeouts)
        self.assertIn("hid:07:04", adapter._active_keys)
        self.assertTrue(len(adapter._active_indices) > 0)

        # Switching watched_keys prunes _active_keys and _active_indices
        res2 = adapter.poll_once(handle, "hid:3434:0b10:K1", watched_keys={"hid:07:2c"}, timestamp=2.0)
        self.assertTrue(res2.responded)
        self.assertNotIn("hid:07:04", adapter._active_keys)
        self.assertEqual(adapter._active_indices, set())

        # Custom-firmware full-matrix poll drains stale replies before write and fails cleanly on short chunk burst
        full_adapter = KeychronAdapter(vendor_id=0x3434, product_id=0x0B11)
        full_replies = [
            [build_keychron_version_reply(am_version=4, custom_firmware=True)],
            build_keychron_full_replies({61: 118}),
            build_keychron_full_replies({61: 235})[:2],  # incomplete 2-of-4 burst
        ]
        full_handle = FakeHidHandle(
            on_write=lambda _pkt: full_replies.pop(0) if full_replies else []
        )
        full_adapter.initialize(full_handle)
        full_handle.push_input_report(build_keychron_full_replies({61: 235})[0])  # stale pre-write packet
        res_full = full_adapter.poll_once(full_handle, "hid:3434:0b11:KF", watched_keys=None, timestamp=3.0)
        self.assertTrue(res_full.responded)
        self.assertEqual(len(res_full.samples), 1)
        self.assertAlmostEqual(res_full.samples[0].raw_value, 118.0)

        res_incomplete = full_adapter.poll_once(full_handle, "hid:3434:0b11:KF", watched_keys=None, timestamp=4.0)
        self.assertFalse(res_incomplete.responded)
        self.assertEqual(res_incomplete.samples, [])


class TestPushHidWootingSdkAndPermissions(unittest.TestCase):
    def test_wooting_sdk_empty_watched_keys_skips_sdk_poll(self) -> None:
        sdk_client = FakeWootingSdkClient(
            devices=[WootingSdkDeviceInfo(99, 0xCAFE, 0x0042, "Acme", "Acme HE")]
        )
        sdk_client.set_state(99, {0x04: 0.75})
        backend = WootingSdkBackend(client=sdk_client)
        descs = backend.discover()
        session = backend.create_session(descs[0])
        session.open_handle(lambda _s: None, lambda _d, _st, _m: None)  # type: ignore[attr-defined]

        # Empty watched set returns [] without calling read_full_buffer_device
        session.set_watched_keys(set())
        out = session.step_once(now=1.0)  # type: ignore[attr-defined]
        self.assertEqual(out, [])
        self.assertEqual(sdk_client.read_calls, 0)

        # Setting a watched key resumes polling
        session.set_watched_keys({"hid:07:04"})
        out2 = session.step_once(now=2.0)  # type: ignore[attr-defined]
        self.assertEqual(sdk_client.read_calls, 1)
        self.assertEqual(len(out2), 1)
        self.assertEqual(out2[0].key_id, "hid:07:04")

    def test_device_manager_lazy_tier2_skip_and_degraded_tier1_fallback(self) -> None:
        wooting_info = HidDeviceInfo(
            path=b"fake://wooting",
            vendor_id=WOOTING_VID,
            product_id=0x1312,
            usage_page=WOOTING_V2_USAGE_PAGE,
            usage=1,
            interface_number=2,
            manufacturer_string="Wooting",
            product_string="Wooting 60HE",
            serial_number="W1",
        )
        sdk_devices = [
            WootingSdkDeviceInfo(1, WOOTING_VID, 0x1312, "Wooting", "Wooting 60HE (SDK)"),
            WootingSdkDeviceInfo(2, 0xCAFE, 0x0042, "CustomHE", "Exotic HE"),
        ]

        # 1) Healthy Tier 1 present + probe_tier2=False -> skips initializing Tier 2 SDK entirely
        sdk_client_skip = FakeWootingSdkClient(devices=sdk_devices)
        dm_skip = DeviceManager(
            [
                HidBackend(transport=FakeHidTransport(devices=[wooting_info], handles={wooting_info.path: FakeHidHandle()})),
                WootingSdkBackend(client=sdk_client_skip),
            ]
        )
        opened = dm_skip.open_all_ready(start_thread=False)
        self.assertEqual(len(opened), 1)
        self.assertEqual(opened[0].backend, "hid")
        self.assertEqual(sdk_client_skip.init_calls, 0)

        # probe_tier2=True forces Tier 2 discovery (deduplicating healthy Wooting, opening Exotic HE)
        opened_probe = dm_skip.open_all_ready(start_thread=False, probe_tier2=True)
        self.assertEqual(sdk_client_skip.init_calls, 1)
        self.assertEqual({d.backend for d in opened_probe}, {"hid", "wooting_sdk"})
        self.assertEqual([d.vendor_id for d in opened_probe if d.backend == "wooting_sdk"], [0xCAFE])

        # 2) Tier 1 open FAILS (e.g. BUSY_IN_USE/ERROR) -> Tier 2 is NOT suppressed and opens Wooting as fallback!
        sdk_client_fb = FakeWootingSdkClient(devices=sdk_devices[:1])
        dm_fb = DeviceManager(
            [
                HidBackend(
                    transport=FakeHidTransport(
                        devices=[wooting_info],
                        handles={wooting_info.path: OSError("open failed")},
                    ),
                    platform="win32",
                ),
                WootingSdkBackend(client=sdk_client_fb),
            ]
        )
        opened_fb = dm_fb.open_all_ready(start_thread=False)
        self.assertEqual(sdk_client_fb.init_calls, 1)
        self.assertEqual(len(opened_fb), 1)
        self.assertEqual(opened_fb[0].backend, "wooting_sdk")
        self.assertEqual(opened_fb[0].vendor_id, WOOTING_VID)

        # 3) Tier 1 in NEEDS_VENDOR_SOFTWARE (Razer without Synapse) -> Tier 2 same VID/PID NOT suppressed
        razer_info = HidDeviceInfo(
            path=b"fake://razer-fb",
            vendor_id=0x1532,
            product_id=0x0266,
            usage_page=0x0001,
            usage=0x0000,
            interface_number=1,
            manufacturer_string="Razer",
            product_string="Razer Huntsman V2 Analog",
            serial_number="RZ-FB",
        )
        sdk_client_rz = FakeWootingSdkClient(
            devices=[WootingSdkDeviceInfo(7, 0x1532, 0x0266, "Razer", "Huntsman V2 (SDK)")]
        )
        dm_rz = DeviceManager(
            [
                HidBackend(
                    transport=FakeHidTransport(devices=[razer_info], handles={razer_info.path: FakeHidHandle()}),
                    adapters=[RazerHidAdapter(synapse_detector=lambda: False)],
                    platform="win32",
                ),
                WootingSdkBackend(client=sdk_client_rz),
            ]
        )
        discovered_rz = dm_rz.discover_all()
        self.assertEqual({d.backend for d in discovered_rz}, {"hid", "wooting_sdk"})
        opened_rz = dm_rz.open_all_ready(start_thread=False)
        self.assertEqual({d.backend for d in opened_rz}, {"hid", "wooting_sdk"})

    def test_razer_non_blocking_open_idle_non_false_positive_and_collection_matching(self) -> None:
        # Collection matching audit
        adapter = RazerHidAdapter(synapse_detector=lambda: True)
        cases = [
            (0x0001, 0x0000, True),   # Generic Desktop usage 0
            (0xFF00, 0x0001, True),   # Vendor-defined page
            (0x0001, 0x0001, False),  # Pointer (excluded)
            (0x0001, 0x0002, False),  # Mouse (excluded)
            (0x0001, 0x0004, False),  # Joystick (excluded)
            (0x0001, 0x0005, False),  # Gamepad (excluded)
            (0x0001, 0x0006, False),  # Standard Keyboard (excluded)
            (0x0001, 0x0007, False),  # Standard Keypad (excluded)
            (0x0001, 0x0008, False),  # Multi-axis Controller (excluded)
            (0x0001, 0x0080, False),  # System Control (excluded)
            (0x000C, 0x0001, False),  # Consumer Control (excluded)
        ]
        for up, u, expected in cases:
            info = HidDeviceInfo(b"fake://rz", 0x1532, 0x02A6, up, u, 1, "Razer", "Huntsman V3 Pro", "RZ1")
            self.assertEqual(adapter.match(info) is not None, expected, f"up=0x{up:04x} u=0x{u:04x}")

        # Non-blocking open when Synapse check false-negatives: opens with advisory warning,
        # stays non-failing across 120 idle reads, and auto-promotes session & descriptor to READY on Report ID 11!
        v3_info = HidDeviceInfo(b"fake://rz-v3", 0x1532, 0x02A6, 0xFF00, 0x0001, 2, "Razer", "Huntsman V3 Pro", "RZ-V3")
        handle = FakeHidHandle()
        dm = DeviceManager(
            [
                HidBackend(
                    transport=FakeHidTransport(devices=[v3_info], handles={v3_info.path: handle}),
                    adapters=[RazerHidAdapter(synapse_detector=lambda: False, silent_read_limit=10)],
                    platform="win32",
                )
            ]
        )
        opened = dm.open_all_ready(start_thread=False)
        self.assertEqual(len(opened), 1)
        did = opened[0].device_id
        self.assertEqual(dm.get_device_status(did)[0], DeviceStatus.NEEDS_VENDOR_SOFTWARE)

        # 120 empty idle reads do not crash or close session
        for i in range(120):
            dm.step_all_sessions(float(i) * 0.005)
        self.assertEqual(dm.get_device_status(did)[0], DeviceStatus.NEEDS_VENDOR_SOFTWARE)

        # Real Report ID 11 arrives -> auto-promotes BOTH status and descriptor to READY!
        handle.push_input_report(build_razer_v3_report([(0x3A, 255)]))
        samples = dm.step_all_sessions(1.0)
        self.assertEqual(len(samples), 1)
        self.assertEqual(samples[0].key_id, "hid:07:e0")
        self.assertEqual(dm.get_device_status(did)[0], DeviceStatus.READY)
        desc_after = dm.get_descriptor(did)
        self.assertIsNotNone(desc_after)
        assert desc_after is not None
        self.assertEqual(desc_after.status, DeviceStatus.READY)

        # Also check READY Razer stays READY across 120 idle empty reads (no 100ms false warning)
        handle_idle = FakeHidHandle()
        dm_idle = DeviceManager(
            [
                HidBackend(
                    transport=FakeHidTransport(devices=[v3_info], handles={v3_info.path: handle_idle}),
                    adapters=[RazerHidAdapter(synapse_detector=lambda: None, silent_read_limit=20)],
                    platform="win32",
                )
            ]
        )
        dm_idle.open_all_ready(start_thread=False)
        for i in range(120):
            dm_idle.step_all_sessions(float(i) * 0.005)
        self.assertEqual(dm_idle.get_device_status(did)[0], DeviceStatus.READY)

        # V2 Report ID 7 also promotes from NEEDS_VENDOR_SOFTWARE -> READY
        v2_info = HidDeviceInfo(b"fake://rz-v2", 0x1532, 0x0266, 0x0001, 0x0000, 1, "Razer", "Huntsman V2", "RZ-V2")
        h_v2 = FakeHidHandle()
        dm_v2 = DeviceManager(
            [
                HidBackend(
                    transport=FakeHidTransport(devices=[v2_info], handles={v2_info.path: h_v2}),
                    adapters=[RazerHidAdapter(synapse_detector=lambda: False)],
                    platform="win32",
                )
            ]
        )
        dm_v2.open_all_ready(start_thread=False)
        h_v2.push_input_report(build_razer_v2_report([(0x1F, 128)]))
        dm_v2.step_all_sessions(0.1)
        self.assertEqual(dm_v2.get_device_status("hid:1532:0266:RZ-V2")[0], DeviceStatus.READY)

    def test_cross_platform_hid_permission_classification(self) -> None:
        def _make_info(path: bytes) -> HidDeviceInfo:
            return HidDeviceInfo(
                path=path,
                vendor_id=WOOTING_VID,
                product_id=0x1312,
                usage_page=WOOTING_V2_USAGE_PAGE,
                usage=1,
                interface_number=2,
                manufacturer_string="Wooting",
                product_string="Wooting 60HE",
                serial_number="W-PERM",
            )

        # Linux: existing hidraw file without R_OK|W_OK + OSError("open failed") -> PERMISSION_DENIED (udev)
        with tempfile.TemporaryDirectory() as tmp:
            fake_hidraw = Path(tmp) / "hidraw0"
            fake_hidraw.write_bytes(b"")
            info_linux = _make_info(str(fake_hidraw).encode("utf-8"))
            backend_linux = HidBackend(
                transport=FakeHidTransport(
                    devices=[info_linux],
                    handles={info_linux.path: OSError("open failed")},
                ),
                platform="linux",
            )
            sess_linux = backend_linux.create_session(backend_linux.discover()[0])
            with patch("he2midi.core.inputs.hid_backend.os.access", return_value=False):
                with self.assertRaises(DeviceBackendError) as ctx_lin:
                    sess_linux.open_handle(lambda _s: None, lambda _d, _st, _m: None)
            self.assertEqual(ctx_lin.exception.status, DeviceStatus.PERMISSION_DENIED)
            self.assertIn("udev", str(ctx_lin.exception).lower())

        # macOS: explicit IOKit permission detail -> PERMISSION_DENIED with Input Monitoring guidance
        info_mac = _make_info(b"IOService:/AppleUSB/hid0")
        backend_mac = HidBackend(
            transport=FakeHidTransport(
                devices=[info_mac],
                handles={info_mac.path: OSError("open failed: IOHIDDeviceOpen failed: (0xE00002E2) not permitted")},
            ),
            platform="darwin",
        )
        sess_mac = backend_mac.create_session(backend_mac.discover()[0])
        with self.assertRaises(DeviceBackendError) as ctx_mac:
            sess_mac.open_handle(lambda _s: None, lambda _d, _st, _m: None)
        self.assertEqual(ctx_mac.exception.status, DeviceStatus.PERMISSION_DENIED)
        self.assertIn("input monitoring", str(ctx_mac.exception).lower())

        # macOS: generic "open failed" / exclusive lock -> BUSY_IN_USE (not PERMISSION_DENIED)
        backend_mac_busy = HidBackend(
            transport=FakeHidTransport(
                devices=[info_mac],
                handles={info_mac.path: OSError("open failed: (0xE00002C5) exclusive access")},
            ),
            platform="darwin",
        )
        sess_mac_busy = backend_mac_busy.create_session(backend_mac_busy.discover()[0])
        with self.assertRaises(DeviceBusyError) as ctx_mac_busy:
            sess_mac_busy.open_handle(lambda _s: None, lambda _d, _st, _m: None)
        self.assertEqual(ctx_mac_busy.exception.status, DeviceStatus.BUSY_IN_USE)

        # Windows: OSError("open failed") -> BUSY_IN_USE (not PERMISSION_DENIED)
        info_win = _make_info(b"\\\\?\\hid#vid_31e3")
        backend_win = HidBackend(
            transport=FakeHidTransport(
                devices=[info_win],
                handles={info_win.path: OSError("open failed")},
            ),
            platform="win32",
        )
        sess_win = backend_win.create_session(backend_win.discover()[0])
        with self.assertRaises(DeviceBusyError) as ctx_win:
            sess_win.open_handle(lambda _s: None, lambda _d, _st, _m: None)
        self.assertEqual(ctx_win.exception.status, DeviceStatus.BUSY_IN_USE)

        # Any platform: errno EACCES -> PERMISSION_DENIED
        backend_eacces = HidBackend(
            transport=FakeHidTransport(
                devices=[info_win],
                handles={info_win.path: OSError(errno.EACCES, "access denied")},
            ),
            platform="win32",
        )
        sess_eacces = backend_eacces.create_session(backend_eacces.discover()[0])
        with self.assertRaises(DeviceBackendError) as ctx_eacces:
            sess_eacces.open_handle(lambda _s: None, lambda _d, _st, _m: None)
        self.assertEqual(ctx_eacces.exception.status, DeviceStatus.PERMISSION_DENIED)

    def test_nuphy_unrecognized_pid_scaling_safety(self) -> None:
        unknown = NuPhyAdapter(product_id=0x6199)

        # 1) V2-style max_travel populated (bytes 14..15 in 100..600) -> mm scaling
        pkt_v2 = build_nuphy_report(0x0004, travel_u16=180, max_travel_u16=360)
        s_v2 = unknown.parse_input_report(pkt_v2, "hid:19f5:6199:NP", timestamp=1.0)
        self.assertEqual(len(s_v2), 1)
        self.assertAlmostEqual(s_v2[0].normalized, 0.5, places=4)
        self.assertAlmostEqual(s_v2[0].raw_value, 1.8, places=4)
        self.assertEqual(s_v2[0].raw_unit, "mm")

        # 2) Fallback to 8-bit report[7] / 200.0 when value_u16 == 0 and report[6] == 0 (clamps cleanly > 200)
        pkt_8bit = build_nuphy_report(0x0004, value_u16=0, travel_u16=100, max_travel_u16=0)
        s_8bit = unknown.parse_input_report(pkt_8bit, "hid:19f5:6199:NP", timestamp=2.0)
        self.assertAlmostEqual(s_8bit[0].normalized, 0.5, places=4)
        self.assertEqual(s_8bit[0].raw_unit, "norm")

        pkt_8bit_over = build_nuphy_report(0x0004, value_u16=0, travel_u16=201, max_travel_u16=0)
        s_8bit_over = unknown.parse_input_report(pkt_8bit_over, "hid:19f5:6199:NP", timestamp=2.5)
        self.assertAlmostEqual(s_8bit_over[0].normalized, 1.0, places=4)

        # 3) 1600-scale bytes 4..5 preferred when > 0 and does NOT drop at report[7] == 201
        pkt_1600 = build_nuphy_report(0x0004, value_u16=800, travel_u16=201, max_travel_u16=0)
        s_1600 = unknown.parse_input_report(pkt_1600, "hid:19f5:6199:NP", timestamp=3.0)
        self.assertAlmostEqual(s_1600[0].normalized, 0.5, places=4)

        # Release (all zero) -> 0.0
        pkt_zero = build_nuphy_report(0x0004, value_u16=0, travel_u16=0, max_travel_u16=0)
        s_zero = unknown.parse_input_report(pkt_zero, "hid:19f5:6199:NP", timestamp=4.0)
        self.assertAlmostEqual(s_zero[0].normalized, 0.0, places=4)


class TestProductionTestDoubleEviction(unittest.TestCase):
    def test_zero_test_doubles_or_legacy_dead_code_in_production_package(self) -> None:
        pkg_root = Path(__file__).resolve().parents[1] / "he2midi"
        forbidden = (
            "FakeHidHandle",
            "FakeHidTransport",
            "FakeWootingSdkClient",
            "MockMidiOut",
            "RecordedMidiMessage",
            "LegacyAnalogInputBackend",
            "legacy_channel_index_from_source",
            "build_sayo_v2_reply_packet",
            "build_wooting_v1_report",
            "build_wooting_v2_report",
            "build_drunkdeer_reply_chunks",
            "build_nuphy_report",
            "build_keychron_version_reply",
            "build_keychron_single_reply",
            "build_keychron_full_replies",
            "build_madlions_reply_packet",
            "build_razer_v2_report",
            "build_razer_v3_report",
        )
        self.assertFalse((pkg_root / "core" / "inputs" / "sayo_hid.py").exists())
        self.assertFalse((pkg_root / "core" / "midi" / "mock.py").exists())

        for py_file in pkg_root.rglob("*.py"):
            text = py_file.read_text(encoding="utf-8")
            for sym in forbidden:
                self.assertNotIn(sym, text, f"Forbidden test/legacy symbol {sym!r} found in {py_file}")


class TestAtomicConfigEngineAndCliFixes(unittest.TestCase):
    def test_atomic_config_save_uses_os_replace_and_preserves_original_on_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cfg_path = tmp_dir / "config.json"

            cfg1 = AppConfig()
            cfg1.ui.theme = "dark"
            real_replace = os.replace
            with patch("he2midi.core.config.os.replace", wraps=real_replace) as mock_replace:
                cfg1.save(cfg_path)
                self.assertEqual(mock_replace.call_count, 1)

            original_text = cfg_path.read_text(encoding="utf-8")
            self.assertEqual(json.loads(original_text)["ui"]["theme"], "dark")
            self.assertEqual(list(tmp_dir.glob("*.tmp")), [])

            # Failure during serialization preserves original config and leaves zero .tmp files
            cfg2 = AppConfig()
            cfg2.ui.theme = "light"
            with patch("he2midi.core.config.json.dump", side_effect=RuntimeError("boom")):
                with self.assertRaises(RuntimeError):
                    cfg2.save(cfg_path)
            self.assertEqual(cfg_path.read_text(encoding="utf-8"), original_text)
            self.assertEqual(list(tmp_dir.glob("*.tmp")), [])

            # Failure during os.replace preserves original config and cleans up temp file
            with patch("he2midi.core.config.os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    cfg2.save(cfg_path)
            self.assertEqual(cfg_path.read_text(encoding="utf-8"), original_text)
            self.assertEqual(list(tmp_dir.glob("*.tmp")), [])

    def test_smart_bind_ignores_stale_polled_hid_samples_seeds_gamepad_and_probes_tier2(self) -> None:
        clock = VirtualClock(0.0)
        sayo_info = HidDeviceInfo(
            path=b"fake://sayo-stale",
            vendor_id=0x8089,
            product_id=0x0009,
            usage_page=0xFF11,
            usage=1,
            interface_number=2,
            manufacturer_string="SayoDevice",
            product_string="SayoDevice O3C",
            serial_number="SAYO-STALE",
        )
        sayo_um = [3160]  # 80% travel (>= 0.35 auto-lock threshold)
        sayo_handle = FakeHidHandle(
            on_write=lambda pkt: [build_sayo_v2_reply_packet(pkt[7], travel_um=sayo_um[0], max_travel_um=3950)]
        )
        gp_poller = FakeGamepadPoller(
            xinput={0: {"lt": 0.0, "rt": 0.0, "lx": 0.50, "ly": 0.50, "rx": 0.50, "ry": 0.50}}
        )
        sdk_client = FakeWootingSdkClient(
            devices=[WootingSdkDeviceInfo(77, 0xCAFE, 0x0042, "CustomHE", "Exotic HE")]
        )
        manager = DeviceManager(
            [
                HidBackend(
                    transport=FakeHidTransport(devices=[sayo_info], handles={sayo_info.path: sayo_handle}),
                    clock=clock,
                ),
                WootingSdkBackend(client=sdk_client, clock=clock),
                GamepadWinBackend(poller=gp_poller, clock=clock),
            ],
            clock=clock,
        )
        cfg = AppConfig(
            bindings=[
                BindingConfig(
                    id="primary",
                    enabled=True,
                    source=DeviceBindingRef(
                        backend="hid",
                        protocol_id="sayo_v2",
                        device_id="hid:8089:0009:SAYO-STALE",
                        key_id="vendor:sayo:0",
                        raw_unit="um",
                    ),
                )
            ]
        )
        engine = MidiEngine(cfg, midi=MockMidiOut(supports_virtual=True), device_manager=manager, clock=clock)
        self.assertTrue(engine.connect_input(start_threads=False))
        # Healthy Tier 1 present + non-SDK binding -> Tier 2 skipped during normal connect_input()
        self.assertEqual(sdk_client.init_calls, 0)

        # Populate stale 80% sample on Sayo AND resting 0.50 thumbsticks on Gamepad
        manager.set_watched_keys(None)
        manager.step_all_sessions(clock.now())
        stale = manager.get_sample("hid:8089:0009:SAYO-STALE", "vendor:sayo:0")
        self.assertIsNotNone(stale)
        assert stale is not None
        self.assertGreaterEqual(stale.normalized, 0.75)

        # Release Sayo back to 0 before entering Smart Bind (cached sample in manager is still 0.80!)
        sayo_um[0] = 0
        self.assertTrue(
            engine.begin_learn_capture(auto_lock_delta=SMART_BIND_AUTO_LOCK_DELTA, start_threads=False)
        )
        # Must NOT immediately auto-lock on stale polled HID sample >= 0.35!
        self.assertFalse(engine.is_learn_locked())
        # Smart Bind DOES probe Tier 2 so SDK-only boards can be bound
        self.assertEqual(sdk_client.init_calls, 1)

        # Slight thumbstick jitter from seeded 0.50 -> 0.55 must not auto-lock
        clock.advance(0.01)
        gp_poller.xinput[0]["lx"] = 0.55
        manager.step_all_sessions(clock.now())
        self.assertFalse(engine.is_learn_locked())

        # Deliberate LT press to 0.60 locks immediately
        clock.advance(0.01)
        gp_poller.xinput[0]["lt"] = 0.60
        manager.step_all_sessions(clock.now())
        self.assertTrue(engine.is_learn_locked())
        ok, _ = engine.finish_learn_capture()
        self.assertTrue(ok)
        self.assertEqual(cfg.active_binding.source.key_id, "gamepad:xinput:0:lt")

        # Saved binding explicitly targeting wooting_sdk probes Tier 2 during connect_input()
        sdk_client2 = FakeWootingSdkClient(
            devices=[WootingSdkDeviceInfo(77, 0xCAFE, 0x0042, "CustomHE", "Exotic HE")]
        )
        dm2 = DeviceManager(
            [
                HidBackend(
                    transport=FakeHidTransport(devices=[sayo_info], handles={sayo_info.path: FakeHidHandle()}),
                    clock=clock,
                ),
                WootingSdkBackend(client=sdk_client2, clock=clock),
            ],
            clock=clock,
        )
        cfg_sdk = AppConfig(
            bindings=[
                BindingConfig(
                    id="sdk_b",
                    enabled=True,
                    source=DeviceBindingRef(backend="wooting_sdk", protocol_id="wooting_sdk", key_id="hid:07:e0"),
                )
            ],
            active_binding_id="sdk_b",
        )
        engine2 = MidiEngine(cfg_sdk, midi=MockMidiOut(supports_virtual=True), device_manager=dm2, clock=clock)
        self.assertTrue(engine2.connect_input(start_threads=False))
        self.assertEqual(sdk_client2.init_calls, 1)
        self.assertEqual(engine2.snapshot.protocol_id, "wooting_sdk")

    def test_reset_state_after_config_reset_clears_resolution_meters_and_watched_keys(self) -> None:
        clock = VirtualClock(0.0)
        sayo_info = HidDeviceInfo(
            path=b"fake://sayo-reset",
            vendor_id=0x8089,
            product_id=0x0009,
            usage_page=0xFF11,
            usage=1,
            interface_number=2,
            manufacturer_string="SayoDevice",
            product_string="SayoDevice O3C",
            serial_number="SAYO-RST",
        )
        sayo_handle = FakeHidHandle(
            on_write=lambda pkt: [build_sayo_v2_reply_packet(pkt[7], travel_um=3950, max_travel_um=3950)]
        )
        manager = DeviceManager(
            [
                HidBackend(
                    transport=FakeHidTransport(devices=[sayo_info], handles={sayo_info.path: sayo_handle}),
                    clock=clock,
                )
            ],
            clock=clock,
        )
        cfg = AppConfig(
            bindings=[
                BindingConfig(
                    id="primary",
                    enabled=True,
                    source=DeviceBindingRef(
                        backend="hid",
                        protocol_id="sayo_v2",
                        device_id="hid:8089:0009:SAYO-RST",
                        key_id="vendor:sayo:0",
                        key_label="Sayo Key 1",
                        raw_unit="um",
                    ),
                    dsp=DspConfig(
                        deadzone_start=0.0,
                        deadzone_end=0.0,
                        smoothing_ms=0.0,
                        max_midi_hz=0.0,
                        gate_enabled=True,
                        gate_cc=12,
                    ),
                    midi=MidiTargetConfig(channel=1, cc_number=11),
                )
            ]
        )
        engine = MidiEngine(cfg, midi=MockMidiOut(supports_virtual=True), device_manager=manager, clock=clock)
        self.assertTrue(engine.connect_midi())
        self.assertTrue(engine.connect_input(start_threads=False))

        manager.step_all_sessions(clock.now())
        engine.tick(clock.now())
        self.assertEqual(engine.snapshot.cc_value, 127)
        self.assertEqual(engine.snapshot.gate_value, 127)
        self.assertAlmostEqual(engine.snapshot.normalized_travel, 1.0, places=3)
        self.assertEqual(engine.snapshot.key_label, "Sayo Key 1")
        self.assertTrue(engine.snapshot.binding_snapshots)
        self.assertTrue(engine._resolved_device_by_binding)

        cfg.reset_to_defaults()
        engine.reset_state_after_config_reset()

        self.assertEqual(engine._resolved_device_by_binding, {})
        self.assertEqual(engine.snapshot.raw_value, 0.0)
        self.assertEqual(engine.snapshot.raw_unit, "norm")
        self.assertEqual(engine.snapshot.normalized_travel, 0.0)
        self.assertEqual(engine.snapshot.cc_value, 0)
        self.assertEqual(engine.snapshot.gate_value, 0)
        self.assertEqual(engine.snapshot.key_label, "")
        self.assertEqual(engine.snapshot.binding_snapshots, {})
        # Open session watched keys must now be empty so unbound polls pause cleanly
        sess = manager._sessions["hid:8089:0009:SAYO-RST"]
        self.assertEqual(sess._watched_keys, set())

    def test_connect_input_prefers_ready_over_needs_vendor_software_and_returns_input_connected(self) -> None:
        clock = VirtualClock(0.0)
        razer_info = HidDeviceInfo(
            path=b"fake://rz-only",
            vendor_id=0x1532,
            product_id=0x0266,
            usage_page=0x0001,
            usage=0x0000,
            interface_number=1,
            manufacturer_string="Razer",
            product_string="Razer Huntsman V2 Analog",
            serial_number="RZ-ENG",
        )
        wooting_info = HidDeviceInfo(
            path=b"fake://w-ready",
            vendor_id=WOOTING_VID,
            product_id=0x1312,
            usage_page=WOOTING_V2_USAGE_PAGE,
            usage=1,
            interface_number=2,
            manufacturer_string="Wooting",
            product_string="Wooting 60HE",
            serial_number="W-ENG",
        )

        # Only Razer (NEEDS_VENDOR_SOFTWARE) -> connect_input() returns False, session still open
        rz_handle = FakeHidHandle()
        dm_only_rz = DeviceManager(
            [
                HidBackend(
                    transport=FakeHidTransport(devices=[razer_info], handles={razer_info.path: rz_handle}),
                    adapters=[RazerHidAdapter(synapse_detector=lambda: False)],
                    clock=clock,
                    platform="win32",
                )
            ],
            clock=clock,
        )
        eng_rz = MidiEngine(AppConfig(), midi=MockMidiOut(supports_virtual=True), device_manager=dm_only_rz, clock=clock)
        self.assertFalse(eng_rz.connect_input(start_threads=False))
        self.assertFalse(eng_rz.snapshot.input_connected)
        self.assertEqual(eng_rz.snapshot.device_status, DeviceStatus.NEEDS_VENDOR_SOFTWARE)

        # Real Report ID 7 arrives -> engine snapshot auto-promotes to connected + READY
        rz_handle.push_input_report(build_razer_v2_report([(0x1F, 200)]))
        dm_only_rz.step_all_sessions(clock.now())
        self.assertTrue(eng_rz.snapshot.input_connected)
        self.assertEqual(eng_rz.snapshot.device_status, DeviceStatus.READY)

        # Both Razer (NEEDS_VENDOR_SOFTWARE) and Wooting (READY) -> prefers READY Wooting
        dm_both = DeviceManager(
            [
                HidBackend(
                    transport=FakeHidTransport(
                        devices=[razer_info, wooting_info],
                        handles={razer_info.path: FakeHidHandle(), wooting_info.path: FakeHidHandle()},
                    ),
                    adapters=[RazerHidAdapter(synapse_detector=lambda: False), *HidBackend()._adapters],
                    clock=clock,
                    platform="win32",
                )
            ],
            clock=clock,
        )
        eng_both = MidiEngine(AppConfig(), midi=MockMidiOut(supports_virtual=True), device_manager=dm_both, clock=clock)
        self.assertTrue(eng_both.connect_input(start_threads=False))
        self.assertTrue(eng_both.snapshot.input_connected)
        self.assertEqual(eng_both.snapshot.protocol_id, "wooting_v2")

    def test_main_cli_help_forwarding_for_root_and_subcommands(self) -> None:
        buf_cli = io.StringIO()
        with redirect_stdout(buf_cli):
            with self.assertRaises(SystemExit) as ctx_cli:
                app_main.main(["--cli", "--help"])
        self.assertEqual(ctx_cli.exception.code, 0)
        cli_out = buf_cli.getvalue()
        self.assertIn("he2midi-cli", cli_out)
        self.assertIn("devices", cli_out)
        self.assertIn("diagnose", cli_out)
        self.assertIn("capture", cli_out)

        buf_cap = io.StringIO()
        with redirect_stdout(buf_cap):
            with self.assertRaises(SystemExit) as ctx_cap:
                app_main.main(["--cli", "capture", "--help"])
        self.assertEqual(ctx_cap.exception.code, 0)
        cap_out = buf_cap.getvalue()
        self.assertIn("--vid", cap_out)
        self.assertIn("--out", cap_out)

        buf_root = io.StringIO()
        with redirect_stdout(buf_root):
            with self.assertRaises(SystemExit) as ctx_root:
                app_main.main(["--help"])
        self.assertEqual(ctx_root.exception.code, 0)
        self.assertIn("--cli", buf_root.getvalue())

    def test_capture_command_prints_polled_board_note_when_zero_packets(self) -> None:
        info = HidDeviceInfo(
            path=b"fake://keychron-cap",
            vendor_id=0x3434,
            product_id=0x0B10,
            usage_page=0xFF60,
            usage=0x61,
            interface_number=1,
            manufacturer_string="Keychron",
            product_string="Keychron Q1 HE",
            serial_number="KC-CAP",
        )
        with tempfile.TemporaryDirectory() as tmp:
            buf_zero = io.StringIO()
            rc_zero = run_capture_command(
                vid=0x3434,
                out_path=Path(tmp) / "zero.jsonl",
                duration_sec=0.05,
                transport=FakeHidTransport(devices=[info], handles={info.path: FakeHidHandle()}),
                stream=buf_zero,
            )
            self.assertEqual(rc_zero, 0)
            out_zero = buf_zero.getvalue()
            self.assertIn("0 packet(s)", out_zero)
            for board in ("Keychron", "DrunkDeer", "Madlions", "SayoDevice"):
                self.assertIn(board, out_zero)
            self.assertIn("host queries", out_zero)

            buf_one = io.StringIO()
            rc_one = run_capture_command(
                vid=0x3434,
                out_path=Path(tmp) / "one.jsonl",
                duration_sec=0.05,
                transport=FakeHidTransport(
                    devices=[info],
                    handles={info.path: FakeHidHandle(read_queue=[bytes([0xAA] * 32)])},
                ),
                stream=buf_one,
            )
            self.assertEqual(rc_one, 0)
            self.assertNotIn("polled boards", buf_one.getvalue())


class TestGuiThreadSafetyTrayAndCodebaseHealth(unittest.TestCase):
    def test_gui_no_direct_cross_thread_after_and_queue_debounce_closing_guards(self) -> None:
        app_path = Path(__file__).resolve().parents[1] / "he2midi" / "gui" / "app.py"
        tree = ast.parse(app_path.read_text(encoding="utf-8"), filename=str(app_path))

        def _find_method(cls_name: str, method_name: str) -> ast.FunctionDef:
            for node in tree.body:
                if isinstance(node, ast.ClassDef) and node.name == cls_name:
                    for item in node.body:
                        if isinstance(item, ast.FunctionDef) and item.name == method_name:
                            return item
            raise AssertionError(f"Missing {cls_name}.{method_name}")

        # None of these methods/workers may call self.after(...) directly
        for mname in ("_on_system_device_change", "_on_reconnect_inputs", "_on_calibrate_range", "_on_learn_sweep"):
            fn = _find_method("He2MidiApp", mname)
            for sub in ast.walk(fn):
                if (
                    isinstance(sub, ast.Call)
                    and isinstance(sub.func, ast.Attribute)
                    and sub.func.attr == "after"
                ):
                    self.fail(f"Found direct .after() call in He2MidiApp.{mname}")

        # Exercise queue drain, slider debounce, and _closing guards headlessly if customtkinter is installed
        try:
            from he2midi.gui.app import He2MidiApp
        except ImportError:  # pragma: no cover
            return

        stub = He2MidiApp.__new__(He2MidiApp)
        stub._closing = False
        stub._ui_queue = queue.SimpleQueue()
        stub._poll_after_id = None
        stub._save_debounce_after_id = None
        stub._bind_dialog = None
        stub._busy = True

        scheduled: list[tuple[int, object]] = []
        cancelled: list[str] = []
        next_id = [0]

        def _fake_after(delay_ms: int, cb) -> str:
            next_id[0] += 1
            tid = f"t{next_id[0]}"
            scheduled.append((delay_ms, cb))
            return tid

        stub.after = _fake_after  # type: ignore[method-assign]
        stub.after_cancel = lambda tid: cancelled.append(tid)  # type: ignore[method-assign]

        saved_count = [0]

        class _DummyCfg:
            def save(self) -> None:
                saved_count[0] += 1

        stub.cfg = _DummyCfg()  # type: ignore[assignment]

        # Enqueue two callbacks; first sets _closing=True -> second must NOT execute
        ran: list[str] = []
        stub._enqueue_ui(lambda: (ran.append("first"), setattr(stub, "_closing", True)))
        stub._enqueue_ui(lambda: ran.append("second"))
        stub._drain_ui_queue()
        self.assertEqual(ran, ["first"])

        # Debounced save cancels prior timer and flushes once when open; skips when closing
        stub._closing = False
        stub._schedule_debounced_save(250)
        stub._schedule_debounced_save(250)
        self.assertEqual(cancelled, ["t1"])
        self.assertEqual(len(scheduled), 2)
        self.assertEqual(saved_count[0], 0)
        stub._flush_debounced_save()
        self.assertEqual(saved_count[0], 1)

        stub._closing = True
        stub._flush_debounced_save()
        self.assertEqual(saved_count[0], 1)
        # All async completion handlers must return immediately when _closing=True (never touching widgets)
        stub._on_reconnect_done(True)
        stub._on_calibrate_done(True, "ok")
        stub._on_learn_done()
        stub._on_bind_key_done(True, "ok")
        stub._on_after_power_resume_ui()

    def test_win32_tray_64bit_safe_ctypes_signatures(self) -> None:
        if sys.platform != "win32":
            return
        from ctypes import wintypes
        from he2midi.gui import tray

        for fn_name in ("GetMessageW", "TranslateMessage", "DispatchMessageW", "PostQuitMessage", "CreatePopupMenu"):
            fn = getattr(tray.user32, fn_name)
            self.assertIsNotNone(fn.argtypes, f"user32.{fn_name}.argtypes must be explicitly set")
        self.assertEqual(tray.user32.DispatchMessageW.restype, tray.LRESULT)
        self.assertEqual(tray.user32.AppendMenuW.argtypes[2], wintypes.WPARAM)
        self.assertEqual(tray.user32.CreatePopupMenu.argtypes, [])
        self.assertEqual(tray.user32.PostQuitMessage.argtypes, [ctypes.c_int])

    def test_midi_backend_shared_resolve_port_helper(self) -> None:
        class _DummyMidi(MidiOutputBackend):
            def __init__(self, ports: list[MidiPortInfo]) -> None:
                self._ports = ports

            @property
            def supports_virtual_port(self) -> bool:
                return False

            @property
            def is_open(self) -> bool:
                return False

            @property
            def active_port_name(self) -> str:
                return ""

            def list_ports(self) -> list[MidiPortInfo]:
                return list(self._ports)

            def open_port(self, port_id_or_name: str) -> MidiPortInfo:
                return self._resolve_port(port_id_or_name)

            def close(self) -> None:
                pass

            def send_cc(self, channel: int, cc_number: int, value: int) -> None:
                pass

        midi = _DummyMidi([MidiPortInfo("0", "Synth"), MidiPortInfo("1", "loopMIDI Port 1")])
        self.assertEqual(midi._resolve_port("1").name, "loopMIDI Port 1")
        self.assertEqual(midi._resolve_port("Synth").port_id, "0")
        self.assertEqual(midi._resolve_port("loopmidi").port_id, "1")
        with self.assertRaises(RuntimeError):
            midi._resolve_port("missing-port")

    def test_all_python_files_are_clean_utf8_without_bom_or_mojibake(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        py_files = [
            repo_root / "main.py",
            repo_root / "cli_main.py",
            *(repo_root / "he2midi").rglob("*.py"),
            *(repo_root / "tests").rglob("*.py"),
        ]
        mojibake_tokens = ("\u00c3\u00a2", "\u00c2\u00b5", "\u00c2\u00b7", "\u00e2\u20ac", "\ufffd")
        for py_file in py_files:
            raw = py_file.read_bytes()
            self.assertFalse(raw.startswith(b"\xef\xbb\xbf"), f"UTF-8 BOM found in {py_file}")
            text = raw.decode("utf-8")
            for tok in mojibake_tokens:
                self.assertNotIn(tok, text, f"Mojibake marker {tok!r} found in {py_file}")


class TestPostHardeningBugfixes(unittest.TestCase):
    def test_push_hid_nonblocking_drain_and_fake_handle_blocking_guard(self) -> None:
        # 1) FakeHidHandle must fail loud on timeout_ms=0 while nonblocking=False
        blocking_handle = FakeHidHandle()
        with self.assertRaises(AssertionError):
            blocking_handle.read(64, timeout_ms=0)

        # drain_stale_input() switches handle to nonblocking before draining
        stale_handle = FakeHidHandle(read_queue=[bytes([1] * 64), bytes([2] * 64)])
        self.assertEqual(drain_stale_input(stale_handle), 2)
        self.assertTrue(stale_handle.nonblocking)

        # All push adapters set nonblocking=True in initialize()
        for adapter in (
            WootingV2Adapter(),
            WootingV1Adapter(),
            NuPhyAdapter(product_id=0x6120),
            RazerHidAdapter(product_id=0x0266, synapse_detector=lambda: True),
        ):
            h = FakeHidHandle()
            adapter.initialize(h)
            self.assertTrue(h.nonblocking, f"{adapter.protocol_id} must set nonblocking=True")

        # Full push session step_once() drains cleanly after a single report without tripping blocking guard
        info = HidDeviceInfo(
            b"fake://w-nb", WOOTING_VID, 0x1312, WOOTING_V2_USAGE_PAGE, 1, 2, "Wooting", "Wooting 60HE", "WNB"
        )
        h_push = FakeHidHandle(read_queue=[bytes([0, 0x04, 0x01, 0xFF] + [0] * 60)])
        backend = HidBackend(transport=FakeHidTransport(devices=[info], handles={info.path: h_push}))
        sess = backend.create_session(backend.discover()[0])
        sess.open_handle(lambda _s: None, lambda _d, _st, _m: None)
        samples = sess.step_once(now=1.0)
        self.assertEqual(len(samples), 1)
        self.assertTrue(h_push.nonblocking)

    def test_tier1_to_tier2_fallback_watches_resolves_and_closes_duplicate_on_recovery(self) -> None:
        clock = VirtualClock(0.0)
        wooting_info = HidDeviceInfo(
            b"fake://w-rec", WOOTING_VID, 0x1312, WOOTING_V2_USAGE_PAGE, 1, 2, "Wooting", "Wooting 60HE", "WREC"
        )
        transport = FakeHidTransport(
            devices=[wooting_info],
            handles={wooting_info.path: OSError("busy in webhid")},
        )
        sdk_client = FakeWootingSdkClient(
            devices=[WootingSdkDeviceInfo(10, WOOTING_VID, 0x1312, "Wooting", "Wooting 60HE (SDK)")]
        )
        sdk_client.set_state(10, {0x04: 0.80})
        dm = DeviceManager(
            [HidBackend(transport=transport, clock=clock, platform="win32"), WootingSdkBackend(client=sdk_client, clock=clock)],
            clock=clock,
        )
        cfg = AppConfig(
            bindings=[
                BindingConfig(
                    id="primary",
                    enabled=True,
                    source=DeviceBindingRef(
                        backend="hid",
                        protocol_id="wooting_v2",
                        device_id="hid:31e3:1312:WREC",
                        vendor_id=WOOTING_VID,
                        product_id=0x1312,
                        key_id="hid:07:04",
                        raw_unit="u10",
                    ),
                    dsp=DspConfig(deadzone_start=0.0, deadzone_end=0.0, smoothing_ms=0.0, max_midi_hz=0.0),
                    midi=MidiTargetConfig(channel=1, cc_number=11),
                )
            ]
        )
        midi = MockMidiOut(supports_virtual=True)
        engine = MidiEngine(cfg, midi=midi, device_manager=dm, clock=clock)
        self.assertTrue(engine.connect_midi())
        self.assertTrue(engine.connect_input(start_threads=False))

        # Tier 2 fallback session must receive the saved Tier 1 binding's watched key and drive MIDI CC
        sdk_did = next(did for did in dm._sessions if did.startswith("wooting_sdk:"))
        self.assertEqual(dm._sessions[sdk_did]._watched_keys, {"hid:07:04"})  # type: ignore[attr-defined]
        dm.step_all_sessions(clock.now())
        engine.tick(clock.now())
        self.assertGreater(engine.snapshot.cc_value, 90)
        self.assertTrue(any(m.cc_number == 11 and m.value > 90 for m in midi.messages))

        # Tier 1 recovers -> open_all_ready() stops and pops duplicate running Tier 2 session
        tier2_sess = dm._sessions[sdk_did]
        transport.handles[wooting_info.path] = FakeHidHandle()
        self.assertTrue(engine.reconnect_inputs(start_threads=False, force_reset_unhealthy=True))
        self.assertNotIn(sdk_did, dm._sessions)
        self.assertNotIn(sdk_did, dm._descriptors)
        self.assertFalse(tier2_sess.is_running)
        self.assertIn("hid:31e3:1312:WREC", dm._sessions)

    def test_razer_sibling_adoption_and_diagnostic_suppression(self) -> None:
        clock = VirtualClock(0.0)
        # Composite Razer keyboard with two plausible collections sharing (VID, PID, serial)
        rz_c1 = HidDeviceInfo(b"fake://rz-c1", 0x1532, 0x02A6, 0x0001, 0x0000, 1, "Razer", "Huntsman V3 Pro", "RZ-SIB")
        rz_c2 = HidDeviceInfo(b"fake://rz-c2", 0x1532, 0x02A6, 0xFF00, 0x0001, 2, "Razer", "Huntsman V3 Pro", "RZ-SIB")
        h1 = FakeHidHandle()
        h2 = FakeHidHandle()
        dm = DeviceManager(
            [
                HidBackend(
                    transport=FakeHidTransport(devices=[rz_c1, rz_c2], handles={rz_c1.path: h1, rz_c2.path: h2}),
                    adapters=[RazerHidAdapter(synapse_detector=lambda: False)],
                    clock=clock,
                    platform="win32",
                )
            ],
            clock=clock,
        )
        engine = MidiEngine(AppConfig(), midi=MockMidiOut(supports_virtual=True), device_manager=dm, clock=clock)
        self.assertFalse(engine.connect_input(start_threads=False))
        self.assertEqual(engine.snapshot.device_id, "hid:1532:02a6:RZ-SIB")
        self.assertFalse(engine.snapshot.input_connected)

        # Report ID 11 arrives on sibling #2 -> unbound engine adopts #2 and suppresses #1's warning banner
        h2.push_input_report(build_razer_v3_report([(0x3A, 220)]))
        dm.step_all_sessions(clock.now())
        self.assertTrue(engine.snapshot.input_connected)
        self.assertEqual(engine.snapshot.device_id, "hid:1532:02a6:RZ-SIB#2")
        self.assertEqual(engine.snapshot.device_status, DeviceStatus.READY)
        self.assertIsNone(engine.get_diagnostic_banner(platform="win32"))

        # Sibling BUSY_IN_USE sharing (VID, PID, serial) with READY sibling is also suppressed
        descs = dm.get_descriptors()
        banner = select_primary_diagnostic(
            descs,
            {
                "hid:1532:02a6:RZ-SIB": (DeviceStatus.BUSY_IN_USE, "locked"),
                "hid:1532:02a6:RZ-SIB#2": (DeviceStatus.READY, ""),
            },
            active_device_id="hid:1532:02a6:RZ-SIB#2",
            active_connected=True,
            platform="win32",
        )
        self.assertIsNone(banner)

    def test_hid_transport_error_detail_linux_libusb_and_engine_permission_denied(self) -> None:
        # 1) HidApiTransport.open_path attaches dev.error() detail to re-raised OSError
        class _FakeCythonDev:
            def open_path(self, _path: bytes) -> None:
                raise OSError("open failed")

            def error(self) -> str:
                return "LIBUSB_ERROR_ACCESS: Access denied"

        fake_hid_mod = type("hid", (), {"device": _FakeCythonDev})()
        with patch.dict(sys.modules, {"hid": fake_hid_mod}):
            with self.assertRaises(OSError) as ctx:
                HidApiTransport().open_path(b"0001:000a:02")
        self.assertIn("LIBUSB_ERROR_ACCESS", str(ctx.exception))

        # 2) Linux libusb bus:addr:if path checks /dev/bus/usb/<bus>/<addr> via os.access
        info_usb = HidDeviceInfo(
            b"0001:000a:02", WOOTING_VID, 0x1312, WOOTING_V2_USAGE_PAGE, 1, 2, "Wooting", "Wooting 60HE", "W-USB"
        )
        backend_usb = HidBackend(
            transport=FakeHidTransport(devices=[info_usb], handles={info_usb.path: OSError("open failed")}),
            platform="linux",
        )
        sess_usb = backend_usb.create_session(backend_usb.discover()[0])
        with (
            patch("he2midi.core.inputs.hid_backend.os.path.exists", side_effect=lambda p: p == "/dev/bus/usb/001/010"),
            patch("he2midi.core.inputs.hid_backend.os.access", return_value=False),
        ):
            with self.assertRaises(DeviceBackendError) as ctx_usb:
                sess_usb.open_handle(lambda _s: None, lambda _d, _st, _m: None)
        self.assertEqual(ctx_usb.exception.status, DeviceStatus.PERMISSION_DENIED)

        # 3) MidiEngine treats PERMISSION_DENIED as unhealthy (triggers safe-release and disconnects snapshot)
        engine = MidiEngine(AppConfig(), midi=MockMidiOut(supports_virtual=True), device_manager=DeviceManager([]))
        engine.snapshot.input_connected = True
        engine._on_device_status("hid:31e3:1312:W-USB", DeviceStatus.PERMISSION_DENIED, "Permission denied")
        self.assertFalse(engine.snapshot.input_connected)
        self.assertIn("hid:31e3:1312:W-USB", engine._pending_safe_release)

    def test_config_save_retries_windows_lock_and_engine_shutdown_blocks_reopen(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg = AppConfig()
            real_replace = os.replace
            attempts = [0]

            def _flaky_replace(src, dst) -> None:
                attempts[0] += 1
                if attempts[0] < 3:
                    err = PermissionError("sharing violation")
                    err.winerror = 32  # type: ignore[attr-defined]
                    raise err
                real_replace(src, dst)

            with (
                patch("he2midi.core.config.os.replace", side_effect=_flaky_replace),
                patch("he2midi.core.config.time.sleep") as mock_sleep,
            ):
                cfg.save(cfg_path)
            self.assertEqual(attempts[0], 3)
            self.assertEqual(mock_sleep.call_count, 2)
            self.assertTrue(cfg_path.exists())

        # Once engine.stop() runs, connect_input() / open_all_ready() / _run_blocking_learn() exit without reopening
        wooting_info = HidDeviceInfo(
            b"fake://w-stop", WOOTING_VID, 0x1312, WOOTING_V2_USAGE_PAGE, 1, 2, "Wooting", "Wooting 60HE", "WSTOP"
        )
        dm = DeviceManager(
            [HidBackend(transport=FakeHidTransport(devices=[wooting_info], handles={wooting_info.path: FakeHidHandle()}))]
        )
        engine = MidiEngine(AppConfig(), midi=MockMidiOut(supports_virtual=True), device_manager=dm)
        engine.stop()
        self.assertFalse(engine.connect_input(start_threads=False))
        self.assertEqual(dm.open_all_ready(start_thread=False), [])
        self.assertEqual(dm._sessions, {})
        ok, _ = engine._run_blocking_learn(duration_sec=1.0, auto_lock_delta=0.35, force_custom_range=None)
        self.assertFalse(ok)

    def test_drunkdeer_validates_reply_opcode_b7_and_ignores_non_b7_packets(self) -> None:
        adapter = DrunkDeerAdapter()
        valid_chunks = build_drunkdeer_reply_chunks({64: 20}, include_report_id=True)
        # Verify fixture builder emits 0xB7 (not 0xB6)
        for idx, pkt in enumerate(valid_chunks):
            self.assertEqual(pkt[0], 0x04)
            self.assertEqual(pkt[1], 0xB7)
            self.assertEqual(pkt[4], idx)

        # Echoed 0xB6 poll packets or other Report ID 0x04 packets must be rejected
        echo_b6 = bytearray(valid_chunks[0])
        echo_b6[1] = 0xB6
        other_op = bytearray(valid_chunks[1])
        other_op[1] = 0xA1

        handle_bad = FakeHidHandle(on_write=lambda _pkt: [bytes(echo_b6), bytes(other_op)])
        res_bad = adapter.poll_once(handle_bad, "hid:352d:2383:DD", watched_keys=None, timestamp=1.0)
        self.assertFalse(res_bad.responded)
        self.assertEqual(res_bad.samples, [])

        # Interleaved non-0xB7 packets must be ignored without aborting valid 04 B7 chunk sequence
        interleaved = [bytes(echo_b6), valid_chunks[0], bytes(other_op), valid_chunks[1], valid_chunks[2]]
        handle_ok = FakeHidHandle(on_write=lambda _pkt: list(interleaved))
        res_ok = adapter.poll_once(handle_ok, "hid:352d:2383:DD", watched_keys=None, timestamp=2.0)
        self.assertTrue(res_ok.responded)
        self.assertEqual(len(res_ok.samples), 1)
        self.assertAlmostEqual(res_ok.samples[0].normalized, 0.5, places=4)

    def test_smart_bind_sdk_zero_baseline_and_no_stale_gamepad_seed(self) -> None:
        clock = VirtualClock(0.0)
        sdk_client = FakeWootingSdkClient(
            devices=[WootingSdkDeviceInfo(42, 0xCAFE, 0x0042, "CustomHE", "Exotic HE")]
        )
        gp_poller = FakeGamepadPoller(
            xinput={0: {"lt": 0.0, "rt": 0.0, "lx": 0.5, "ly": 0.5, "rx": 0.5, "ry": 0.5}}
        )
        dm = DeviceManager(
            [WootingSdkBackend(client=sdk_client, clock=clock), GamepadWinBackend(poller=gp_poller, clock=clock)],
            clock=clock,
        )
        engine = MidiEngine(AppConfig(), midi=MockMidiOut(supports_virtual=True), device_manager=dm, clock=clock)
        engine.connect_input(start_threads=False)

        # Cache a frozen non-zero gamepad sample before Smart Bind
        gp_poller.xinput[0]["lt"] = 0.90
        dm.set_watched_keys(None)
        dm.step_all_sessions(clock.now())
        # Release LT back to 0.0 before starting Smart Bind
        gp_poller.xinput[0]["lt"] = 0.0

        self.assertTrue(engine.begin_learn_capture(auto_lock_delta=SMART_BIND_AUTO_LOCK_DELTA, start_threads=False))
        # Stale cached gamepad LT=0.90 must NOT be seeded into capture -> moving to 0.0 does not false-lock
        dm.step_all_sessions(clock.now())
        self.assertFalse(engine.is_learn_locked())

        # Fast Wooting SDK press starting directly at 0.80 must lock immediately via zero_rest_baseline
        clock.advance(0.01)
        sdk_client.set_state(42, {0x04: 0.80})
        dm.step_all_sessions(clock.now())
        self.assertTrue(engine.is_learn_locked())
        ok, _ = engine.finish_learn_capture()
        self.assertTrue(ok)
        self.assertEqual(engine.config.active_binding.source.backend, "wooting_sdk")
        self.assertEqual(engine.config.active_binding.source.key_id, "hid:07:04")

    def test_keychron_lazy_handshake_retry_promotes_to_ready(self) -> None:
        info = HidDeviceInfo(
            b"fake://kc-lazy", 0x3434, 0x0B10, 0xFF60, 0x61, 1, "Keychron", "Keychron Q1 HE", "KC-LAZY"
        )
        # First write (initialize handshake) times out; retry during poll_once succeeds with custom firmware
        reply_batches = [
            [],
            [build_keychron_version_reply(am_version=4, custom_firmware=True)],
            build_keychron_full_replies({61: 118}),
        ]
        handle = FakeHidHandle(on_write=lambda _pkt: reply_batches.pop(0) if reply_batches else [])
        dm = DeviceManager(
            [HidBackend(transport=FakeHidTransport(devices=[info], handles={info.path: handle}))]
        )
        opened = dm.open_all_ready(start_thread=False)
        did = opened[0].device_id
        self.assertEqual(dm.get_device_status(did)[0], DeviceStatus.POLLING_STOCK_WARNING)

        dm.set_watched_keys(None)
        samples = dm.step_all_sessions(now=1.0)
        self.assertEqual(len(samples), 1)
        self.assertEqual(dm.get_device_status(did)[0], DeviceStatus.READY)
        desc = dm.get_descriptor(did)
        self.assertIsNotNone(desc)
        assert desc is not None
        self.assertEqual(desc.status, DeviceStatus.READY)

    def test_release_active_midi_before_config_reset_clears_stuck_cc_and_gate(self) -> None:
        clock = VirtualClock(0.0)
        sayo_info = HidDeviceInfo(
            b"fake://sayo-rel", 0x8089, 0x0009, 0xFF11, 1, 2, "SayoDevice", "SayoDevice O3C", "SAYO-REL"
        )
        sayo_handle = FakeHidHandle(
            on_write=lambda pkt: [build_sayo_v2_reply_packet(pkt[7], travel_um=3950, max_travel_um=3950)]
        )
        dm = DeviceManager(
            [HidBackend(transport=FakeHidTransport(devices=[sayo_info], handles={sayo_info.path: sayo_handle}), clock=clock)],
            clock=clock,
        )
        cfg = AppConfig(
            bindings=[
                BindingConfig(
                    id="primary",
                    enabled=True,
                    source=DeviceBindingRef(
                        backend="hid",
                        protocol_id="sayo_v2",
                        device_id="hid:8089:0009:SAYO-REL",
                        key_id="vendor:sayo:0",
                        raw_unit="um",
                    ),
                    dsp=DspConfig(
                        deadzone_start=0.0,
                        deadzone_end=0.0,
                        smoothing_ms=0.0,
                        max_midi_hz=0.0,
                        mode="latch",
                        cc_min=10,
                        cc_max=127,
                        gate_enabled=True,
                        gate_cc=20,
                    ),
                    midi=MidiTargetConfig(channel=2, cc_number=74),
                )
            ]
        )
        midi = MockMidiOut(supports_virtual=True)
        engine = MidiEngine(cfg, midi=midi, device_manager=dm, clock=clock)
        self.assertTrue(engine.connect_midi())
        self.assertTrue(engine.connect_input(start_threads=False))
        dm.step_all_sessions(clock.now())
        engine.tick(clock.now())
        self.assertEqual(engine.snapshot.cc_value, 127)
        self.assertEqual(engine.snapshot.gate_value, 127)

        midi.messages.clear()
        engine.release_active_midi()
        cfg.reset_to_defaults()
        engine.reset_state_after_config_reset()

        self.assertIn((2, 74, 10), [(m.channel, m.cc_number, m.value) for m in midi.messages])
        self.assertIn((2, 20, 0), [(m.channel, m.cc_number, m.value) for m in midi.messages])

    def test_gui_ui_key_tracks_secondary_banner_and_close_handles_save_error(self) -> None:
        try:
            from he2midi.gui.app import He2MidiApp
        except ImportError:  # pragma: no cover
            return

        stub = He2MidiApp.__new__(He2MidiApp)
        stub.cfg = AppConfig()
        stub._closing = False
        stub._poll_after_id = None
        stub._save_debounce_after_id = None
        stub._bind_dialog = None

        class _DummyEngine:
            def __init__(self) -> None:
                self.snapshot = MidiEngine(AppConfig(), midi=MockMidiOut(), device_manager=DeviceManager([])).snapshot
                self.stopped = False

            def stop(self) -> None:
                self.stopped = True

        eng = _DummyEngine()
        stub.engine = eng  # type: ignore[assignment]
        key_none = stub._build_device_ui_key(None)
        banner = DiagnosticBanner("warning", DeviceStatus.BUSY_IN_USE, "Device Busy", "Secondary busy")
        key_banner = stub._build_device_ui_key(banner)
        self.assertNotEqual(key_none, key_banner)

        # _on_close() must still stop engine and destroy window when cfg.save() raises OSError
        destroyed = [False]
        tray_stopped = [False]
        stub._tray = type("_T", (), {"stop": lambda _self: tray_stopped.__setitem__(0, True)})()  # type: ignore[assignment]
        stub.destroy = lambda: destroyed.__setitem__(0, True)  # type: ignore[method-assign]
        stub.cfg = type("_FailCfg", (), {"save": lambda _self: (_ for _ in ()).throw(PermissionError("locked"))})()  # type: ignore[assignment]
        stub._on_close()
        self.assertTrue(tray_stopped[0])
        self.assertTrue(eng.stopped)
        self.assertTrue(destroyed[0])

    def test_wooting_sdk_backend_close_resets_probed_for_rediscovery(self) -> None:
        sdk_client = FakeWootingSdkClient(
            devices=[WootingSdkDeviceInfo(1, WOOTING_VID, 0x1312, "Wooting", "Wooting 60HE (SDK)")]
        )
        backend = WootingSdkBackend(client=sdk_client)
        self.assertEqual(len(backend.discover()), 1)
        self.assertEqual(sdk_client.init_calls, 1)

        backend.close()
        self.assertFalse(backend._probed)
        self.assertFalse(backend.is_available)
        self.assertEqual(sdk_client.uninit_calls, 1)

        # Subsequent discover() must re-initialise and find devices again
        descs_after = backend.discover()
        self.assertEqual(len(descs_after), 1)
        self.assertEqual(sdk_client.init_calls, 2)


if __name__ == "__main__":
    unittest.main()
