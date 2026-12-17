"""Razer Huntsman V2 Analog / Mini Analog / V3 Pro Direct HID adapter (VID 0x1532).

Protocol layout and Razer scancode map adapted from the MIT-licensed AnalogSense.js
and Soup projects (Copyright (c) Calamity, Inc.; see THIRD_PARTY_NOTICES.md).

Note: Razer analog keyboards only stream HID analog reports (Report ID 7 on V2/Mini,
Report ID 11 on V3 Pro series) when Razer Synapse is installed and running on Windows.
On non-Windows platforms this adapter is disabled so discovery surfaces an explicit
UNSUPPORTED_HARDWARE diagnostic entry.
"""

from __future__ import annotations

import ctypes
import sys
from typing import Callable

from ..base import AnalogSample, DeviceStatus, InputDeviceDescriptor, TransportMode
from ..hid_transport import HidDeviceInfo, HidHandle
from ..keycodes import analogsense_scancode_to_key_id
from .base import HidProtocolAdapter, build_stable_hid_device_id

RAZER_VID = 0x1532
RAZER_ANALOG_USAGE_PAGE = 0x0001
RAZER_ANALOG_USAGE = 0x0000

RAZER_REPORT_ID_V2 = 7
RAZER_REPORT_ID_V3 = 11

RAZER_V2_PIDS: dict[int, str] = {
    0x0266: "Razer Huntsman V2 Analog",
    0x0282: "Razer Huntsman Mini Analog",
}

RAZER_V3_PIDS: dict[int, str] = {
    0x02A6: "Razer Huntsman V3 Pro",
    0x02A7: "Razer Huntsman V3 Pro Tenkeyless",
    0x02B0: "Razer Huntsman V3 Pro Mini",
}

RAZER_ANALOG_PIDS: dict[int, str] = {**RAZER_V2_PIDS, **RAZER_V3_PIDS}

# Complete Razer AT-101 physical key code -> AnalogSense/HID scancode map.
RAZER_SCANCODE_TO_HID: dict[int, int] = {
    0x6E: 0x29,   # Esc
    0x70: 0x3A,   # F1
    0x71: 0x3B,   # F2
    0x72: 0x3C,   # F3
    0x73: 0x3D,   # F4
    0x74: 0x3E,   # F5
    0x75: 0x3F,   # F6
    0x76: 0x40,   # F7
    0x77: 0x41,   # F8
    0x78: 0x42,   # F9
    0x79: 0x43,   # F10
    0x7A: 0x44,   # F11
    0x7B: 0x45,   # F12
    0x01: 0x35,   # `
    0x02: 0x1E,   # 1
    0x03: 0x1F,   # 2
    0x04: 0x20,   # 3
    0x05: 0x21,   # 4
    0x06: 0x22,   # 5
    0x07: 0x23,   # 6
    0x08: 0x24,   # 7
    0x09: 0x25,   # 8
    0x0A: 0x26,   # 9
    0x0B: 0x27,   # 0
    0x0C: 0x2D,   # -
    0x0D: 0x2E,   # =
    0x0F: 0x2A,   # Backspace
    0x10: 0x2B,   # Tab
    0x11: 0x14,   # Q
    0x12: 0x1A,   # W
    0x13: 0x08,   # E
    0x14: 0x15,   # R
    0x15: 0x17,   # T
    0x16: 0x1C,   # Y
    0x17: 0x18,   # U
    0x18: 0x0C,   # I
    0x19: 0x12,   # O
    0x1A: 0x13,   # P
    0x1B: 0x2F,   # [
    0x1C: 0x30,   # ]
    0x2B: 0x28,   # Enter
    0x1E: 0x39,   # Caps Lock
    0x1F: 0x04,   # A
    0x20: 0x16,   # S
    0x21: 0x07,   # D
    0x22: 0x09,   # F
    0x23: 0x0A,   # G
    0x24: 0x0B,   # H
    0x25: 0x0D,   # J
    0x26: 0x0E,   # K
    0x27: 0x0F,   # L
    0x28: 0x33,   # ;
    0x29: 0x34,   # '
    0x2A: 0x31,   # Backslash (ANSI) / ISO # physical slot
    0x2C: 0xE1,   # Left Shift
    0x2D: 0x64,   # ISO Backslash
    0x2E: 0x1D,   # Z
    0x2F: 0x1B,   # X
    0x30: 0x06,   # C
    0x31: 0x19,   # V
    0x32: 0x05,   # B
    0x33: 0x11,   # N
    0x34: 0x10,   # M
    0x35: 0x36,   # ,
    0x36: 0x37,   # .
    0x37: 0x38,   # /
    0x39: 0xE5,   # Right Shift
    0x3A: 0xE0,   # Left Ctrl
    0x7F: 0xE3,   # Left Meta
    0x3C: 0xE2,   # Left Alt
    0x3D: 0x2C,   # Space
    0x3E: 0xE6,   # Right Alt
    0x3B: 0x409,  # Fn
    0x81: 0x65,   # Context Menu
    0x40: 0xE4,   # Right Ctrl
    0x7C: 0x46,   # Print Screen
    0x7D: 0x48,   # Pause
    0x7E: 0x47,   # Scroll Lock
    0x4B: 0x49,   # Insert
    0x50: 0x4A,   # Home
    0x55: 0x4B,   # Page Up
    0x4C: 0x4C,   # Delete
    0x51: 0x4D,   # End
    0x56: 0x4E,   # Page Down
    0x53: 0x52,   # Up Arrow
    0x4F: 0x50,   # Left Arrow
    0x54: 0x51,   # Down Arrow
    0x59: 0x4F,   # Right Arrow
    0x5A: 0x53,   # Num Lock
    0x5F: 0x54,   # Num /
    0x64: 0x55,   # Num *
    0x69: 0x56,   # Num -
    0x5B: 0x5F,   # Num 7
    0x60: 0x60,   # Num 8
    0x65: 0x61,   # Num 9
    0x6A: 0x57,   # Num +
    0x5C: 0x5C,   # Num 4
    0x61: 0x5D,   # Num 5
    0x66: 0x5E,   # Num 6
    0x5D: 0x59,   # Num 1
    0x62: 0x5A,   # Num 2
    0x67: 0x5B,   # Num 3
    0x6C: 0x58,   # Num Enter
    0x63: 0x62,   # Num 0
    0x68: 0x63,   # Num .
}

