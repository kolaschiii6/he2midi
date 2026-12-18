"""Milestone 2.5 tests: Optional Tier 2 Wooting Analog SDK bridge, deduplication, --no-wooting-sdk, and packaging."""

from __future__ import annotations

import ctypes
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

from he2midi.cli import _parse_args, run_diagnose_command
from he2midi.core.config import AppConfig, BackendConfig
from he2midi.core.diagnostics import collect_diagnostics_report
from he2midi.core.engine import MidiEngine
from he2midi.core.inputs.base import DeviceStatus, TransportMode
from he2midi.core.inputs.hid_backend import HidBackend
from he2midi.core.inputs.hid_protocols.wooting import (
    WOOTING_V2_USAGE_PAGE,
    WOOTING_VID,
)
from he2midi.core.inputs.hid_transport import HidDeviceInfo
from he2midi.core.inputs.manager import DeviceManager, create_default_device_manager
from he2midi.core.inputs.wooting_sdk import (
    WOOTING_RESULT_DEVICE_DISCONNECTED,
    WOOTING_RESULT_FUNCTION_NOT_FOUND,
    CtypesWootingSdkClient,
    WootingSdkBackend,
    WootingSdkDeviceInfo,
    WootingSdkError,
    _PE_MACHINE_AMD64,
    _PE_MACHINE_I386,
    _WootingAnalogDeviceInfoFFI,
    default_sdk_search_paths,
    find_host_sdk_library,
    is_compatible_binary,
    read_pe_machine,
)

try:
    from tests.fakes import FakeHidTransport, FakeWootingSdkClient, MockMidiOut
except ImportError:  # pragma: no cover
    from fakes import FakeHidTransport, FakeWootingSdkClient, MockMidiOut  # type: ignore[no-redef]

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_minimal_pe(machine: int) -> bytes:
    """Construct a minimal valid DOS + PE header with the requested COFF Machine word."""
    pe_offset = 0x80
    buf = bytearray(pe_offset + 16)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 60, pe_offset)
    buf[pe_offset : pe_offset + 4] = b"PE\x00\x00"
    struct.pack_into("<H", buf, pe_offset + 4, machine)
    return bytes(buf)


