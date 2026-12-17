"""Analog input backends, protocol adapters, hardware database, and device manager."""

from .base import (
    AnalogInputBackend,
    AnalogSample,
    DeviceBackendError,
    DeviceBusyError,
    DeviceSession,
    DeviceStatus,
    InputDeviceDescriptor,
    KeyId,
    LegacyAnalogInputBackend,
    SampleCallback,
    StatusCallback,
    TransportMode,
)
from .gamepad_win import GamepadDeviceSession, GamepadPoller, GamepadWinBackend
from .hardware_db import HARDWARE_DB, HardwareEntry, build_diagnostic_descriptor, lookup_hardware
from .hid_backend import HidBackend, HidDeviceSession
from .hid_transport import FakeHidHandle, FakeHidTransport, HidApiTransport, HidDeviceInfo, HidHandle, HidTransport
from .keycodes import (
    analogsense_scancode_to_key_id,
    format_hid_usage_label,
    format_key_label,
    hid_key_id,
)
from .manager import DeviceManager, create_default_device_manager

__all__ = [
    "AnalogInputBackend",
    "AnalogSample",
    "DeviceBackendError",
    "DeviceBusyError",
    "DeviceManager",
    "DeviceSession",
    "DeviceStatus",
    "FakeHidHandle",
    "FakeHidTransport",
    "GamepadDeviceSession",
    "GamepadPoller",
    "GamepadWinBackend",
    "HARDWARE_DB",
    "HardwareEntry",
    "HidApiTransport",
    "HidBackend",
    "HidDeviceInfo",
    "HidDeviceSession",
    "HidHandle",
    "HidTransport",
    "InputDeviceDescriptor",
    "KeyId",
    "LegacyAnalogInputBackend",
    "SampleCallback",
    "StatusCallback",
    "TransportMode",
    "analogsense_scancode_to_key_id",
    "build_diagnostic_descriptor",
    "create_default_device_manager",
    "format_hid_usage_label",
    "format_key_label",
    "hid_key_id",
    "lookup_hardware",
]
