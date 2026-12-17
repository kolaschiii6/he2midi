"""Optional Tier 2 Wooting Analog SDK bridge (ctypes, host-installed DLL/SO/DYLIB only).

Security, UX, and packaging guardrails:
  - NEVER bundle wooting_analog_wrapper.dll/.so/.dylib inside he2midi or PyInstaller builds.
  - Probe only host-installed system locations (and optional WOOTING_ANALOG_SDK_PATH override).
  - Verify 64-bit process & matching binary architecture (PE Machine header on Windows) before loading.
  - Validate required C ABI exports before calling wooting_analog_initialise().
  - Strictly secondary (Tier 2): DeviceManager deduplicates any VID/PID already handled by Tier 1.
  - Can be disabled via config (`backends.enable_wooting_sdk = False`) or `--no-wooting-sdk`.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import platform
import struct
import sys
import threading
import time
from typing import Any, Callable, Protocol, Sequence

from .base import (
    AnalogInputBackend,
    AnalogSample,
    DeviceBackendError,
    DeviceSession,
    DeviceStatus,
    InputDeviceDescriptor,
    SampleCallback,
    StatusCallback,
    TransportMode,
)
from .keycodes import analogsense_scancode_to_key_id

# Wooting Analog SDK C API enums / result codes
WOOTING_KEYCODE_MODE_HID = 0

WOOTING_RESULT_OK = 1
WOOTING_RESULT_UNINITIALIZED = -2000
WOOTING_RESULT_NO_DEVICES = -1999
WOOTING_RESULT_NO_PLUGINS = -1998
WOOTING_RESULT_FUNCTION_NOT_FOUND = -1997
WOOTING_RESULT_INVALID_ARGUMENT = -1996
WOOTING_RESULT_NOT_AVAILABLE = -1995
WOOTING_RESULT_INCOMPATIBLE_VERSION = -1994
WOOTING_RESULT_DEVICE_DISCONNECTED = -1993

_PE_MACHINE_AMD64 = 0x8664
_PE_MACHINE_ARM64 = 0xAA64
_PE_MACHINE_I386 = 0x014C

_REQUIRED_ABI_SYMBOLS: tuple[str, ...] = (
    "wooting_analog_initialise",
    "wooting_analog_uninitialise",
    "wooting_analog_set_keycode_mode",
    "wooting_analog_get_connected_devices_info",
)


class WootingSdkError(DeviceBackendError):
    """Raised on Wooting Analog SDK load, ABI, init, or read failures."""

    def __init__(
        self,
        message: str,
        *,
        code: int | None = None,
        status: DeviceStatus = DeviceStatus.ERROR,
    ) -> None:
        super().__init__(message, status=status)
        self.code = code


@dataclass(frozen=True)
class WootingSdkDeviceInfo:
    """Managed representation of WootingAnalog_DeviceInfo_FFI."""

    device_id: int
    vendor_id: int
    product_id: int
    manufacturer_name: str
    device_name: str
    device_type: int = 1  # 1=Keyboard, 2=Keypad, 3=Other


class _WootingAnalogDeviceInfoFFI(ctypes.Structure):
    """Exact C ABI layout of WootingAnalog_DeviceInfo_FFI."""

    _fields_ = [
        ("vendor_id", ctypes.c_uint16),
        ("product_id", ctypes.c_uint16),
        ("manufacturer_name", ctypes.c_char_p),
        ("device_name", ctypes.c_char_p),
        ("device_id", ctypes.c_uint64),
        ("device_type", ctypes.c_int),
    ]


class WootingSdkClient(Protocol):
    """Abstract client over the host Wooting Analog SDK (mockable in tests)."""

    @property
    def library_path(self) -> str: ...

    @property
    def is_initialised(self) -> bool: ...

    def initialise(self) -> int: ...

    def uninitialise(self) -> None: ...

    def get_connected_devices(self) -> list[WootingSdkDeviceInfo]: ...

    def read_full_buffer_device(self, device_id: int, max_keys: int = 64) -> dict[int, float]: ...


def is_64bit_process() -> bool:
    """Return True when the current Python interpreter is 64-bit."""
    return struct.calcsize("P") == 8


def _expected_windows_pe_machine() -> int:
    arch = (platform.machine() or "").lower()
    if arch in ("arm64", "aarch64"):
        return _PE_MACHINE_ARM64
    return _PE_MACHINE_AMD64


def read_pe_machine(path: Path) -> int | None:
    """Read the COFF Machine field from a Windows PE DLL header without loading the DLL."""
    try:
        with path.open("rb") as fh:
            dos = fh.read(64)
            if len(dos) < 64 or dos[:2] != b"MZ":
                return None
            pe_offset = struct.unpack_from("<I", dos, 60)[0]
            if pe_offset <= 0 or pe_offset > 16 * 1024 * 1024:
                return None
            fh.seek(pe_offset)
            pe_hdr = fh.read(6)
            if len(pe_hdr) < 6 or pe_hdr[:4] != b"PE\x00\x00":
                return None
            return int(struct.unpack_from("<H", pe_hdr, 4)[0])
    except OSError:
        return None


def is_compatible_binary(path: Path, *, target_platform: str | None = None) -> tuple[bool, str]:
    """Check process bitness and (on Windows) DLL PE machine architecture before ctypes load."""
    if not is_64bit_process():
        return False, "Wooting Analog SDK bridge requires a 64-bit Python/he2midi process."

    plat = target_platform if target_platform is not None else sys.platform
    if plat == "win32":
        machine = read_pe_machine(path)
        if machine is None:
            return False, f"Invalid or unreadable PE binary: {path}"
        expected = _expected_windows_pe_machine()
        if machine != expected:
            return (
                False,
                f"Architecture mismatch for {path.name} "
                f"(found PE machine 0x{machine:04x}, expected 0x{expected:04x}).",
            )
    return True, ""


def _is_inside_bundle_dir(path: Path) -> bool:
    """Reject libraries placed inside PyInstaller _MEIPASS to enforce zero bundled binaries."""
    meipass = getattr(sys, "_MEIPASS", None)
    if not meipass:
        return False
    try:
        resolved_path = path.resolve()
        resolved_meipass = Path(meipass).resolve()
        return resolved_meipass in resolved_path.parents or resolved_path == resolved_meipass
    except OSError:
        return False


def default_sdk_search_paths(
    *,
    target_platform: str | None = None,
    env: dict[str, str] | None = None,
) -> list[Path]:
    """Return host-installed candidate paths for wooting_analog_wrapper (never bundled paths)."""
    plat = target_platform if target_platform is not None else sys.platform
    env_map = env if env is not None else dict(os.environ)
    candidates: list[Path] = []

    override = (env_map.get("WOOTING_ANALOG_SDK_PATH") or "").strip()
    if override:
        override_path = Path(override)
        if override_path.is_dir():
            lib_name = (
                "wooting_analog_wrapper.dll"
                if plat == "win32"
                else (
                    "libwooting_analog_wrapper.dylib"
                    if plat == "darwin"
                    else "libwooting_analog_wrapper.so"
                )
            )
            candidates.append(override_path / lib_name)
        else:
            candidates.append(override_path)

    if plat == "win32":
        program_files = env_map.get("ProgramFiles") or r"C:\Program Files"
        system_root = env_map.get("SystemRoot") or r"C:\Windows"
        local_appdata = env_map.get("LOCALAPPDATA") or ""

        candidates.append(Path(program_files) / "WootingAnalogPlugins" / "wooting_analog_wrapper.dll")
        candidates.append(Path(program_files) / "wooting-analog-sdk" / "wooting_analog_wrapper.dll")
        if local_appdata:
            candidates.append(Path(local_appdata) / "Programs" / "WootingAnalogPlugins" / "wooting_analog_wrapper.dll")
        candidates.append(Path(system_root) / "System32" / "wooting_analog_wrapper.dll")
    elif plat == "darwin":
        home = Path.home()
        candidates.extend(
            [
                Path("/usr/local/lib/libwooting_analog_wrapper.dylib"),
                Path("/opt/homebrew/lib/libwooting_analog_wrapper.dylib"),
                Path("/Library/Application Support/WootingAnalogPlugins/libwooting_analog_wrapper.dylib"),
                home / "Library" / "Application Support" / "WootingAnalogPlugins" / "libwooting_analog_wrapper.dylib",
            ]
        )
    else:
        home = Path.home()
        candidates.extend(
            [
                Path("/usr/local/lib/libwooting_analog_wrapper.so"),
                Path("/usr/lib/libwooting_analog_wrapper.so"),
                Path("/usr/lib64/libwooting_analog_wrapper.so"),
                home / ".local" / "lib" / "libwooting_analog_wrapper.so",
            ]
        )

    # Deduplicate preserving order and exclude any bundled PyInstaller directory
    seen: set[str] = set()
    filtered: list[Path] = []
    for p in candidates:
        if _is_inside_bundle_dir(p):
            continue
        key = str(p).lower() if plat == "win32" else str(p)
        if key not in seen:
            seen.add(key)
            filtered.append(p)
    return filtered


def find_host_sdk_library(
    search_paths: Sequence[Path] | None = None,
    *,
    target_platform: str | None = None,
) -> Path | None:
    """Locate an existing host-installed wooting_analog_wrapper library, or return None."""
    paths = list(search_paths) if search_paths is not None else default_sdk_search_paths(target_platform=target_platform)
    for candidate in paths:
        if _is_inside_bundle_dir(candidate):
            continue
        try:
            if candidate.is_file():
                return candidate
        except OSError:
            continue
    return None


class CtypesWootingSdkClient:
    """Safe ctypes wrapper around a host-installed wooting_analog_wrapper library."""

    def __init__(
        self,
        *,
        search_paths: Sequence[Path] | None = None,
        loader: Callable[[str], Any] | None = None,
        target_platform: str | None = None,
    ) -> None:
        self._search_paths = list(search_paths) if search_paths is not None else None
        self._loader = loader if loader is not None else ctypes.CDLL
        self._target_platform = target_platform if target_platform is not None else sys.platform
        self._lib: Any = None
        self._library_path: str = ""
        self._initialised: bool = False
        self._has_device_buffer_fn: bool = False
        self._lock = threading.Lock()

    @property
    def library_path(self) -> str:
        return self._library_path

    @property
    def is_initialised(self) -> bool:
        return self._initialised

    def _load_library(self) -> Any:
        if self._lib is not None:
            return self._lib

        lib_path = find_host_sdk_library(
            search_paths=self._search_paths,
            target_platform=self._target_platform,
        )
        if lib_path is None:
            raise WootingSdkError(
                "Host Wooting Analog SDK library not installed.",
                status=DeviceStatus.DISCONNECTED,
            )

        ok, reason = is_compatible_binary(lib_path, target_platform=self._target_platform)
        if not ok:
            raise WootingSdkError(reason, status=DeviceStatus.ERROR)

        try:
            lib = self._loader(str(lib_path))
        except OSError as exc:
            raise WootingSdkError(
                f"Failed to load Wooting Analog SDK ({lib_path.name}): {exc}",
                status=DeviceStatus.ERROR,
            ) from exc

        for symbol in _REQUIRED_ABI_SYMBOLS:
            if not hasattr(lib, symbol):
                raise WootingSdkError(
                    f"Wooting Analog SDK library {lib_path.name} is missing required symbol '{symbol}'.",
                    code=WOOTING_RESULT_FUNCTION_NOT_FOUND,
                    status=DeviceStatus.ERROR,
                )

        has_dev_buf = hasattr(lib, "wooting_analog_read_full_buffer_device")
        has_global_buf = hasattr(lib, "wooting_analog_read_full_buffer")
        if not has_dev_buf and not has_global_buf:
            raise WootingSdkError(
                f"Wooting Analog SDK library {lib_path.name} lacks read_full_buffer exports.",
                code=WOOTING_RESULT_FUNCTION_NOT_FOUND,
                status=DeviceStatus.ERROR,
            )

        # Configure C ABI signatures explicitly to prevent ctypes type corruption
        lib.wooting_analog_initialise.argtypes = []
        lib.wooting_analog_initialise.restype = ctypes.c_int

        lib.wooting_analog_uninitialise.argtypes = []
        lib.wooting_analog_uninitialise.restype = ctypes.c_int

        lib.wooting_analog_set_keycode_mode.argtypes = [ctypes.c_int]
        lib.wooting_analog_set_keycode_mode.restype = ctypes.c_int

        lib.wooting_analog_get_connected_devices_info.argtypes = [
            ctypes.POINTER(ctypes.POINTER(_WootingAnalogDeviceInfoFFI)),
            ctypes.c_uint,
        ]
        lib.wooting_analog_get_connected_devices_info.restype = ctypes.c_int

        if has_dev_buf:
            lib.wooting_analog_read_full_buffer_device.argtypes = [
                ctypes.POINTER(ctypes.c_uint16),
                ctypes.POINTER(ctypes.c_float),
                ctypes.c_uint,
                ctypes.c_uint64,
            ]
            lib.wooting_analog_read_full_buffer_device.restype = ctypes.c_int
        else:
            lib.wooting_analog_read_full_buffer.argtypes = [
                ctypes.POINTER(ctypes.c_uint16),
                ctypes.POINTER(ctypes.c_float),
                ctypes.c_uint,
            ]
            lib.wooting_analog_read_full_buffer.restype = ctypes.c_int

        self._lib = lib
        self._library_path = str(lib_path)
        self._has_device_buffer_fn = has_dev_buf
        return lib

    def initialise(self) -> int:
        with self._lock:
            if self._initialised:
                return 0
            lib = self._load_library()
            rc = int(lib.wooting_analog_initialise())
            if rc < 0:
                raise WootingSdkError(
                    f"wooting_analog_initialise() failed with code {rc}.",
                    code=rc,
                    status=DeviceStatus.ERROR,
                )
            try:
                mode_rc = int(lib.wooting_analog_set_keycode_mode(WOOTING_KEYCODE_MODE_HID))
                if mode_rc < 0 and mode_rc != WOOTING_RESULT_OK:
                    # Non-fatal if plugin defaults to HID, only fail on hard uninitialized
                    if mode_rc == WOOTING_RESULT_UNINITIALIZED:
                        raise WootingSdkError(
                            f"wooting_analog_set_keycode_mode(HID) failed with code {mode_rc}.",
                            code=mode_rc,
                            status=DeviceStatus.ERROR,
                        )
            except WootingSdkError:
                try:
                    lib.wooting_analog_uninitialise()
                except Exception:
                    pass
                raise
            self._initialised = True
            return rc

    def uninitialise(self) -> None:
        with self._lock:
            if not self._initialised or self._lib is None:
                return
            try:
                self._lib.wooting_analog_uninitialise()
            except Exception:
                pass
            finally:
                self._initialised = False

    def get_connected_devices(self, max_devices: int = 16) -> list[WootingSdkDeviceInfo]:
        with self._lock:
            if not self._initialised or self._lib is None:
                return []
            buf_type = ctypes.POINTER(_WootingAnalogDeviceInfoFFI) * max_devices
            buf = buf_type()
            count = int(self._lib.wooting_analog_get_connected_devices_info(buf, max_devices))
            if count <= 0:
                return []

            result: list[WootingSdkDeviceInfo] = []
            for idx in range(min(count, max_devices)):
                ptr = buf[idx]
                if not ptr:
                    continue
                item = ptr.contents
                mfg = item.manufacturer_name.decode("utf-8", errors="replace").strip() if item.manufacturer_name else ""
                name = item.device_name.decode("utf-8", errors="replace").strip() if item.device_name else ""
                result.append(
                    WootingSdkDeviceInfo(
                        device_id=int(item.device_id),
                        vendor_id=int(item.vendor_id),
                        product_id=int(item.product_id),
                        manufacturer_name=mfg,
                        device_name=name,
                        device_type=int(item.device_type),
                    )
                )
            return result

    def read_full_buffer_device(self, device_id: int, max_keys: int = 64) -> dict[int, float]:
        with self._lock:
            if not self._initialised or self._lib is None:
                raise WootingSdkError(
                    "Wooting Analog SDK is not initialised.",
                    code=WOOTING_RESULT_UNINITIALIZED,
                    status=DeviceStatus.DISCONNECTED,
                )
            codes = (ctypes.c_uint16 * max_keys)()
            values = (ctypes.c_float * max_keys)()
            if self._has_device_buffer_fn:
                count = int(
                    self._lib.wooting_analog_read_full_buffer_device(
                        codes,
                        values,
                        max_keys,
                        ctypes.c_uint64(device_id),
                    )
                )
            else:
                count = int(self._lib.wooting_analog_read_full_buffer(codes, values, max_keys))

            if count < 0:
                st = (
                    DeviceStatus.DISCONNECTED
                    if count in (WOOTING_RESULT_NO_DEVICES, WOOTING_RESULT_DEVICE_DISCONNECTED, WOOTING_RESULT_UNINITIALIZED)
                    else DeviceStatus.ERROR
                )
                raise WootingSdkError(
                    f"Wooting Analog SDK read error (code {count}).",
                    code=count,
                    status=st,
                )

            readings: dict[int, float] = {}
            for i in range(min(count, max_keys)):
                code = int(codes[i])
                val = float(values[i])
                if code <= 0:
                    continue
                clamped = max(0.0, min(1.0, val))
                if clamped > 0.0:
                    readings[code] = clamped
            return readings


class FakeWootingSdkClient:
    """Deterministic in-memory Wooting SDK client for hardware-free unit & integration tests."""

    def __init__(
        self,
        devices: Sequence[WootingSdkDeviceInfo] | None = None,
        *,
        library_path: str = "C:/Program Files/WootingAnalogPlugins/wooting_analog_wrapper.dll",
        init_error: WootingSdkError | None = None,
    ) -> None:
        self._devices: list[WootingSdkDeviceInfo] = list(devices or [])
        self._library_path = library_path
        self._init_error = init_error
        self._initialised = False
        self._buffers: dict[int, list[dict[int, float] | Exception]] = {}
        self._current_state: dict[int, dict[int, float]] = {}
        self.init_calls = 0
        self.uninit_calls = 0

    @property
    def library_path(self) -> str:
        return self._library_path

    @property
    def is_initialised(self) -> bool:
        return self._initialised

    def set_devices(self, devices: Sequence[WootingSdkDeviceInfo]) -> None:
        self._devices = list(devices)

    def push_frame(self, device_id: int, readings: dict[int, float]) -> None:
        self._buffers.setdefault(device_id, []).append(dict(readings))

    def push_error(self, device_id: int, exc: Exception) -> None:
        self._buffers.setdefault(device_id, []).append(exc)

    def set_state(self, device_id: int, readings: dict[int, float]) -> None:
        self._current_state[device_id] = dict(readings)

    def initialise(self) -> int:
        self.init_calls += 1
        if self._init_error is not None:
            raise self._init_error
        self._initialised = True
        return len(self._devices)

    def uninitialise(self) -> None:
        self.uninit_calls += 1
        self._initialised = False

    def get_connected_devices(self) -> list[WootingSdkDeviceInfo]:
        if not self._initialised:
            return []
        return list(self._devices)

    def read_full_buffer_device(self, device_id: int, max_keys: int = 64) -> dict[int, float]:
        if not self._initialised:
            raise WootingSdkError(
                "SDK uninitialised",
                code=WOOTING_RESULT_UNINITIALIZED,
                status=DeviceStatus.DISCONNECTED,
            )
        queue = self._buffers.get(device_id)
        if queue:
            nxt = queue.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            self._current_state[device_id] = dict(nxt)
            return dict(nxt)
        return dict(self._current_state.get(device_id, {}))


class WootingSdkSession(DeviceSession):
    """Isolated polling session for one device exposed by the optional Tier 2 Wooting SDK."""

    def __init__(
        self,
        descriptor: InputDeviceDescriptor,
        client: WootingSdkClient,
        sdk_device_id: int,
        *,
        poll_hz: int = 500,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._descriptor = descriptor
        self._client = client
        self._sdk_device_id = int(sdk_device_id)
        self._poll_hz = max(30, int(poll_hz))
        self._clock = clock

        self._on_samples: SampleCallback | None = None
        self._on_status: StatusCallback | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._running = False
        self._status = descriptor.status
        self._status_message = descriptor.status_message
        self._active_keys: set[str] = set()
        self._watched_keys: set[str] | None = None
        self._lock = threading.Lock()

    @property
    def descriptor(self) -> InputDeviceDescriptor:
        return self._descriptor

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def status(self) -> DeviceStatus:
        return self._status

    @property
    def status_message(self) -> str:
        return self._status_message

    def set_watched_keys(self, key_ids: set[str] | None) -> None:
        with self._lock:
            self._watched_keys = None if key_ids is None else set(key_ids)

    def open_handle(self, on_samples: SampleCallback, on_status: StatusCallback) -> None:
        """Initialize session callbacks without spawning a thread (for virtual-clock tests)."""
        self._on_samples = on_samples
        self._on_status = on_status
        if not self._client.is_initialised:
            self._client.initialise()
        self._active_keys.clear()
        self._running = True
        self._status = DeviceStatus.READY
        self._status_message = ""
        on_status(self._descriptor.device_id, self._status, self._status_message)

    def start(self, on_samples: SampleCallback, on_status: StatusCallback) -> None:
        self.open_handle(on_samples, on_status)
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"wooting-sdk-{self._descriptor.device_id}",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=1.0)
        self._thread = None
        self._running = False
        self._active_keys.clear()

    def step_once(self, now: float | None = None) -> list[AnalogSample]:
        """Perform one deterministic poll against the Wooting SDK buffer."""
        if not self._running:
            return []
        ts = self._clock() if now is None else float(now)

        try:
            readings = self._client.read_full_buffer_device(self._sdk_device_id)
        except WootingSdkError as exc:
            self._emit_safe_release_and_disconnect(ts, exc.status, str(exc))
            return []
        except Exception as exc:
            self._emit_safe_release_and_disconnect(ts, DeviceStatus.DISCONNECTED, str(exc))
            return []

        with self._lock:
            watched = None if self._watched_keys is None else set(self._watched_keys)

        current_by_key: dict[str, AnalogSample] = {}
        for hid_code, value in readings.items():
            key_id = analogsense_scancode_to_key_id(hid_code)
            if key_id is None:
                continue
            if watched is not None and len(watched) > 0 and key_id not in watched:
                continue
            clamped = max(0.0, min(1.0, float(value)))
            if clamped <= 0.0:
                continue
            current_by_key[key_id] = AnalogSample(
                device_id=self._descriptor.device_id,
                key_id=key_id,
                normalized=clamped,
                raw_value=clamped,
                raw_unit="norm",
                timestamp=ts,
            )

        samples = list(current_by_key.values())
        current_keys = set(current_by_key.keys())
        for released_key in sorted(self._active_keys - current_keys):
            samples.append(
                AnalogSample(
                    device_id=self._descriptor.device_id,
                    key_id=released_key,
                    normalized=0.0,
                    raw_value=0.0,
                    raw_unit="norm",
                    timestamp=ts,
                )
            )
        self._active_keys = current_keys

        if samples and self._on_samples is not None:
            self._on_samples(samples)
        return samples

    def _emit_safe_release_and_disconnect(
        self,
        ts: float,
        status: DeviceStatus,
        message: str,
    ) -> None:
        if self._active_keys and self._on_samples is not None:
            releases = [
                AnalogSample(
                    device_id=self._descriptor.device_id,
                    key_id=kid,
                    normalized=0.0,
                    raw_value=0.0,
                    raw_unit="norm",
                    timestamp=ts,
                )
                for kid in sorted(self._active_keys)
            ]
            self._on_samples(releases)
        self._active_keys.clear()
        self._running = False
        self._status = status
        self._status_message = message
        if self._on_status is not None:
            self._on_status(self._descriptor.device_id, status, message)

    def _run_loop(self) -> None:
        interval = 1.0 / float(self._poll_hz)
        while not self._stop_event.is_set() and self._running:
            self.step_once()
            self._stop_event.wait(interval)


class WootingSdkBackend(AnalogInputBackend):
    """Tier 2 optional AnalogInputBackend powered by a host-installed Wooting Analog SDK."""

    name = "wooting_sdk"
    tier = 2

    def __init__(
        self,
        client: WootingSdkClient | None = None,
        *,
        search_paths: Sequence[Path] | None = None,
        clock: Callable[[], float] = time.perf_counter,
        poll_hz: int = 500,
    ) -> None:
        self._client: WootingSdkClient = (
            client if client is not None else CtypesWootingSdkClient(search_paths=search_paths)
        )
        self._clock = clock
        self._poll_hz = max(30, int(poll_hz))
        self._probed = False
        self._available = False
        self._last_error = ""
        self._sdk_id_by_descriptor: dict[str, int] = {}

    @property
    def is_available(self) -> bool:
        return self._available

    @property
    def last_error(self) -> str:
        return self._last_error

    @property
    def library_path(self) -> str:
        return self._client.library_path

    def status_summary(self) -> dict[str, Any]:
        """Return structured diagnostics info about the optional host SDK."""
        return {
            "probed": self._probed,
            "available": self._available,
            "initialised": self._client.is_initialised,
            "library_path": self._client.library_path,
            "error": self._last_error,
        }

    def _ensure_initialised(self) -> bool:
        if self._client.is_initialised:
            self._available = True
            self._probed = True
            return True
        if self._probed and not self._available:
            return False

        self._probed = True
        try:
            self._client.initialise()
            self._available = True
            self._last_error = ""
            return True
        except WootingSdkError as exc:
            self._available = False
            self._last_error = str(exc)
            return False
        except Exception as exc:
            self._available = False
            self._last_error = str(exc)
            return False

    def discover(self) -> list[InputDeviceDescriptor]:
        if not self._ensure_initialised():
            return []

        try:
            devices = self._client.get_connected_devices()
        except Exception as exc:
            self._last_error = str(exc)
            return []

        descriptors: list[InputDeviceDescriptor] = []
        self._sdk_id_by_descriptor.clear()
        for info in devices:
            did = f"wooting_sdk:{info.vendor_id:04x}:{info.product_id:04x}:{info.device_id:016x}"
            self._sdk_id_by_descriptor[did] = info.device_id
            descriptors.append(
                InputDeviceDescriptor(
                    backend=self.name,
                    protocol_id="wooting_sdk",
                    device_id=did,
                    os_path=str(info.device_id),
                    vendor_id=info.vendor_id,
                    product_id=info.product_id,
                    vendor_name=info.manufacturer_name or "Wooting SDK",
                    product_name=info.device_name or "Wooting SDK Analog Device",
                    transport_mode=TransportMode.SDK,
                    status=DeviceStatus.READY,
                    status_message="",
                    is_precalibrated=True,
                    raw_unit="norm",
                    key_count_hint=104,
                )
            )
        return descriptors

    def create_session(self, descriptor: InputDeviceDescriptor) -> DeviceSession:
        sdk_id = self._sdk_id_by_descriptor.get(descriptor.device_id)
        if sdk_id is None:
            try:
                sdk_id = int(str(descriptor.os_path))
            except ValueError as exc:
                raise WootingSdkError(
                    f"Invalid Wooting SDK device handle: {descriptor.os_path!r}",
                    status=DeviceStatus.ERROR,
                ) from exc
        return WootingSdkSession(
            descriptor=descriptor,
            client=self._client,
            sdk_device_id=sdk_id,
            poll_hz=self._poll_hz,
            clock=self._clock,
        )

    def close(self) -> None:
        self._client.uninitialise()
        self._available = False
