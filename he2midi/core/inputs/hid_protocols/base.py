"""Base class and shared helpers for per-vendor Direct HID analog protocol adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..base import AnalogSample, InputDeviceDescriptor, TransportMode
from ..hid_transport import HidDeviceInfo, HidHandle


def build_stable_hid_device_id(info: HidDeviceInfo) -> str:
    """Build a stable, cross-reconnect device ID for an HID interface."""
    serial = info.serial_number.strip()
    if serial:
        return f"hid:{info.vendor_id:04x}:{info.product_id:04x}:{serial}"
    return f"hid:{info.vendor_id:04x}:{info.product_id:04x}:if{info.interface_number}"


class HidProtocolAdapter(ABC):
    """Stateless parser/poller for one vendor's HID analog report protocol."""

    protocol_id: str = "base"
    vendor_name: str = "Unknown"
    transport_mode: TransportMode = TransportMode.PUSH
    default_poll_hz: int = 500
    consecutive_miss_limit: int = 20
    busy_message: str = (
        "Device HID interface is busy or occupied by another app. "
        "Close any vendor configurator or WebHID browser tab and reconnect."
    )

    @abstractmethod
    def match(self, info: HidDeviceInfo) -> InputDeviceDescriptor | None:
        """Return an InputDeviceDescriptor if `info` matches this vendor/protocol, else None."""

    def initialize(self, handle: HidHandle) -> None:
        """Optional handshake / stale-buffer drain on open (read-only where possible)."""

    def parse_input_report(
        self,
        report: bytes,
        device_id: str,
        timestamp: float,
    ) -> list[AnalogSample]:
        """Parse a push-streamed HID input report into normalized AnalogSamples."""
        return []

    def poll_once(
        self,
        handle: HidHandle,
        device_id: str,
        watched_keys: set[str] | None,
        timestamp: float,
    ) -> list[AnalogSample]:
        """Perform one bounded read-only poll cycle for POLLED devices."""
        return []
