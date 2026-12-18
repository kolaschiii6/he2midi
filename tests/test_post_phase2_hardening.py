"""Focused regression tests for Post-Phase 2 Hardening (Phases A-C)."""

from __future__ import annotations

import errno
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from he2midi.core.inputs.base import DeviceBackendError, DeviceBusyError, DeviceStatus
from he2midi.core.inputs.hid_backend import HidBackend
from he2midi.core.inputs.hid_protocols import (
    DrunkDeerAdapter,
    KeychronAdapter,
    MadlionsAdapter,
    NuPhyAdapter,
    PollResult,
    RazerHidAdapter,
    SayoV2Adapter,
)
from he2midi.core.inputs.hid_protocols.base import DEFAULT_POLL_TIMEOUT_MS
from he2midi.core.inputs.hid_protocols.keychron import (
    KEYCHRON_HANDSHAKE_TIMEOUT_MS,
    LAYOUT_KEYCHRON_K2_HE_ISO,
    LAYOUT_KEYCHRON_Q1_HE_ISO,
    LAYOUT_LEMOKEY_P1_HE_ISO,
)
from he2midi.core.inputs.hid_protocols.wooting import WOOTING_V2_USAGE_PAGE, WOOTING_VID
from he2midi.core.inputs.hid_transport import HidDeviceInfo
from he2midi.core.inputs.keycodes import SC
from he2midi.core.inputs.manager import DeviceManager
from he2midi.core.inputs.wooting_sdk import (
    WootingSdkBackend,
    WootingSdkDeviceInfo,
)

try:
    from tests.fakes import FakeHidHandle, FakeHidTransport, FakeWootingSdkClient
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
    from fakes import FakeHidHandle, FakeHidTransport, FakeWootingSdkClient  # type: ignore[no-redef]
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
            usage=0x0002,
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
            (0x0001, 0x0002, True),   # Generic Desktop non-keyboard usage
            (0xFF00, 0x0001, True),   # Vendor-defined page
            (0x0001, 0x0006, False),  # Standard Keyboard (excluded)
            (0x0001, 0x0007, False),  # Standard Keypad (excluded)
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
        v2_info = HidDeviceInfo(b"fake://rz-v2", 0x1532, 0x0266, 0x0001, 0x0002, 1, "Razer", "Huntsman V2", "RZ-V2")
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

        # macOS: OSError("open failed") -> PERMISSION_DENIED with Input Monitoring guidance
        info_mac = _make_info(b"IOService:/AppleUSB/hid0")
        backend_mac = HidBackend(
            transport=FakeHidTransport(
                devices=[info_mac],
                handles={info_mac.path: OSError("open failed")},
            ),
            platform="darwin",
        )
        sess_mac = backend_mac.create_session(backend_mac.discover()[0])
        with self.assertRaises(DeviceBackendError) as ctx_mac:
            sess_mac.open_handle(lambda _s: None, lambda _d, _st, _m: None)
        self.assertEqual(ctx_mac.exception.status, DeviceStatus.PERMISSION_DENIED)
        self.assertIn("input monitoring", str(ctx_mac.exception).lower())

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

        # 2) Scale-independent 8-bit report[7] / 200.0 (when report[6] == 0 and 0 < report[7] <= 200)
        pkt_8bit = build_nuphy_report(0x0004, value_u16=400, travel_u16=100, max_travel_u16=0)
        s_8bit = unknown.parse_input_report(pkt_8bit, "hid:19f5:6199:NP", timestamp=2.0)
        self.assertAlmostEqual(s_8bit[0].normalized, 0.5, places=4)
        self.assertEqual(s_8bit[0].raw_unit, "norm")

        # 3) 1600-scale bytes 4..5 does NOT clamp at 50% (800 / 1600.0 == 0.5, not 1.0!)
        pkt_1600 = build_nuphy_report(0x0004, value_u16=800, travel_u16=0, max_travel_u16=0)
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


if __name__ == "__main__":
    unittest.main()
