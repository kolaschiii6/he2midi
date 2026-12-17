"""Zero-dependency Windows Gamepad/Joystick backend (XInput + WinMM joyGetPosEx)."""

from __future__ import annotations

import ctypes
import sys
import threading
import time
from typing import Callable, Protocol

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

_IS_WINDOWS = sys.platform == "win32"
_JOY_RETURNALL = 0x000000FF

XINPUT_AXES = ("lt", "rt", "lx", "ly", "rx", "ry")
DINPUT_AXES = ("x", "y", "z", "r", "u", "v")

if _IS_WINDOWS:
    from ctypes import wintypes

    class _XINPUT_GAMEPAD(ctypes.Structure):
        _fields_ = [
            ("wButtons", wintypes.WORD),
            ("bLeftTrigger", ctypes.c_ubyte),
            ("bRightTrigger", ctypes.c_ubyte),
            ("sThumbLX", ctypes.c_short),
            ("sThumbLY", ctypes.c_short),
            ("sThumbRX", ctypes.c_short),
            ("sThumbRY", ctypes.c_short),
        ]

    class _XINPUT_STATE(ctypes.Structure):
        _fields_ = [
            ("dwPacketNumber", wintypes.DWORD),
            ("Gamepad", _XINPUT_GAMEPAD),
        ]

    class _JOYINFOEX(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("dwXpos", wintypes.DWORD),
            ("dwYpos", wintypes.DWORD),
            ("dwZpos", wintypes.DWORD),
            ("dwRpos", wintypes.DWORD),
            ("dwUpos", wintypes.DWORD),
            ("dwVpos", wintypes.DWORD),
            ("dwButtons", wintypes.DWORD),
            ("dwButtonNumber", wintypes.DWORD),
            ("dwPOV", wintypes.DWORD),
            ("dwReserved1", wintypes.DWORD),
            ("dwReserved2", wintypes.DWORD),
        ]

    def _load_xinput():
        for dll_name in ("xinput1_4", "xinput1_3", "xinput9_1_0"):
            try:
                lib = ctypes.WinDLL(dll_name)
                lib.XInputGetState.argtypes = [wintypes.DWORD, ctypes.POINTER(_XINPUT_STATE)]
                lib.XInputGetState.restype = wintypes.DWORD
                return lib
            except OSError:
                continue
        return None

    _xinput = _load_xinput()
    _winmm = ctypes.WinDLL("winmm")
    _winmm.joyGetPosEx.argtypes = [wintypes.UINT, ctypes.POINTER(_JOYINFOEX)]
    _winmm.joyGetPosEx.restype = wintypes.UINT
else:
    _xinput = None
    _winmm = None


class GamepadPoller(Protocol):
    """Low-level OS gamepad polling interface (injectable for hardware-free tests)."""

    def list_xinput_ids(self) -> list[int]: ...
    def list_dinput_ids(self) -> list[int]: ...
    def read_xinput(self, uid: int) -> dict[str, float] | None: ...
    def read_dinput(self, jid: int) -> dict[str, float] | None: ...


