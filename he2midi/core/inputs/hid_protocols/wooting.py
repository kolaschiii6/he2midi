"""Wooting Analog Interface v1 (0xFF54, 8-bit) and v2 (0xFF53, 10-bit) Direct HID adapters.

Protocol layout adapted from the MIT-licensed AnalogSense.js and Soup projects
(Copyright (c) Calamity, Inc.; see THIRD_PARTY_NOTICES.md).
"""

from __future__ import annotations

from ..base import AnalogSample, DeviceStatus, InputDeviceDescriptor, TransportMode
from ..hid_transport import HidDeviceInfo, HidHandle
from ..keycodes import analogsense_scancode_to_key_id
from .base import HidProtocolAdapter, build_stable_hid_device_id

WOOTING_VID = 0x31E3
WOOTING_LEGACY_VID = 0x03EB
WOOTING_LEGACY_PIDS: dict[int, str] = {
    0xFF01: "Wooting One (Old Firmware)",
    0xFF02: "Wooting Two (Old Firmware)",
}
WOOTING_V1_USAGE_PAGE = 0xFF54
WOOTING_V2_USAGE_PAGE = 0xFF53


def build_wooting_v1_report(entries: list[tuple[int, int]], report_size: int = 48) -> bytes:
    """Build a synthetic Wooting Analog v1 (0xFF54) input report for fixtures and tests.

    Each entry is ``(scancode_u16, value_u8)`` encoded as big-endian u16 + u8.
    """
    buf = bytearray(max(report_size, len(entries) * 3))
    offset = 0
    for scancode, value in entries:
        if offset + 3 > len(buf):
            break
        buf[offset] = (scancode >> 8) & 0xFF
        buf[offset + 1] = scancode & 0xFF
        buf[offset + 2] = max(0, min(255, int(value)))
        offset += 3
    return bytes(buf)


def build_wooting_v2_report(
    entries: list[tuple[int, int, int, bool]] | list[tuple[int, int]],
    report_size: int = 64,
) -> bytes:
    """Build a synthetic Wooting Analog v2 (0xFF53) input report for fixtures and tests.

    Entries may be ``(scancode_u16, value_u10)`` or
    ``(scancode_u16, value_u10, matrix_pos, actuated)``.
    """
    buf = bytearray(max(report_size, len(entries) * 4))
    offset = 0
    for entry in entries:
        if offset + 4 > len(buf):
            break
        if len(entry) == 2:
            scancode, value = entry
            matrix_pos = 0
            actuated = value > 0
        else:
            scancode, value, matrix_pos, actuated = entry
        clamped = max(0, min(1023, int(value)))
        scancode_lo = scancode & 0xFF
        scancode_hi = (scancode >> 8) & 0x0F
        value_lo = clamped & 0x03
        value_hi = (clamped >> 2) & 0xFF
        packed = (value_lo << 6) | (scancode_hi << 2) | (1 if actuated else 0)
        buf[offset] = matrix_pos & 0xFF
        buf[offset + 1] = scancode_lo
        buf[offset + 2] = packed
        buf[offset + 3] = value_hi
        offset += 4
    return bytes(buf)


