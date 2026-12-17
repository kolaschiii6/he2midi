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


# Exact (vendor_id, product_id) entries take priority over vendor-wide (vendor_id, None) entries.
HARDWARE_DB: tuple[HardwareEntry, ...] = (
    # --- Native Tier 1 HE Keyboards & Keypads ---
    HardwareEntry(
        vendor_id=0x8089,
        product_id=None,
        vendor_name="SayoDevice",
        model_name="SayoDevice HE Keypad",
        support_level="native",
        default_status=DeviceStatus.READY,
    ),
    HardwareEntry(
        vendor_id=0x31E3,
        product_id=None,
        vendor_name="Wooting",
        model_name="Wooting Analog Keyboard",
        support_level="native",
        default_status=DeviceStatus.READY,
    ),
    HardwareEntry(
        vendor_id=0x03EB,
        product_id=0xFF01,
        vendor_name="Wooting",
        model_name="Wooting One",
        support_level="native",
        default_status=DeviceStatus.READY,
    ),
    HardwareEntry(
        vendor_id=0x03EB,
        product_id=0xFF02,
        vendor_name="Wooting",
        model_name="Wooting Two",
        support_level="native",
        default_status=DeviceStatus.READY,
    ),
    HardwareEntry(
        vendor_id=0x352D,
        product_id=None,
        vendor_name="DrunkDeer",
        model_name="DrunkDeer HE Keyboard",
        support_level="native",
        default_status=DeviceStatus.READY,
    ),
    HardwareEntry(
        vendor_id=0x19F5,
        product_id=None,
        vendor_name="NuPhy",
        model_name="NuPhy HE Keyboard",
        support_level="native",
        default_status=DeviceStatus.READY,
    ),
    HardwareEntry(
        vendor_id=0x373B,
        product_id=None,
        vendor_name="Madlions",
        model_name="Madlions MAD HE Keyboard",
        support_level="native",
        default_status=DeviceStatus.READY,
    ),
    # --- Caveat / Stock-Polled / Vendor-Software-Dependent HE Keyboards ---
    HardwareEntry(
        vendor_id=0x3434,
        product_id=None,
        vendor_name="Keychron",
        model_name="Keychron HE Keyboard",
        support_level="caveat",
        default_status=DeviceStatus.POLLING_STOCK_WARNING,
        status_message=(
            "Keychron stock firmware uses polled analog mode. "
            "For lowest latency, consider flashing AnalogSense custom QMK push firmware."
        ),
        help_url=KEYCHRON_CUSTOM_FW_URL,
    ),
    HardwareEntry(
        vendor_id=0x362D,
        product_id=None,
        vendor_name="Lemokey",
        model_name="Lemokey HE Keyboard",
        support_level="caveat",
        default_status=DeviceStatus.POLLING_STOCK_WARNING,
        status_message=(
            "Lemokey stock firmware uses polled analog mode. "
            "For lowest latency, consider flashing AnalogSense custom QMK push firmware."
        ),
        help_url=KEYCHRON_CUSTOM_FW_URL,
    ),
    # Razer Huntsman Analog family (exact analog PIDs to avoid matching Razer mice/headsets)
    HardwareEntry(
        vendor_id=0x1532,
        product_id=0x0266,
        vendor_name="Razer",
        model_name="Razer Huntsman V2 Analog",
        support_level="caveat",
        default_status=DeviceStatus.NEEDS_VENDOR_SOFTWARE,
        status_message=(
            "Razer Huntsman V2 Analog detected — install and start Razer Synapse on Windows "
            "to enable analog HID output."
        ),
        windows_only=True,
    ),
    HardwareEntry(
        vendor_id=0x1532,
        product_id=0x0282,
        vendor_name="Razer",
        model_name="Razer Huntsman Mini Analog",
        support_level="caveat",
        default_status=DeviceStatus.NEEDS_VENDOR_SOFTWARE,
        status_message=(
            "Razer Huntsman Mini Analog detected — install and start Razer Synapse on Windows "
            "to enable analog HID output."
        ),
        windows_only=True,
    ),
    HardwareEntry(
        vendor_id=0x1532,
        product_id=0x02A6,
        vendor_name="Razer",
        model_name="Razer Huntsman V3 Pro",
        support_level="caveat",
        default_status=DeviceStatus.NEEDS_VENDOR_SOFTWARE,
        status_message=(
            "Razer Huntsman V3 Pro detected — install and start Razer Synapse on Windows "
            "to enable analog HID output."
        ),
        windows_only=True,
    ),
    HardwareEntry(
        vendor_id=0x1532,
        product_id=0x02A7,
        vendor_name="Razer",
        model_name="Razer Huntsman V3 Pro Tenkeyless",
        support_level="caveat",
        default_status=DeviceStatus.NEEDS_VENDOR_SOFTWARE,
        status_message=(
            "Razer Huntsman V3 Pro Tenkeyless detected — install and start Razer Synapse on Windows "
            "to enable analog HID output."
        ),
        windows_only=True,
    ),
    HardwareEntry(
        vendor_id=0x1532,
        product_id=0x02B0,
        vendor_name="Razer",
        model_name="Razer Huntsman V3 Pro Mini",
        support_level="caveat",
        default_status=DeviceStatus.NEEDS_VENDOR_SOFTWARE,
        status_message=(
            "Razer Huntsman V3 Pro Mini detected — install and start Razer Synapse on Windows "
            "to enable analog HID output."
        ),
        windows_only=True,
    ),
    # --- Known Unsupported / Fundamentally Limited HE Hardware ---
    # SteelSeries Apex Pro family
    HardwareEntry(
        vendor_id=0x1038,
        product_id=0x1610,
        vendor_name="SteelSeries",
        model_name="Apex Pro",
        support_level="unsupported",
        default_status=DeviceStatus.UNSUPPORTED_HARDWARE,
        status_message=(
            "SteelSeries Apex Pro firmware does not expose raw per-key analog travel over HID."
        ),
    ),
    HardwareEntry(
        vendor_id=0x1038,
        product_id=0x1614,
        vendor_name="SteelSeries",
        model_name="Apex Pro TKL",
        support_level="unsupported",
        default_status=DeviceStatus.UNSUPPORTED_HARDWARE,
        status_message=(
            "SteelSeries Apex Pro TKL firmware does not expose raw per-key analog travel over HID."
        ),
    ),
    HardwareEntry(
        vendor_id=0x1038,
        product_id=0x1628,
        vendor_name="SteelSeries",
        model_name="Apex Pro TKL (2023)",
        support_level="unsupported",
        default_status=DeviceStatus.UNSUPPORTED_HARDWARE,
        status_message=(
            "SteelSeries Apex Pro firmware does not expose raw per-key analog travel over HID."
        ),
    ),
    HardwareEntry(
        vendor_id=0x1038,
        product_id=0x162A,
        vendor_name="SteelSeries",
        model_name="Apex Pro TKL Wireless",
        support_level="unsupported",
        default_status=DeviceStatus.UNSUPPORTED_HARDWARE,
        status_message=(
            "SteelSeries Apex Pro firmware does not expose raw per-key analog travel over HID."
        ),
    ),
    HardwareEntry(
        vendor_id=0x1038,
        product_id=0x162C,
        vendor_name="SteelSeries",
        model_name="Apex Pro Mini",
        support_level="unsupported",
        default_status=DeviceStatus.UNSUPPORTED_HARDWARE,
        status_message=(
            "SteelSeries Apex Pro Mini firmware does not expose raw per-key analog travel over HID."
        ),
    ),
    HardwareEntry(
        vendor_id=0x1038,
        product_id=0x162E,
        vendor_name="SteelSeries",
        model_name="Apex Pro Mini Wireless",
        support_level="unsupported",
        default_status=DeviceStatus.UNSUPPORTED_HARDWARE,
        status_message=(
            "SteelSeries Apex Pro Mini firmware does not expose raw per-key analog travel over HID."
        ),
    ),
    HardwareEntry(
        vendor_id=0x1038,
        product_id=0x1642,
        vendor_name="SteelSeries",
        model_name="Apex Pro Gen 3",
        support_level="unsupported",
        default_status=DeviceStatus.UNSUPPORTED_HARDWARE,
        status_message=(
            "SteelSeries Apex Pro firmware does not expose raw per-key analog travel over HID."
        ),
    ),
    HardwareEntry(
        vendor_id=0x1038,
        product_id=0x1644,
        vendor_name="SteelSeries",
        model_name="Apex Pro TKL Gen 3",
        support_level="unsupported",
        default_status=DeviceStatus.UNSUPPORTED_HARDWARE,
        status_message=(
            "SteelSeries Apex Pro firmware does not expose raw per-key analog travel over HID."
        ),
    ),
    # Corsair K70 MAX
    HardwareEntry(
        vendor_id=0x1B1C,
        product_id=0x1BF0,
        vendor_name="Corsair",
        model_name="K70 MAX",
        support_level="unsupported",
        default_status=DeviceStatus.UNSUPPORTED_HARDWARE,
        status_message=(
            "Corsair K70 MAX does not expose raw analog switch travel over HID."
        ),
    ),
    # Logitech G PRO X TKL RAPID
    HardwareEntry(
        vendor_id=0x046D,
        product_id=0xC354,
        vendor_name="Logitech",
        model_name="G PRO X TKL RAPID",
        support_level="unsupported",
        default_status=DeviceStatus.UNSUPPORTED_HARDWARE,
        status_message=(
            "Logitech G PRO X TKL RAPID only reports the single deepest key and lacks full per-key analog HID."
        ),
    ),
    # Akko / MonsGeek HE boards (analog mode disables normal digital typing)
    HardwareEntry(
        vendor_id=0x3151,
        product_id=0x4015,
        vendor_name="Akko / MonsGeek",
        model_name="Akko MOD 007 HE / MonsGeek HE",
        support_level="unsupported",
        default_status=DeviceStatus.UNSUPPORTED_HARDWARE,
        status_message=(
            "Akko / MonsGeek HE analog query mode disables normal digital typing and is not auto-enabled by he2midi."
        ),
    ),
    # Keydous HE (omits key IDs in analog reports)
    HardwareEntry(
        vendor_id=0x363D,
        product_id=0x0001,
        vendor_name="Keydous",
        model_name="Keydous HE Keyboard",
        support_level="unsupported",
        default_status=DeviceStatus.UNSUPPORTED_HARDWARE,
        status_message=(
            "Keydous HE firmware omits key identifiers in analog reports and is unsupported."
        ),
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