class _WinGamepadPoller:
    """Production Windows XInput + WinMM joyGetPosEx poller (safe no-op off Windows)."""

    def list_xinput_ids(self) -> list[int]:
        if not _IS_WINDOWS or _xinput is None:
            return []
        found: list[int] = []
        state = _XINPUT_STATE()
        for uid in range(4):
            if _xinput.XInputGetState(uid, ctypes.byref(state)) == 0:
                found.append(uid)
        return found

    def list_dinput_ids(self) -> list[int]:
        if not _IS_WINDOWS or _winmm is None:
            return []
        found: list[int] = []
        info = _JOYINFOEX()
        info.dwSize = ctypes.sizeof(_JOYINFOEX)
        info.dwFlags = _JOY_RETURNALL
        for jid in range(16):
            if _winmm.joyGetPosEx(jid, ctypes.byref(info)) == 0:
                found.append(jid)
        return found

    def read_xinput(self, uid: int) -> dict[str, float] | None:
        if not _IS_WINDOWS or _xinput is None:
            return None
        state = _XINPUT_STATE()
        if _xinput.XInputGetState(uid, ctypes.byref(state)) != 0:
            return None
        gp = state.Gamepad
        return {
            "lt": gp.bLeftTrigger / 255.0,
            "rt": gp.bRightTrigger / 255.0,
            "lx": (gp.sThumbLX + 32768) / 65535.0,
            "ly": (gp.sThumbLY + 32768) / 65535.0,
            "rx": (gp.sThumbRX + 32768) / 65535.0,
            "ry": (gp.sThumbRY + 32768) / 65535.0,
        }

    def read_dinput(self, jid: int) -> dict[str, float] | None:
        if not _IS_WINDOWS or _winmm is None:
            return None
        info = _JOYINFOEX()
        info.dwSize = ctypes.sizeof(_JOYINFOEX)
        info.dwFlags = _JOY_RETURNALL
        if _winmm.joyGetPosEx(jid, ctypes.byref(info)) != 0:
            return None
        return {
            "x": info.dwXpos / 65535.0,
            "y": info.dwYpos / 65535.0,
            "z": info.dwZpos / 65535.0,
            "r": info.dwRpos / 65535.0,
            "u": info.dwUpos / 65535.0,
            "v": info.dwVpos / 65535.0,
        }