class TestWootingSdkProbingAndBinaryChecks(unittest.TestCase):
    def test_default_search_paths_are_platform_specific_and_exclude_meipass(self) -> None:
        win_paths = default_sdk_search_paths(
            target_platform="win32",
            env={"ProgramFiles": r"C:\Program Files", "SystemRoot": r"C:\Windows"},
        )
        self.assertTrue(any("WootingAnalogPlugins" in str(p) for p in win_paths))
        self.assertTrue(all(str(p).endswith("wooting_analog_wrapper.dll") for p in win_paths))

        linux_paths = default_sdk_search_paths(target_platform="linux", env={})
        self.assertTrue(any(str(p).endswith("libwooting_analog_wrapper.so") for p in linux_paths))

        mac_paths = default_sdk_search_paths(target_platform="darwin", env={})
        self.assertTrue(any(str(p).endswith("libwooting_analog_wrapper.dylib") for p in mac_paths))

        with tempfile.TemporaryDirectory() as tmp:
            bundle_dir = Path(tmp) / "meipass"
            bundle_dir.mkdir()
            bundled_dll = bundle_dir / "wooting_analog_wrapper.dll"
            bundled_dll.write_bytes(_make_minimal_pe(_PE_MACHINE_AMD64))

            with patch.object(sys, "_MEIPASS", str(bundle_dir), create=True):
                found = find_host_sdk_library([bundled_dll], target_platform="win32")
                self.assertIsNone(found)
                env_paths = default_sdk_search_paths(
                    target_platform="win32",
                    env={"WOOTING_ANALOG_SDK_PATH": str(bundled_dll)},
                )
                self.assertNotIn(bundled_dll, env_paths)

    def test_pe_machine_and_64bit_compatibility_checks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            amd64_dll = Path(tmp) / "amd64.dll"
            i386_dll = Path(tmp) / "i386.dll"
            bad_dll = Path(tmp) / "corrupt.dll"

            amd64_dll.write_bytes(_make_minimal_pe(_PE_MACHINE_AMD64))
            i386_dll.write_bytes(_make_minimal_pe(_PE_MACHINE_I386))
            bad_dll.write_bytes(b"NOT_A_PE_FILE")

            self.assertEqual(read_pe_machine(amd64_dll), _PE_MACHINE_AMD64)
            self.assertEqual(read_pe_machine(i386_dll), _PE_MACHINE_I386)
            self.assertIsNone(read_pe_machine(bad_dll))

            with patch("he2midi.core.inputs.wooting_sdk.is_64bit_process", return_value=True), patch(
                "he2midi.core.inputs.wooting_sdk._expected_windows_pe_machine",
                return_value=_PE_MACHINE_AMD64,
            ):
                ok_amd64, _ = is_compatible_binary(amd64_dll, target_platform="win32")
                self.assertTrue(ok_amd64)

                ok_i386, reason_i386 = is_compatible_binary(i386_dll, target_platform="win32")
                self.assertFalse(ok_i386)
                self.assertIn("Architecture mismatch", reason_i386)

                ok_bad, _ = is_compatible_binary(bad_dll, target_platform="win32")
                self.assertFalse(ok_bad)

            with patch("he2midi.core.inputs.wooting_sdk.is_64bit_process", return_value=False):
                ok_32proc, reason_32proc = is_compatible_binary(amd64_dll, target_platform="win32")
                self.assertFalse(ok_32proc)
                self.assertIn("64-bit", reason_32proc)

    def test_ctypes_client_validates_abi_symbols_before_initialise(self) -> None:
        class _IncompleteLib:
            def wooting_analog_initialise(self) -> int:
                raise AssertionError("initialise must not be called when ABI exports are missing")

        with tempfile.TemporaryDirectory() as tmp:
            dll = Path(tmp) / "wooting_analog_wrapper.dll"
            dll.write_bytes(_make_minimal_pe(_PE_MACHINE_AMD64))
            client = CtypesWootingSdkClient(
                search_paths=[dll],
                loader=lambda _path: _IncompleteLib(),
                target_platform="win32",
            )
            with patch("he2midi.core.inputs.wooting_sdk.is_compatible_binary", return_value=(True, "")):
                with self.assertRaises(WootingSdkError) as ctx:
                    client.initialise()
                self.assertEqual(ctx.exception.code, WOOTING_RESULT_FUNCTION_NOT_FOUND)
                self.assertFalse(client.is_initialised)

    def test_ctypes_client_full_lifecycle_with_mock_cdll(self) -> None:
        dev_struct = _WootingAnalogDeviceInfoFFI(
            vendor_id=0x1234,
            product_id=0x5678,
            manufacturer_name=b"AcmeHE",
            device_name=b"Acme Analog 75",
            device_id=0xAABBCCDD11223344,
            device_type=1,
        )

        class _FakeFn:
            def __init__(self, impl):
                self.argtypes = None
                self.restype = None
                self._impl = impl

            def __call__(self, *args):
                return self._impl(*args)

        state = {"init": False, "mode": None, "uninit": False}

        class _MockCDLL:
            def __init__(self) -> None:
                self.wooting_analog_initialise = _FakeFn(self._init)
                self.wooting_analog_uninitialise = _FakeFn(self._uninit)
                self.wooting_analog_set_keycode_mode = _FakeFn(self._set_mode)
                self.wooting_analog_get_connected_devices_info = _FakeFn(self._get_devs)
                self.wooting_analog_read_full_buffer_device = _FakeFn(self._read_buf)

            def _init(self) -> int:
                state["init"] = True
                return 1

            def _uninit(self) -> int:
                state["uninit"] = True
                return 1

            def _set_mode(self, mode: int) -> int:
                state["mode"] = mode
                return 1

            def _get_devs(self, buf, _max_len: int) -> int:
                buf[0] = ctypes.pointer(dev_struct)
                return 1

            def _read_buf(self, codes, vals, _max_len: int, _dev_id) -> int:
                codes[0] = 0x04  # A
                vals[0] = 0.75
                codes[1] = 0xE0  # Left Ctrl
                vals[1] = 0.50
                return 2

        with tempfile.TemporaryDirectory() as tmp:
            dll = Path(tmp) / "wooting_analog_wrapper.dll"
            dll.write_bytes(_make_minimal_pe(_PE_MACHINE_AMD64))
            client = CtypesWootingSdkClient(
                search_paths=[dll],
                loader=lambda _path: _MockCDLL(),
                target_platform="win32",
            )
            with patch("he2midi.core.inputs.wooting_sdk.is_compatible_binary", return_value=(True, "")):
                self.assertEqual(client.initialise(), 1)
                self.assertTrue(client.is_initialised)
                self.assertEqual(state["mode"], 0)
                devs = client.get_connected_devices()
                self.assertEqual(len(devs), 1)
                self.assertEqual(devs[0].vendor_id, 0x1234)
                self.assertEqual(devs[0].device_name, "Acme Analog 75")
                readings = client.read_full_buffer_device(devs[0].device_id)
                self.assertAlmostEqual(readings[0x04], 0.75, places=4)
                self.assertAlmostEqual(readings[0xE0], 0.50, places=4)
                client.uninitialise()
                self.assertFalse(client.is_initialised)
                self.assertTrue(state["uninit"])


