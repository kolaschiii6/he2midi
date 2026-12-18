"""Registry of known Hall Effect hardware: supported, caveats, and unsupported/broken boards."""

from __future__ import annotations

from dataclasses import dataclass
import sys
from typing import Literal

from .base import DeviceStatus, InputDeviceDescriptor, TransportMode
from .hid_transport import HidDeviceInfo

SupportLevel = Literal["native", "caveat", "unsupported"]

KEYCHRON_CUSTOM_FW_URL = "https://analogsense.org/firmware/"


@dataclass(frozen=True)
class HardwareEntry:
    """Metadata describing compatibility and user-facing guidance for a HE vendor/model."""

    vendor_id: int
    product_id: int | None          # None matches all PIDs for this vendor unless overridden
    vendor_name: str
    model_name: str
    support_level: SupportLevel
    default_status: DeviceStatus
    status_message: str = ""
    windows_only: bool = False
    help_url: str = ""


_NATIVE_MODELS: tuple[tuple[int, int | None, str, str], ...] = (
    (0x8089, None, "SayoDevice", "SayoDevice HE Keypad"),
    (0x31E3, None, "Wooting", "Wooting Analog Keyboard"),
    (0x03EB, 0xFF01, "Wooting", "Wooting One"),
    (0x03EB, 0xFF02, "Wooting", "Wooting Two"),
    (0x352D, None, "DrunkDeer", "DrunkDeer HE Keyboard"),
    (0x19F5, None, "NuPhy", "NuPhy HE Keyboard"),
    (0x373B, None, "Madlions", "Madlions MAD HE Keyboard"),
)

_KEYCHRON_CAVEAT_VENDORS: tuple[tuple[int, str], ...] = (
    (0x3434, "Keychron"),
    (0x362D, "Lemokey"),
)

# Exact analog PIDs to avoid matching Razer mice/headsets
_RAZER_ANALOG_MODELS: tuple[tuple[int, str], ...] = (
    (0x0266, "Razer Huntsman V2 Analog"),
    (0x0282, "Razer Huntsman Mini Analog"),
    (0x02A6, "Razer Huntsman V3 Pro"),
    (0x02A7, "Razer Huntsman V3 Pro Tenkeyless"),
    (0x02B0, "Razer Huntsman V3 Pro Mini"),
)

_STEELSERIES_APEX_MODELS: tuple[tuple[int, str], ...] = (
    (0x1610, "Apex Pro"),
    (0x1614, "Apex Pro TKL"),
    (0x1628, "Apex Pro TKL (2023)"),
    (0x162A, "Apex Pro TKL Wireless"),
    (0x162C, "Apex Pro Mini"),
    (0x162E, "Apex Pro Mini Wireless"),
    (0x1642, "Apex Pro Gen 3"),
    (0x1644, "Apex Pro TKL Gen 3"),
)

_OTHER_UNSUPPORTED_MODELS: tuple[tuple[int, int, str, str, str], ...] = (
    (
        0x1B1C,
        0x1BF0,
        "Corsair",
        "K70 MAX",
        "Corsair K70 MAX does not expose raw analog switch travel over HID.",
    ),
    (
        0x046D,
        0xC354,
        "Logitech",
        "G PRO X TKL RAPID",
        "Logitech G PRO X TKL RAPID only reports the single deepest key and lacks full per-key analog HID.",
    ),
    (
        0x3151,
        0x4015,
        "Akko / MonsGeek",
        "Akko MOD 007 HE / MonsGeek HE",
        "Akko / MonsGeek HE analog query mode disables normal digital typing and is not auto-enabled by he2midi.",
    ),
    (
        0x363D,
        0x0001,
        "Keydous",
        "Keydous HE Keyboard",
        "Keydous HE firmware omits key identifiers in analog reports and is unsupported.",
    ),
)