class GamepadDeviceSession(DeviceSession):
    """Polled session for a single XInput controller or WinMM DirectInput joystick."""

    def __init__(
        self,
        descriptor: InputDeviceDescriptor,
        poller: GamepadPoller,
        clock: Callable[[], float] = time.perf_counter,
        poll_hz: int = 500,
    ) -> None:
        self._descriptor = descriptor
        self._poller = poller
        self._clock = clock
        self._poll_hz = max(30, min(1000, int(poll_hz)))

        # os_path is e.g. "xinput:0" or "dinput:0"
        path_str = (
            descriptor.os_path.decode("utf-8")
            if isinstance(descriptor.os_path, bytes)
            else str(descriptor.os_path)
        )
        api, _, idx_str = path_str.partition(":")
        self._api = api
        self._index = int(idx_str)

        self._on_samples: SampleCallback | None = None
        self._on_status: StatusCallback | None = None
        self._watched_keys: set[str] | None = None
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._open = False
        self._status = descriptor.status
        self._status_message = descriptor.status_message

    @property
    def descriptor(self) -> InputDeviceDescriptor:
        return self._descriptor

    @property
    def status(self) -> DeviceStatus:
        return self._status

    @property
    def is_running(self) -> bool:
        return self._open and not self._stop_event.is_set()

    def set_watched_keys(self, key_ids: set[str] | None) -> None:
        with self._lock:
            self._watched_keys = set(key_ids) if key_ids is not None else None

    def open_handle(self, on_samples: SampleCallback, on_status: StatusCallback) -> None:
        """Open controller session without spawning a thread (useful for deterministic tests)."""
        self._on_samples = on_samples
        self._on_status = on_status
        self._stop_event.clear()

        initial = self._read_axes()
        if initial is None:
            msg = f"{self._descriptor.product_name} is no longer connected."
            self._set_status(DeviceStatus.DISCONNECTED, msg)
            raise DeviceBackendError(msg, status=DeviceStatus.DISCONNECTED)

        self._open = True
        self._set_status(DeviceStatus.READY, "")

    def start(self, on_samples: SampleCallback, on_status: StatusCallback) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self.open_handle(on_samples, on_status)
        self._thread = threading.Thread(
            target=self._run_worker,
            name=f"he2midi-gamepad-{self._api}-{self._index}",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._thread = None
        self._open = False

    def _set_status(self, status: DeviceStatus, message: str) -> None:
        changed = status != self._status or message != self._status_message
        self._status = status
        self._status_message = message
        if changed and self._on_status is not None:
            self._on_status(self._descriptor.device_id, status, message)

    def _read_axes(self) -> dict[str, float] | None:
        if self._api == "xinput":
            return self._poller.read_xinput(self._index)
        return self._poller.read_dinput(self._index)

    def step_once(self, now: float | None = None) -> list[AnalogSample]:
        if not self._open or self._stop_event.is_set():
            return []

        with self._lock:
            watched = set(self._watched_keys) if self._watched_keys is not None else None

        if watched is not None and len(watched) == 0:
            return []

        ts = self._clock() if now is None else float(now)
        axes = self._read_axes()
        if axes is None:
            self._open = False
            self._stop_event.set()
            self._set_status(
                DeviceStatus.DISCONNECTED,
                f"{self._descriptor.product_name} disconnected.",
            )
            return []

        prefix = f"gamepad:{self._api}:{self._index}:"
        samples: list[AnalogSample] = []
        for axis_name, val in axes.items():
            key_id = f"{prefix}{axis_name}"
            if watched is not None and key_id not in watched:
                continue
            clamped = max(0.0, min(1.0, float(val)))
            samples.append(
                AnalogSample(
                    device_id=self._descriptor.device_id,
                    key_id=key_id,
                    normalized=clamped,
                    raw_value=clamped,
                    raw_unit="axis",
                    timestamp=ts,
                )
            )

        if samples and self._on_samples is not None:
            self._on_samples(samples)
        return samples

    def _run_worker(self) -> None:
        poll_dt = 1.0 / self._poll_hz
        while not self._stop_event.is_set() and self._open:
            t0 = self._clock()
            self.step_once(t0)
            if not self._stop_event.is_set():
                elapsed = self._clock() - t0
                sleep_for = poll_dt - elapsed
                if sleep_for > 0:
                    self._stop_event.wait(sleep_for)


class GamepadWinBackend(AnalogInputBackend):
    """Tier 3 Windows Gamepad fallback backend (XInput + WinMM DirectInput)."""

    name = "gamepad_win"
    tier = 3

    def __init__(
        self,
        poller: GamepadPoller | None = None,
        clock: Callable[[], float] = time.perf_counter,
        poll_hz: int = 500,
    ) -> None:
        self._poller: GamepadPoller = poller if poller is not None else _WinGamepadPoller()
        self._clock = clock
        self._poll_hz = poll_hz

    def discover(self) -> list[InputDeviceDescriptor]:
        devices: list[InputDeviceDescriptor] = []

        for uid in self._poller.list_xinput_ids():
            devices.append(
                InputDeviceDescriptor(
                    backend=self.name,
                    protocol_id="xinput",
                    device_id=f"gamepad:xinput:{uid}",
                    os_path=f"xinput:{uid}",
                    vendor_id=0,
                    product_id=0,
                    vendor_name="XInput",
                    product_name=f"XInput Controller {uid + 1}",
                    transport_mode=TransportMode.GAMEPAD,
                    status=DeviceStatus.READY,
                    is_precalibrated=True,
                    raw_unit="axis",
                    key_count_hint=len(XINPUT_AXES),
                )
            )

        for jid in self._poller.list_dinput_ids():
            devices.append(
                InputDeviceDescriptor(
                    backend=self.name,
                    protocol_id="dinput",
                    device_id=f"gamepad:dinput:{jid}",
                    os_path=f"dinput:{jid}",
                    vendor_id=0,
                    product_id=0,
                    vendor_name="DirectInput",
                    product_name=f"DirectInput Joystick {jid + 1}",
                    transport_mode=TransportMode.GAMEPAD,
                    status=DeviceStatus.READY,
                    is_precalibrated=False,
                    raw_unit="axis",
                    key_count_hint=len(DINPUT_AXES),
                )
            )

        return devices

    def create_session(self, descriptor: InputDeviceDescriptor) -> GamepadDeviceSession:
        return GamepadDeviceSession(
            descriptor=descriptor,
            poller=self._poller,
            clock=self._clock,
            poll_hz=self._poll_hz,
        )