class TestWootingSdkDeduplicationAndEngineIntegration(unittest.TestCase):
    def test_tier2_strictly_deduplicates_tier1_vid_pid_but_keeps_exotic_boards(self) -> None:
        wooting_hid = HidDeviceInfo(
            path=b"fake://wooting_v2",
            vendor_id=WOOTING_VID,
            product_id=0x1312,
            usage_page=WOOTING_V2_USAGE_PAGE,
            usage=0x01,
            interface_number=2,
            manufacturer_string="Wooting",
            product_string="Wooting 60HE",
            serial_number="SN60HE",
        )
        transport = FakeHidTransport(devices=[wooting_hid])
        hid_backend = HidBackend(transport=transport)

        sdk_client = FakeWootingSdkClient(
            devices=[
                # Duplicate of Tier 1 Wooting 60HE -> MUST be filtered out
                WootingSdkDeviceInfo(
                    device_id=1,
                    vendor_id=WOOTING_VID,
                    product_id=0x1312,
                    manufacturer_name="Wooting",
                    device_name="Wooting 60HE (SDK)",
                ),
                # Third-party board via custom Wooting SDK plugin -> MUST be exposed
                WootingSdkDeviceInfo(
                    device_id=2,
                    vendor_id=0xCAFE,
                    product_id=0x0042,
                    manufacturer_name="CustomHE",
                    device_name="Exotic HE 65",
                ),
            ]
        )
        sdk_backend = WootingSdkBackend(client=sdk_client)
        dm = DeviceManager(backends=[hid_backend, sdk_backend])

        discovered = dm.discover_all()
        self.assertEqual(len(discovered), 2)
        self.assertEqual(discovered[0].backend, "hid")
        self.assertEqual(discovered[0].protocol_id, "wooting_v2")
        self.assertEqual(discovered[1].backend, "wooting_sdk")
        self.assertEqual(discovered[1].vendor_id, 0xCAFE)
        self.assertEqual(discovered[1].product_name, "Exotic HE 65")
        self.assertEqual(discovered[1].transport_mode, TransportMode.SDK)

        dm.close_all()
        self.assertEqual(sdk_client.uninit_calls, 1)

    def test_tier2_end_to_end_midi_cc_release_and_disconnect_safe_release(self) -> None:
        now = [10.0]

        def clock() -> float:
            return now[0]

        sdk_client = FakeWootingSdkClient(
            devices=[
                WootingSdkDeviceInfo(
                    device_id=99,
                    vendor_id=0xCAFE,
                    product_id=0x0042,
                    manufacturer_name="CustomHE",
                    device_name="Exotic HE 65",
                )
            ]
        )
        sdk_backend = WootingSdkBackend(client=sdk_client, clock=clock)
        dm = DeviceManager(backends=[sdk_backend], clock=clock)
        midi = MockMidiOut()
        cfg = AppConfig()
        cfg.active_binding.dsp.smoothing_ms = 0.0
        cfg.active_binding.dsp.deadzone_start = 0.0
        cfg.active_binding.dsp.deadzone_end = 0.0
        cfg.active_binding.source.backend = "wooting_sdk"
        cfg.active_binding.source.protocol_id = "wooting_sdk"
        cfg.active_binding.source.key_id = "hid:07:e0"  # Left Ctrl

        engine = MidiEngine(cfg, midi=midi, device_manager=dm, clock=clock)
        self.assertTrue(engine.connect_midi())
        self.assertTrue(engine.connect_input(start_threads=False))

        # Press Left Ctrl to 80%
        sdk_client.push_frame(99, {0xE0: 0.80})
        dm.step_all_sessions(now=now[0])
        engine.tick(now=now[0])
        self.assertGreaterEqual(engine.snapshot.cc_value, 95)

        # Release key (disappears from SDK active key buffer) -> explicit 0.0 release
        now[0] += 0.01
        sdk_client.push_frame(99, {})
        dm.step_all_sessions(now=now[0])
        engine.tick(now=now[0])
        self.assertEqual(engine.snapshot.cc_value, 0)

        # Press again to 100%, then disconnect mid-press -> safe release CC 0
        now[0] += 0.01
        sdk_client.push_frame(99, {0xE0: 1.0})
        dm.step_all_sessions(now=now[0])
        engine.tick(now=now[0])
        self.assertEqual(engine.snapshot.cc_value, 127)

        now[0] += 0.01
        sdk_client.push_error(
            99,
            WootingSdkError(
                "Disconnected",
                code=WOOTING_RESULT_DEVICE_DISCONNECTED,
                status=DeviceStatus.DISCONNECTED,
            ),
        )
        dm.step_all_sessions(now=now[0])
        engine.tick(now=now[0])
        self.assertEqual(engine.snapshot.cc_value, 0)
        self.assertEqual(engine.snapshot.device_status, DeviceStatus.DISCONNECTED)
        self.assertEqual(midi.messages[-1].value, 0)

    def test_backend_caches_unavailable_probe_and_supports_disable_toggle(self) -> None:
        sdk_client = FakeWootingSdkClient(
            init_error=WootingSdkError("Not installed", status=DeviceStatus.DISCONNECTED)
        )
        backend = WootingSdkBackend(client=sdk_client)
        self.assertEqual(sdk_client.init_calls, 0)
        self.assertEqual(backend.discover(), [])
        self.assertEqual(sdk_client.init_calls, 1)
        # Second discover does not re-probe a failed host installation
        self.assertEqual(backend.discover(), [])
        self.assertEqual(sdk_client.init_calls, 1)
        self.assertFalse(backend.is_available)

        dm_enabled = create_default_device_manager(BackendConfig(enable_wooting_sdk=True))
        self.assertIsNotNone(dm_enabled.get_backend("wooting_sdk"))
        self.assertEqual(dm_enabled.get_backend_tier("wooting_sdk"), 2)

        dm_disabled = create_default_device_manager(BackendConfig(enable_wooting_sdk=False))
        self.assertIsNone(dm_disabled.get_backend("wooting_sdk"))