# Exact (vendor_id, product_id) entries take priority over vendor-wide (vendor_id, None) entries.
HARDWARE_DB: tuple[HardwareEntry, ...] = (
    *(
        HardwareEntry(vid, pid, vendor, model, "native", DeviceStatus.READY)
        for vid, pid, vendor, model in _NATIVE_MODELS
    ),
    *(
        HardwareEntry(
            vid,
            None,
            vendor,
            f"{vendor} HE Keyboard",
            "caveat",
            DeviceStatus.POLLING_STOCK_WARNING,
            f"{vendor} stock firmware uses polled analog mode. "
            "For lowest latency, consider flashing AnalogSense custom QMK push firmware.",
            help_url=KEYCHRON_CUSTOM_FW_URL,
        )
        for vid, vendor in _KEYCHRON_CAVEAT_VENDORS
    ),
    *(
        HardwareEntry(
            0x1532,
            pid,
            "Razer",
            model,
            "caveat",
            DeviceStatus.NEEDS_VENDOR_SOFTWARE,
            f"{model} detected — install and start Razer Synapse on Windows to enable analog HID output.",
            windows_only=True,
        )
        for pid, model in _RAZER_ANALOG_MODELS
    ),
    *(
        HardwareEntry(
            0x1038,
            pid,
            "SteelSeries",
            model,
            "unsupported",
            DeviceStatus.UNSUPPORTED_HARDWARE,
            f"SteelSeries {model} firmware does not expose raw per-key analog travel over HID.",
        )
        for pid, model in _STEELSERIES_APEX_MODELS
    ),
    *(
        HardwareEntry(vid, pid, vendor, model, "unsupported", DeviceStatus.UNSUPPORTED_HARDWARE, msg)
        for vid, pid, vendor, model, msg in _OTHER_UNSUPPORTED_MODELS
    ),
)

_BY_VID_PID: dict[tuple[int, int], HardwareEntry] = {
    (e.vendor_id, e.product_id): e for e in HARDWARE_DB if e.product_id is not None
}
_BY_VID: dict[int, HardwareEntry] = {
    e.vendor_id: e for e in HARDWARE_DB if e.product_id is None
}


def lookup_hardware(
    vendor_id: int,
    product_id: int,
    platform: str | None = None,
) -> HardwareEntry | None:
    """Look up hardware metadata by (VID, PID), adjusting Windows-only caveats per OS."""
    entry = _BY_VID_PID.get((vendor_id, product_id)) or _BY_VID.get(vendor_id)
    if entry is None:
        return None

    plat = platform if platform is not None else sys.platform
    if entry.windows_only and plat != "win32":
        return HardwareEntry(
            vendor_id=entry.vendor_id,
            product_id=entry.product_id,
            vendor_name=entry.vendor_name,
            model_name=entry.model_name,
            support_level="unsupported",
            default_status=DeviceStatus.UNSUPPORTED_HARDWARE,
            status_message=(
                f"{entry.vendor_name} analog output requires Windows vendor software "
                "(Razer Synapse) and is unavailable on this OS."
            ),
            windows_only=True,
            help_url=entry.help_url,
        )
    return entry


def build_diagnostic_descriptor(
    info: HidDeviceInfo,
    platform: str | None = None,
) -> InputDeviceDescriptor | None:
    """Return a diagnostic descriptor for known unsupported or Windows-only unmatched HID devices."""
    entry = lookup_hardware(info.vendor_id, info.product_id, platform=platform)
    if entry is None:
        return None
    if entry.support_level != "unsupported" and entry.default_status != DeviceStatus.NEEDS_VENDOR_SOFTWARE:
        return None

    serial_part = info.serial_number.strip() or f"if{info.interface_number}"
    device_id = f"hid:{info.vendor_id:04x}:{info.product_id:04x}:{serial_part}"
    return InputDeviceDescriptor(
        backend="hid",
        protocol_id="diagnostic",
        device_id=device_id,
        os_path=info.path,
        vendor_id=info.vendor_id,
        product_id=info.product_id,
        vendor_name=entry.vendor_name,
        product_name=info.product_string or entry.model_name,
        transport_mode=TransportMode.PUSH,
        status=entry.default_status,
        status_message=entry.status_message,
        is_precalibrated=False,
        raw_unit="norm",
    )