class WootingV2Adapter(HidProtocolAdapter):
    """Push-mode 10-bit Wooting Analog Interface v2 adapter (VID 0x31E3, Usage Page 0xFF53)."""

    protocol_id = "wooting_v2"
    vendor_name = "Wooting"
    transport_mode = TransportMode.PUSH
    read_report_size = 64
    busy_message = (
        "Wooting Analog Interface v2 is busy or locked by another app. "
        "Close Wootility or other WebHID tabs and reconnect."
    )

    def __init__(self) -> None:
        self._active_keys: set[str] = set()

    def match(self, info: HidDeviceInfo) -> InputDeviceDescriptor | None:
        if info.vendor_id != WOOTING_VID or info.usage_page != WOOTING_V2_USAGE_PAGE:
            return None
        return InputDeviceDescriptor(
            backend="hid",
            protocol_id=self.protocol_id,
            device_id=build_stable_hid_device_id(info),
            os_path=info.path,
            vendor_id=info.vendor_id,
            product_id=info.product_id,
            vendor_name=self.vendor_name,
            product_name=info.product_string or "Wooting Analog Keyboard",
            transport_mode=self.transport_mode,
            status=DeviceStatus.READY,
            is_precalibrated=True,
            raw_unit="u10",
            key_count_hint=104,
        )

    def create_session_adapter(self, descriptor: InputDeviceDescriptor) -> "WootingV2Adapter":
        return WootingV2Adapter()

    def initialize(self, handle: HidHandle) -> None:
        # Keep blocking mode so push reads respect timeout_ms without spinning CPU.
        handle.set_nonblocking(False)
        self._active_keys.clear()

    def parse_input_report(
        self,
        report: bytes,
        device_id: str,
        timestamp: float,
    ) -> list[AnalogSample]:
        current_by_key: dict[str, AnalogSample] = {}

        # 4 bytes per active key: [matrix_pos, scancode_lo, packed(val_lo:2|ns:4|res:1|act:1), val_hi]
        limit = len(report) - 3
        for i in range(0, limit, 4):
            matrix_pos = report[i]
            keycode = report[i + 1]
            packed = report[i + 2]
            value_hi = report[i + 3]

            key_ns = (packed >> 2) & 0x0F
            value_lo = (packed >> 6) & 0x03

            scancode = (key_ns << 8) | keycode
            if scancode == 0:
                break

            value = (value_hi << 2) | value_lo
            if value == 0:
                continue

            key_id = analogsense_scancode_to_key_id(scancode) or f"matrix:{matrix_pos}"
            current_by_key[key_id] = AnalogSample(
                device_id=device_id,
                key_id=key_id,
                normalized=min(1.0, float(value) / 1023.0),
                raw_value=float(value),
                raw_unit="u10",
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
                    raw_unit="u10",
                    timestamp=timestamp,
                )
            )

        self._active_keys = current_keys
        return samples


class WootingV1Adapter(HidProtocolAdapter):
    """Push-mode 8-bit Wooting Analog Interface v1 adapter (Usage Page 0xFF54)."""

    protocol_id = "wooting_v1"
    vendor_name = "Wooting"
    transport_mode = TransportMode.PUSH
    read_report_size = 64
    superseded_by = ("wooting_v2",)
    busy_message = (
        "Wooting Analog Interface v1 is busy or locked by another app. "
        "Close Wootility or other WebHID tabs and reconnect."
    )

    def __init__(self) -> None:
        self._active_keys: set[str] = set()

    def match(self, info: HidDeviceInfo) -> InputDeviceDescriptor | None:
        if info.usage_page != WOOTING_V1_USAGE_PAGE:
            return None

        if info.vendor_id == WOOTING_VID:
            default_name = "Wooting Analog Keyboard"
        elif info.vendor_id == WOOTING_LEGACY_VID and info.product_id in WOOTING_LEGACY_PIDS:
            default_name = WOOTING_LEGACY_PIDS[info.product_id]
        else:
            return None

        return InputDeviceDescriptor(
            backend="hid",
            protocol_id=self.protocol_id,
            device_id=build_stable_hid_device_id(info),
            os_path=info.path,
            vendor_id=info.vendor_id,
            product_id=info.product_id,
            vendor_name=self.vendor_name,
            product_name=info.product_string or default_name,
            transport_mode=self.transport_mode,
            status=DeviceStatus.READY,
            is_precalibrated=True,
            raw_unit="u8",
            key_count_hint=104,
        )

    def create_session_adapter(self, descriptor: InputDeviceDescriptor) -> "WootingV1Adapter":
        return WootingV1Adapter()

    def initialize(self, handle: HidHandle) -> None:
        handle.set_nonblocking(False)
        self._active_keys.clear()

    def parse_input_report(
        self,
        report: bytes,
        device_id: str,
        timestamp: float,
    ) -> list[AnalogSample]:
        current_by_key: dict[str, AnalogSample] = {}

        # 3 bytes per active key: [scancode_hi, scancode_lo, value_u8] (up to 16 keys)
        limit = len(report) - 2
        for i in range(0, limit, 3):
            scancode = (report[i] << 8) | report[i + 1]
            if scancode == 0:
                break
            value = report[i + 2]
            if value == 0:
                continue

            key_id = analogsense_scancode_to_key_id(scancode)
            if key_id is None:
                continue

            # Older Wooting firmware can repeat a scancode in one report; last entry wins.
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