_SYNAPSE_GUIDANCE = (
    "Razer analog keyboard detected — install and start Razer Synapse on Windows "
    "to enable analog HID output."
)


def detect_razer_synapse_running() -> bool | None:
    """Check whether Razer Synapse 3/4 is running on Windows via Toolhelp32 (zero subprocesses).

    Returns ``True`` if detected, ``False`` if cleanly enumerated and absent,
    or ``None`` if process enumeration failed.
    """
    if sys.platform != "win32":
        return False

    try:
        from ctypes import wintypes

        TH32CS_SNAPPROCESS = 0x00000002
        INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.Process32FirstW.restype = wintypes.BOOL
        kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.Process32NextW.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap == INVALID_HANDLE_VALUE or not snap:
            return None

        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                exe = entry.szExeFile.lower()
                if "razerappengine" in exe or ("razer" in exe and "synapse" in exe):
                    return True
                ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
            return False
        finally:
            kernel32.CloseHandle(snap)
    except Exception:
        return None


def razer_scancode_to_key_id(scancode: int) -> str | None:
    """Convert a Razer AT-101 physical scancode byte to a canonical KeyId string."""
    if scancode <= 0:
        return None
    mapped = RAZER_SCANCODE_TO_HID.get(scancode)
    if mapped is not None:
        return analogsense_scancode_to_key_id(mapped)
    return f"matrix:{scancode}"


def build_razer_v2_report(entries: list[tuple[int, int]], report_size: int = 23) -> bytes:
    """Build a synthetic Razer Huntsman V2 / Mini Analog Report ID 7 packet."""
    buf = bytearray(max(report_size, 1 + len(entries) * 2))
    buf[0] = RAZER_REPORT_ID_V2
    offset = 1
    for scancode, value in entries:
        if offset + 2 > len(buf):
            break
        buf[offset] = scancode & 0xFF
        buf[offset + 1] = max(0, min(255, int(value)))
        offset += 2
    return bytes(buf)


def build_razer_v3_report(entries: list[tuple[int, int]], report_size: int = 46) -> bytes:
    """Build a synthetic Razer Huntsman V3 Pro series Report ID 11 packet."""
    buf = bytearray(max(report_size, 1 + len(entries) * 3))
    buf[0] = RAZER_REPORT_ID_V3
    offset = 1
    for idx, (scancode, value) in enumerate(entries):
        if offset + 3 > len(buf):
            break
        buf[offset] = scancode & 0xFF
        buf[offset + 1] = max(0, min(255, int(value)))
        buf[offset + 2] = idx & 0xFF
        offset += 3
    return bytes(buf)


