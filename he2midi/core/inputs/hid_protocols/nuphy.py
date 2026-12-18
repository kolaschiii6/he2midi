"""NuPhy Hall Effect keyboard Direct HID protocol adapter (VID 0x19F5, report type 0xA0).

Protocol layout adapted from the MIT-licensed AnalogSense.js and Soup projects
(Copyright (c) Calamity, Inc.; see THIRD_PARTY_NOTICES.md).
"""

from __future__ import annotations

from ..base import AnalogSample, DeviceStatus, InputDeviceDescriptor, TransportMode
from ..hid_transport import HidDeviceInfo, HidHandle
from ..keycodes import analogsense_scancode_to_key_id
from .base import HidProtocolAdapter, build_stable_hid_device_id

NUPHY_VID = 0x19F5
NUPHY_USAGE_PAGE = 0x0001
NUPHY_USAGE = 0x0000
NUPHY_REPORT_TYPE = 0xA0

NUPHY_FIELD75_V2_PID = 0x6132
NUPHY_AIR_HE_PIDS = frozenset({0x6120, 0xFEE0})
NUPHY_800_SCALE_PIDS = frozenset({0x6130, 0x6140})

NUPHY_MODEL_NAMES: dict[int, str] = {
    0x6120: "NuPhy Air75 HE",
    0x6130: "NuPhy Field75 HE",
    0x6132: "NuPhy Field75 HE V2",
    0x6140: "NuPhy Halo65 HE",
    0xFEE0: "NuPhy Air60 HE",
}

# NuPhy encodes modifier keys as bitmask high bytes rather than 0xE0..0xE7.
NUPHY_SPECIAL_SCANCODES: dict[int, int] = {
    0x0100: 0xE0,   # Left Ctrl
    0x0200: 0xE1,   # Left Shift
    0x0400: 0xE2,   # Left Alt
    0x0800: 0xE3,   # Left Meta
    0x1000: 0xE4,   # Right Ctrl
    0x2000: 0xE5,   # Right Shift
    0x4000: 0xE6,   # Right Alt
    0x8000: 0xE7,   # Right Meta
    0xFF05: 0x409,  # Fn
}


def nuphy_scancode_to_key_id(raw_scancode: int) -> str | None:
    """Convert a 16-bit NuPhy scancode into a canonical KeyId string."""
    if raw_scancode <= 0:
        return None
    if raw_scancode in NUPHY_SPECIAL_SCANCODES:
        return analogsense_scancode_to_key_id(NUPHY_SPECIAL_SCANCODES[raw_scancode])
    if (raw_scancode >> 8) == 0:
        return analogsense_scancode_to_key_id(raw_scancode & 0xFF)
    return f"matrix:{raw_scancode}"


class NuPhyAdapter(HidProtocolAdapter):
    """Push-mode adapter for NuPhy HE series (Field75 HE / V2, Air60/75 HE, Halo65 HE)."""

    protocol_id = "nuphy"
    vendor_name = "NuPhy"
    transport_mode = TransportMode.PUSH
    read_report_size = 64
    busy_message = (
        "NuPhy HID interface is busy or locked by another app. "
        "Close NuPhyIO or any WebHID configurator tab and reconnect."
    )

    def __init__(self, product_id: int = 0) -> None:
        self._product_id = int(product_id)

    def match(self, info: HidDeviceInfo) -> InputDeviceDescriptor | None:
        if (
            info.vendor_id != NUPHY_VID
            or info.usage_page != NUPHY_USAGE_PAGE
            or info.usage != NUPHY_USAGE
        ):
            return None
        model = NUPHY_MODEL_NAMES.get(info.product_id, "NuPhy HE Keyboard")
        raw_unit = "mm" if info.product_id == NUPHY_FIELD75_V2_PID else "norm"
        return InputDeviceDescriptor(
            backend="hid",
            protocol_id=self.protocol_id,
            device_id=build_stable_hid_device_id(info),
            os_path=info.path,
            vendor_id=info.vendor_id,
            product_id=info.product_id,
            vendor_name=self.vendor_name,
            product_name=info.product_string or model,
            transport_mode=self.transport_mode,
            status=DeviceStatus.READY,
            is_precalibrated=True,
            raw_unit=raw_unit,
            key_count_hint=75,
        )

    def create_session_adapter(self, descriptor: InputDeviceDescriptor) -> "NuPhyAdapter":
        return NuPhyAdapter(product_id=descriptor.product_id)

    def initialize(self, handle: HidHandle) -> None:
        handle.set_nonblocking(True)

    def parse_input_report(
        self,
        report: bytes,
        device_id: str,
        timestamp: float,
    ) -> list[AnalogSample]:
        if len(report) < 8 or report[0] != NUPHY_REPORT_TYPE:
            return []

        raw_sc = (report[2] << 8) | report[3]
        key_id = nuphy_scancode_to_key_id(raw_sc)
        if key_id is None:
            return []

        if self._product_id == NUPHY_FIELD75_V2_PID:
            # Field75 HE V2: bytes 6..7 travel in 0.01 mm, bytes 14..15 max travel in 0.01 mm.
            travel_01mm = (report[6] << 8) | report[7]
            max_travel_01mm = ((report[14] << 8) | report[15]) if len(report) >= 16 else 0
            normalized = 0.0 if max_travel_01mm == 0 else min(1.0, float(travel_01mm) / float(max_travel_01mm))
            return [
                AnalogSample(
                    device_id=device_id,
                    key_id=key_id,
                    normalized=normalized,
                    raw_value=float(travel_01mm) / 100.0,
                    raw_unit="mm",
                    timestamp=timestamp,
                )
            ]

        if self._product_id in NUPHY_AIR_HE_PIDS or self._product_id in NUPHY_800_SCALE_PIDS:
            # Known NuPhy HE models: bytes 4..5 encode travel * 1600 (Air HE) or * 800 (Field75/Halo65).
            # Fall back to report[7] / 200.0 if firmware only populates the 8-bit travel byte.
            value_u16 = (report[4] << 8) | report[5]
            denom = 1600.0 if self._product_id in NUPHY_AIR_HE_PIDS else 800.0
            if value_u16 > 0:
                normalized = min(1.0, float(value_u16) / denom)
            elif report[7] > 0:
                normalized = min(1.0, float(report[7]) / 200.0)
            else:
                normalized = 0.0
        else:
            # Unrecognized NuPhy PIDs: auto-detect V2 max_travel, else prefer scale-independent
            # report[7] / 200.0, else default bytes 4..5 denominator to 1600.0 to avoid 50% clamping.
            max_travel_01mm = ((report[14] << 8) | report[15]) if len(report) >= 16 else 0
            if len(report) >= 16 and 100 <= max_travel_01mm <= 600:
                travel_01mm = (report[6] << 8) | report[7]
                normalized = min(1.0, float(travel_01mm) / float(max_travel_01mm))
                return [
                    AnalogSample(
                        device_id=device_id,
                        key_id=key_id,
                        normalized=normalized,
                        raw_value=float(travel_01mm) / 100.0,
                        raw_unit="mm",
                        timestamp=timestamp,
                    )
                ]
            value_u16 = (report[4] << 8) | report[5]
            if value_u16 > 0:
                normalized = min(1.0, float(value_u16) / 1600.0)
            elif report[6] == 0 and report[7] > 0:
                normalized = min(1.0, float(report[7]) / 200.0)
            else:
                normalized = 0.0

        return [
            AnalogSample(
                device_id=device_id,
                key_id=key_id,
                normalized=normalized,
                raw_value=normalized,
                raw_unit="norm",
                timestamp=timestamp,
            )
        ]
