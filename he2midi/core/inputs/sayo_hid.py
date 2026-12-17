"""Backward-compatible wrapper around SayoV2Adapter (Direct SayoDevice VID 0x8089 HID)."""

from __future__ import annotations

from .base import DeviceBusyError, LegacyAnalogInputBackend
from .hid_protocols.sayo_v2 import (
    CMD_ANALOG_KEY_INFO,
    SAYO_VID,
    SayoV2Adapter,
    build_sayo_v2_read_packet,
)
from .hid_transport import HidApiTransport, HidHandle, HidTransport


class SayoDeviceBusyError(DeviceBusyError):
    """Raised when SayoDevice HID interface is locked (e.g., by sayodevice.com WebHID)."""


_build_v2_read_packet = build_sayo_v2_read_packet


class SayoHidBackend(LegacyAnalogInputBackend):
    """Legacy wrapper delegating to SayoV2Adapter + HidTransport."""

    name = "sayo_hid"

    def __init__(self, num_keys: int = 3, transport: HidTransport | None = None) -> None:
        self._transport: HidTransport = transport if transport is not None else HidApiTransport()
        self._adapter = SayoV2Adapter(num_keys=num_keys)
        self._dev: HidHandle | None = None
        self._device_id: str = "hid:8089:0000:legacy"
        self._num_keys = num_keys
        self._channels: dict[int, float] = {i: 0.0 for i in range(num_keys)}
        self._active_key: int | None = None
        self.product_name: str = "SayoDevice O3C"

    def set_active_key(self, key_index: int | None) -> None:
        if key_index is not None and 0 <= key_index < self._num_keys:
            self._active_key = key_index
        else:
            self._active_key = None

    def open(self) -> bool:
        self.close()
        devices = self._transport.enumerate(SAYO_VID)
        if not devices:
            return False

        last_err: Exception | None = None
        for info in devices:
            desc = self._adapter.match(info)
            if desc is None:
                continue
            try:
                dev = self._transport.open_path(info.path)
                self._adapter.initialize(dev)
                self._dev = dev
                self._device_id = desc.device_id
                self.product_name = desc.product_name
                return True
            except Exception as exc:
                last_err = exc

        if last_err is not None:
            raise SayoDeviceBusyError(self._adapter.busy_message) from last_err
        return False

    def close(self) -> None:
        if self._dev is not None:
            try:
                self._dev.close()
            except Exception:
                pass
            self._dev = None

    def read_channels(self) -> dict[int, float]:
        if self._dev is None:
            return self._channels
        watched = {f"vendor:sayo:{self._active_key}"} if self._active_key is not None else None
        try:
            samples = self._adapter.poll_once(self._dev, self._device_id, watched, timestamp=0.0)
        except OSError:
            return self._channels
        for s in samples:
            if s.key_id.startswith("vendor:sayo:"):
                try:
                    idx = int(s.key_id.split(":")[-1])
                    self._channels[idx] = s.raw_value
                except ValueError:
                    pass
        return self._channels


__all__ = [
    "CMD_ANALOG_KEY_INFO",
    "SAYO_VID",
    "SayoDeviceBusyError",
    "SayoHidBackend",
    "_build_v2_read_packet",
]