class RazerHidAdapter(HidProtocolAdapter):
    """Windows-only push HID adapter for Razer Huntsman V2 Analog / Mini / V3 Pro keyboards."""

    protocol_id = "razer_hid"
    vendor_name = "Razer"
    transport_mode = TransportMode.PUSH
    read_report_size = 64
    silent_status = DeviceStatus.NEEDS_VENDOR_SOFTWARE
    silent_message = _SYNAPSE_GUIDANCE
    busy_message = (
        "Razer analog HID interface could not be opened. "
        "Ensure Razer Synapse is running and no conflicting app holds exclusive access."
    )

    def __init__(
        self,
        product_id: int = 0x0266,
        synapse_detector: Callable[[], bool | None] | None = None,
        silent_read_limit: int | None = 20,
    ) -> None:
        self._product_id = int(product_id)
        self._synapse_detector = synapse_detector
        self._configured_silent_limit = silent_read_limit
        self.silent_read_limit: int | None = silent_read_limit
        self._active_keys: set[str] = set()

    def supports_platform(self, platform: str) -> bool:
        return platform == "win32"

    def _probe_synapse(self) -> bool | None:
        if self._synapse_detector is not None:
            return self._synapse_detector()
        return detect_razer_synapse_running()

    def match(self, info: HidDeviceInfo) -> InputDeviceDescriptor | None:
        if (
            info.vendor_id != RAZER_VID
            or info.product_id not in RAZER_ANALOG_PIDS
            or info.usage_page != RAZER_ANALOG_USAGE_PAGE
            or info.usage != RAZER_ANALOG_USAGE
        ):
            return None

        model_name = RAZER_ANALOG_PIDS[info.product_id]
        synapse_state = self._probe_synapse()
        if synapse_state is False:
            status = DeviceStatus.NEEDS_VENDOR_SOFTWARE
            status_msg = (
                f"{model_name} detected — install and start Razer Synapse on Windows "
                "to enable analog HID output."
            )
        else:
            status = DeviceStatus.READY
            status_msg = ""

        return InputDeviceDescriptor(
            backend="hid",
            protocol_id=self.protocol_id,
            device_id=build_stable_hid_device_id(info),
            os_path=info.path,
            vendor_id=info.vendor_id,
            product_id=info.product_id,
            vendor_name=self.vendor_name,
            product_name=info.product_string or model_name,
            transport_mode=self.transport_mode,
            status=status,
            status_message=status_msg,
            is_precalibrated=True,
            raw_unit="u8",
            key_count_hint=104 if info.product_id in (0x0266, 0x02A6) else 61,
        )

    def create_session_adapter(self, descriptor: InputDeviceDescriptor) -> "RazerHidAdapter":
        synapse_state = self._probe_synapse()
        # Only arm silent-read Synapse warning when Synapse could not be confirmed running.
        effective_silent_limit = None if synapse_state is True else self._configured_silent_limit
        return RazerHidAdapter(
            product_id=descriptor.product_id,
            synapse_detector=self._synapse_detector,
            silent_read_limit=effective_silent_limit,
        )

    def initialize(self, handle: HidHandle) -> None:
        handle.set_nonblocking(False)
        self._active_keys.clear()

    def parse_input_report(
        self,
        report: bytes,
        device_id: str,
        timestamp: float,
    ) -> list[AnalogSample]:
        if len(report) < 2:
            return []

        is_v3 = self._product_id in RAZER_V3_PIDS
        expected_rid = RAZER_REPORT_ID_V3 if is_v3 else RAZER_REPORT_ID_V2
        stride = 3 if is_v3 else 2

        if report[0] != expected_rid:
            return []

        current_by_key: dict[str, AnalogSample] = {}
        i = 1
        while i + stride <= len(report):
            scancode = report[i]
            if scancode == 0:
                break
            value = report[i + 1]
            i += stride
            if value == 0:
                continue

            key_id = razer_scancode_to_key_id(scancode)
            if key_id is None:
                continue

            current_by_key[key_id] = AnalogSample(
                device_id=device_id,
                key_id=key_id,
                normalized=min(1.0, float(value) / 255.0),
                raw_value=float(value),
                raw_unit="u8",
                timestamp=timestamp,
            )

        samples = list(current_by_key.values())
        current_keys = set(current_by_key.keys())
        for released_key in sorted(self._active_keys - current_keys):
            samples.append(
                AnalogSample(
                    device_id=device_id,
                    key_id=released_key,
                    normalized=0.0,
                    raw_value=0.0,
                    raw_unit="u8",
                    timestamp=timestamp,
                )
            )

        self._active_keys = current_keys
        return samples
