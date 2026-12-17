"""Direct SayoDevice O3C (VID 0x8089) raw HID analog key-travel reader (API v2 cmd 0x1C)."""

from __future__ import annotations

import struct
import hid

from .base import DeviceBusyError, LegacyAnalogInputBackend

SAYO_VID = 0x8089
CMD_ANALOG_KEY_INFO = 0x1C


class SayoDeviceBusyError(DeviceBusyError):
    """Raised when SayoDevice HID interface is locked (e.g., by sayodevice.com WebHID)."""


def _build_v2_read_packet(cmd_id: int, index: int = 0, echo: int = 3) -> bytes:
    """Build a 64-byte SayoDevice API v2 read-only packet (report 0x21)."""
    buf = bytearray(64)
    buf[0] = 0x21
    buf[1] = echo
    struct.pack_into("<HBB", buf, 4, 4, cmd_id, index)

    total = 0
    for i in range(0, 64, 2):
        total = (total + (buf[i] | (buf[i + 1] << 8))) & 0xFFFF
    struct.pack_into("<H", buf, 2, total)
    return bytes(buf)


class SayoHidBackend(LegacyAnalogInputBackend):
    """Reads firmware-calibrated Hall Effect switch travel (microns) from SayoDevice O3C."""

    name = "sayo_hid"

    def __init__(self, num_keys: int = 3) -> None:
        self._dev: hid.device | None = None
        self._num_keys = num_keys
        self._channels: dict[int, float] = {i: 0.0 for i in range(num_keys)}
        self._poll_packets: list[bytes] = [
            _build_v2_read_packet(CMD_ANALOG_KEY_INFO, i) for i in range(num_keys)
        ]
        self._active_key: int | None = None
        self.product_name: str = "SayoDevice O3C"

    def set_active_key(self, key_index: int | None) -> None:
        """Restrict polling to a single key index for maximum speed (or None for all keys)."""
        if key_index is not None and 0 <= key_index < self._num_keys:
            self._active_key = key_index
        else:
            self._active_key = None

    def open(self) -> bool:
        self.close()
        devices = hid.enumerate(SAYO_VID)
        if not devices:
            return False

        # API v2 64-byte endpoint is UsagePage 0xFF11 (Report ID 0x21)
        candidates = [d for d in devices if d["usage_page"] == 0xFF11]
        if not candidates:
            return False

        last_err: Exception | None = None
        for cand in candidates:
            try:
                dev = hid.device()
                dev.open_path(cand["path"])
                dev.set_nonblocking(True)
                # Drain any stale queued packets
                while dev.read(64):
                    pass
                self._dev = dev
                self.product_name = cand.get("product_string") or "SayoDevice O3C"
                return True
            except Exception as exc:
                last_err = exc

        if last_err is not None:
            raise SayoDeviceBusyError(
                "SayoDevice found but could not be opened. "
                "Please close sayodevice.com or any WebHID configurator tab and retry."
            ) from last_err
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

        keys_to_poll = (
            [self._active_key] if self._active_key is not None else range(self._num_keys)
        )

        for k in keys_to_poll:
            try:
                self._dev.write(self._poll_packets[k])
            except Exception:
                continue

        # Read available responses (non-blocking drain, plus short wait if response is in flight)
        for _ in range(len(keys_to_poll) + 2):
            try:
                data = self._dev.read(64, timeout_ms=2)
            except Exception:
                break
            if not data:
                break
            self._parse_packet(data)

        return self._channels

    def _parse_packet(self, data: list[int]) -> None:
        if len(data) < 32:
            return
        if data[0] != 0x21 or data[6] != CMD_ANALOG_KEY_INFO:
            return

        key_idx = data[7]
        if 0 <= key_idx < self._num_keys:
            # Payload at offset 8: <12H
            # field[0] = raw_adc, field[1] = travel_um (0..max_travel_um),
            # field[2] = rest_adc, field[3] = bottom_adc, field[9] = max_travel_um (e.g. 3950)
            travel_um = data[10] | (data[11] << 8)
            self._channels[key_idx] = float(travel_um)
