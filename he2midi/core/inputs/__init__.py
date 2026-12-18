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
    SampleCallback,
    StatusCallback,
    TransportMode,
)
from .gamepad_win import GamepadDeviceSession, GamepadPoller, GamepadWinBackend
from .hardware_db import HARDWARE_DB, HardwareEntry, build_diagnostic_descriptor, lookup_hardware
from .hid_backend import HidBackend, HidDeviceSession
from .hid_transport import HidApiTransport, HidDeviceInfo, HidHandle, HidTransport
from .keycodes import (
    analogsense_scancode_to_key_id,
    format_hid_usage_label,
    format_key_label,
    hid_key_id,
)
from .manager import DeviceManager, create_default_device_manager
from .wooting_sdk import (
    CtypesWootingSdkClient,
    WootingSdkBackend,
    WootingSdkClient,
    WootingSdkDeviceInfo,
    WootingSdkError,
    WootingSdkSession,
    default_sdk_search_paths,
    find_host_sdk_library,
    is_64bit_process,
    is_compatible_binary,
)

__all__ = [
    "AnalogInputBackend",
    "AnalogSample",
    "CtypesWootingSdkClient",
    "DeviceBackendError",
    "DeviceBusyError",
    "DeviceManager",
    "DeviceSession",
    "DeviceStatus",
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
    "SampleCallback",
    "StatusCallback",
    "TransportMode",
    "WootingSdkBackend",
    "WootingSdkClient",
    "WootingSdkDeviceInfo",
    "WootingSdkError",
    "WootingSdkSession",
    "analogsense_scancode_to_key_id",
    "build_diagnostic_descriptor",
    "create_default_device_manager",
    "default_sdk_search_paths",
    "find_host_sdk_library",
    "format_hid_usage_label",
    "format_key_label",
    "hid_key_id",
    "is_64bit_process",
    "is_compatible_binary",
    "lookup_hardware",
]
