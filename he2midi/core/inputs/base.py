"""Phase 2 normalized input backend interfaces, key identities, and shared sample types."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Callable, Literal


class TransportMode(str, Enum):
    PUSH = "push"        # Device streams input reports asynchronously (Wooting, Razer Synapse, custom QMK)
    POLLED = "polled"    # Host queries device periodically (SayoDevice, Keychron/Madlions stock)
    SDK = "sdk"          # Host-installed third-party C SDK (optional Wooting Analog SDK)
    GAMEPAD = "gamepad"  # OS gamepad API (Windows XInput/WinMM, future Linux evdev)


class DeviceStatus(str, Enum):
    READY = "ready"
    BUSY_IN_USE = "busy_in_use"                  # WebHID / vendor configurator holds interface or steals replies
    NEEDS_VENDOR_SOFTWARE = "needs_vendor_sw"    # e.g. Razer detected, Synapse not running
    PERMISSION_DENIED = "permission_denied"      # Future Linux udev / macOS Input Monitoring
    POLLING_STOCK_WARNING = "polling_stock"      # Connected & working, but stock firmware is polled/limited
    UNSUPPORTED_HARDWARE = "unsupported"         # Known broken/closed firmware (SteelSeries, Corsair, Akko, etc.)
    DISCONNECTED = "disconnected"
    ERROR = "error"


class DeviceBackendError(RuntimeError):
    """Base error for input device open/communication failures with structured status."""

    def __init__(self, message: str, status: DeviceStatus = DeviceStatus.ERROR) -> None:
        super().__init__(message)
        self.status = status


class DeviceBusyError(DeviceBackendError):
    """Raised when a device HID interface is locked or occupied by another app/WebHID tab."""

    def __init__(self, message: str) -> None:
        super().__init__(message, status=DeviceStatus.BUSY_IN_USE)


@dataclass(frozen=True, slots=True)
class KeyId:
    """Canonical cross-vendor analog input identifier.

    Canonical string form:
      - Standard USB HID keyboard keys: "hid:07:04" (A), "hid:07:e0" (Left Ctrl), "hid:07:64" (ISO Backslash)
      - Media/Consumer HID keys:        "hid:0c:e2"
      - Vendor keypad switches:         "vendor:sayo:0"
      - Unmapped matrix fallback:       "matrix:42"
      - Gamepad axes:                   "gamepad:xinput:0:lt", "gamepad:dinput:0:x"
    """

    namespace: Literal["hid", "vendor", "matrix", "gamepad"]
    code: str

    def to_string(self) -> str:
        return f"{self.namespace}:{self.code}"

    @classmethod
    def from_string(cls, raw: str) -> "KeyId":
        ns, _, rest = raw.partition(":")
        if ns not in ("hid", "vendor", "matrix", "gamepad") or not rest:
            raise ValueError(f"Invalid KeyId: {raw!r}")
        return cls(namespace=ns, code=rest)  # type: ignore[arg-type]


@dataclass(frozen=True)
class InputDeviceDescriptor:
    backend: str                     # "hid", "wooting_sdk", "gamepad_win", "gamepad_evdev"
    protocol_id: str                 # "wooting_v2", "wooting_v1", "sayo_v2", "drunkdeer", "nuphy", "keychron", "madlions", "razer_hid", "xinput"
    device_id: str                   # Stable across reconnects: e.g. "hid:31e3:1312:SN001" or "hid:8089:0009:if2"
    os_path: str | bytes             # Ephemeral OS handle path (hidapi path or controller index)
    vendor_id: int
    product_id: int
    vendor_name: str
    product_name: str
    transport_mode: TransportMode
    status: DeviceStatus = DeviceStatus.READY
    status_message: str = ""
    is_precalibrated: bool = True    # False only for uncalibrated raw axes
    raw_unit: str = "norm"           # "norm" | "um" | "u8" | "u10" | "mm" | "axis"
    key_count_hint: int = 0


@dataclass(frozen=True, slots=True)
class AnalogSample:
    """Single normalized analog reading emitted by a DeviceSession."""

    device_id: str
    key_id: str          # KeyId.to_string()
    normalized: float    # Clamped 0.0..1.0 physical travel (used uniformly by Bind/Learn & DSP)
    raw_value: float     # Native sensor reading (e.g. microns for Sayo, 0..1023 for Wooting v2, 0..1 for norm)
    raw_unit: str        # Display unit: "um", "mm", "u8", "u10", "norm"
    timestamp: float     # Monotonic time.perf_counter() at packet arrival


SampleCallback = Callable[[list[AnalogSample]], None]
StatusCallback = Callable[[str, DeviceStatus, str], None]


class DeviceSession(ABC):
    """Live connection to a single physical input device, running its own I/O lifecycle."""

    @property
    @abstractmethod
    def descriptor(self) -> InputDeviceDescriptor: ...

    @abstractmethod
    def start(self, on_samples: SampleCallback, on_status: StatusCallback) -> None:
        """Open hardware handle and start background push-reader or bounded poll worker."""

    @abstractmethod
    def stop(self) -> None:
        """Stop worker cleanly and release OS handles."""

    def set_watched_keys(self, key_ids: set[str] | None) -> None:
        """Optional hint: restrict polled devices (e.g. SayoDevice) to active bound keys, or None for all."""


class AnalogInputBackend(ABC):
    """Provider for one input tier (Direct HID, optional Wooting SDK, or OS Gamepad)."""

    name: str = "base"
    tier: int = 1  # 1 = Direct HID, 2 = Optional SDK, 3 = Gamepad Fallback

    @abstractmethod
    def discover(self) -> list[InputDeviceDescriptor]:
        """Enumerate currently attached devices (including diagnostic/unsupported entries)."""

    @abstractmethod
    def create_session(self, descriptor: InputDeviceDescriptor) -> DeviceSession:
        """Instantiate a DeviceSession for a discovered descriptor."""


# ---------------------------------------------------------------------------
# Transitional v0.1 legacy interface (retained until Milestone 2.2 refactors
# SayoHidBackend, GamepadWinBackend, and MidiEngine to DeviceSession).
# ---------------------------------------------------------------------------

class LegacyAnalogInputBackend(ABC):
    """Legacy single-device polling interface used by v0.1 backends during Milestone 2.1."""

    name: str = "base"

    @abstractmethod
    def open(self) -> bool:
        """Open connection to hardware/OS API. Returns True if at least one device is ready."""

    @abstractmethod
    def close(self) -> None:
        """Release hardware handles."""

    @abstractmethod
    def read_channels(self) -> dict[int, float]:
        """Return mapping of channel_index -> raw analog value."""