class TestNoWootingSdkFlagAndPackagingInvariants(unittest.TestCase):
    def test_cli_no_wooting_sdk_flag_and_diagnose_output(self) -> None:
        args1 = _parse_args(["--no-wooting-sdk"])
        self.assertTrue(args1.no_wooting_sdk)

        args2 = _parse_args(["diagnose", "--no-wooting-sdk", "--json"])
        self.assertEqual(args2.command, "diagnose")
        self.assertTrue(args2.sub_no_wooting_sdk)
        self.assertTrue(args2.as_json)

        args3 = _parse_args(["devices", "--no-wooting-sdk"])
        self.assertEqual(args3.command, "devices")
        self.assertTrue(args3.sub_no_wooting_sdk)

        transport = FakeHidTransport(devices=[])
        dm = DeviceManager(backends=[HidBackend(transport=transport)])
        midi = MockMidiOut()
        report = collect_diagnostics_report(dm, midi, hid_transport=transport)
        self.assertIn("wooting_sdk", report)
        self.assertFalse(report["wooting_sdk"]["enabled"])

        buf = io.StringIO()
        rc = run_diagnose_command(device_manager=dm, midi=midi, hid_transport=transport, stream=buf)
        self.assertEqual(rc, 0)
        self.assertIn("Wooting SDK : disabled", buf.getvalue())

        sdk_client = FakeWootingSdkClient(devices=[], library_path="/usr/local/lib/libwooting_analog_wrapper.so")
        dm_with_sdk = DeviceManager(backends=[HidBackend(transport=transport), WootingSdkBackend(client=sdk_client)])
        buf2 = io.StringIO()
        rc2 = run_diagnose_command(device_manager=dm_with_sdk, midi=midi, hid_transport=transport, stream=buf2)
        self.assertEqual(rc2, 0)
        self.assertIn("Wooting SDK : active", buf2.getvalue())

        buf_json = io.StringIO()
        rc3 = run_diagnose_command(
            as_json=True,
            device_manager=dm_with_sdk,
            midi=midi,
            hid_transport=transport,
            stream=buf_json,
        )
        self.assertEqual(rc3, 0)
        parsed = json.loads(buf_json.getvalue())
        self.assertTrue(parsed["wooting_sdk"]["available"])

    def test_packaging_specs_assets_and_pyproject_guardrails(self) -> None:
        icon_ico = REPO_ROOT / "assets" / "icon.ico"
        icon_png = REPO_ROOT / "assets" / "icon.png"
        self.assertTrue(icon_ico.is_file(), "assets/icon.ico must exist")
        self.assertTrue(icon_png.is_file(), "assets/icon.png must exist")
        self.assertEqual(icon_png.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")

        build_script = (REPO_ROOT / "build_exe.ps1").read_text(encoding="utf-8")
        self.assertIn("--noupx", build_script)
        self.assertIn("--icon assets/icon.ico", build_script)
        self.assertIn("assets/icon.ico;assets", build_script)
        self.assertIn("assets/icon.png;assets", build_script)
        for mod in ("pytest", "_pytest", "tests", "rtmidi"):
            self.assertIn(f"--exclude-module {mod}", build_script)
        self.assertIn("diagnose --json", build_script)

        # If generated local .spec files exist, confirm they are not stale
        for spec_name in ("he2midi.spec", "he2midi-cli.spec"):
            spec_path = REPO_ROOT / spec_name
            if spec_path.is_file():
                spec_text = spec_path.read_text(encoding="utf-8")
                self.assertIn("assets/icon.ico", spec_text)
                self.assertIn("upx=False", spec_text)
                self.assertIn("'pytest'", spec_text)
                self.assertIn("'rtmidi'", spec_text)
                self.assertNotIn("wooting_analog_wrapper", spec_text)

        release_yml = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertIn("pytest", release_yml)
        self.assertIn("he2midi-cli.exe diagnose", release_yml)

        pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn("python-rtmidi>=1.5.8; sys_platform != 'win32'", pyproject)


if __name__ == "__main__":
    unittest.main()
