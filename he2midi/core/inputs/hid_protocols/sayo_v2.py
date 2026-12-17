"""SayoDevice O3C / HE keypad raw HID protocol adapter (VID 0x8089, API v2 cmd 0x1C)."""

from __future__ import annotations

import struct

from ..base import AnalogSample, DeviceStatus, InputDeviceDescriptor, TransportMode
from ..hid_transport import HidDeviceInfo, HidHandle
from .base import HidProtocolAdapter, build_stable_hid_device_id

SAYO_VID = 0x8089
SAYO_USAGE_PAGE = 0xFF11
SAYO_REPORT_ID = 0x21
CMD_ANALOG_KEY_INFO = 0x1C
DEFAULT_MAX_TRAVEL_UM = 3950.0
_MIN_VALID_MAX_TRAVEL_UM = 500
_MAX_VALID_MAX_TRAVEL_UM = 10000
_MAX_SUPPORTED_KEYS = 16


def build_sayo_v2_read_packet(cmd_id: int, index: int = 0, echo: int = 3) -> bytes:
    """Build a 64-byte SayoDevice API v2 read-only packet (report 0x21)."""
    buf = bytearray(64)
    buf[0] = SAYO_REPORT_ID
    buf[1] = echo & 0xFF
    struct.pack_into("<HBB", buf, 4, 4, cmd_id & 0xFF, index & 0xFF)

    total = 0
    for i in range(0, 64, 2):
        total = (total + (buf[i] | (buf[i + 1] << 8))) & 0xFFFF
    struct.pack_into("<H", buf, 2, total)
    return bytes(buf)


def build_sayo_v2_reply_packet(
    key_index: int,
    travel_um: int,
    max_travel_um: int = 3950,
    raw_adc: int = 0,
    rest_adc: int = 0,
    bottom_adc: int = 0,
    echo: int = 3,
) -> bytes:
    """Build a synthetic 64-byte SayoDevice API v2 cmd 0x1C reply (useful for fixtures/tests)."""
    buf = bytearray(64)
    buf[0] = SAYO_REPORT_ID
    buf[1] = echo & 0xFF
    struct.pack_into("<HBB", buf, 4, 28, CMD_ANALOG_KEY_INFO, key_index & 0xFF)
    fields = [0] * 12
    fields[0] = max(0, min(0xFFFF, int(raw_adc)))
    fields[1] = max(0, min(0xFFFF, int(travel_um)))
    fields[2] = max(0, min(0xFFFF, int(rest_adc)))
    fields[3] = max(0, min(0xFFFF, int(bottom_adc)))
    fields[9] = max(0, min(0xFFFF, int(max_travel_um)))
    struct.pack_into("<12H", buf, 8, *fields)
    return bytes(buf)


class SayoV2Adapter(HidProtocolAdapter):
    """Reads firmware-calibrated Hall Effect switch travel (microns) from SayoDevice keypads."""

    protocol_id = "sayo_v2"
    vendor_name = "SayoDevice"
    transport_mode = TransportMode.POLLED
    default_poll_hz = 500
    consecutive_miss_limit = 20
    busy_message = (
        "SayoDevice is not responding or is locked by another app. "
        "Close sayodevice.com or any WebHID configurator tab and click Reconnect."
    )

    def __init__(self, num_keys: int = 3) -> None:
        self._num_keys = max(1, min(_MAX_SUPPORTED_KEYS, int(num_keys)))
        self._poll_packets: dict[int, bytes] = {
            i: build_sayo_v2_read_packet(CMD_ANALOG_KEY_INFO, i)
            for i in range(_MAX_SUPPORTED_KEYS)
        }

    def match(self, info: HidDeviceInfo) -> InputDeviceDescriptor | None:
        if info.vendor_id != SAYO_VID or info.usage_page != SAYO_USAGE_PAGE:
            return None
        return InputDeviceDescriptor(
            backend="hid",
            protocol_id=self.protocol_id,
            device_id=build_stable_hid_device_id(info),
            os_path=info.path,
            vendor_id=info.vendor_id,
            product_id=info.product_id,
            vendor_name=self.vendor_name,
            product_name=info.product_string or "SayoDevice O3C",
            transport_mode=self.transport_mode,
            status=DeviceStatus.READY,
            is_precalibrated=True,
            raw_unit="um",
            key_count_hint=self._num_keys,
        )

    def initialize(self, handle: HidHandle) -> None:
        handle.set_nonblocking(True)
        # Drain any stale queued packets before starting live polls (bounded)
        for _ in range(32):
            if not handle.read(64):
                break

    def _keys_for_watch_set(self, watched_keys: set[str] | None) -> list[int]:
        if watched_keys is None:
            return list(range(self._num_keys))
        indices: list[int] = []
        for kid in watched_keys:
            if kid.startswith("vendor:sayo:"):
                try:
                    idx = int(kid.split(":")[-1])
                except ValueError:
                    continue
                if 0 <= idx < _MAX_SUPPORTED_KEYS:
                    indices.append(idx)
        return sorted(set(indices))

    def parse_reply_packet(
        self,
        data: bytes | list[int],
        device_id: str,
        timestamp: float,
    ) -> AnalogSample | None:
        """Parse one 64-byte SayoDevice API v2 cmd 0x1C reply into an AnalogSample."""
        if len(data) < 32:
            return None
        if data[0] != SAYO_REPORT_ID or data[6] != CMD_ANALOG_KEY_INFO:
            return None

        key_idx = data[7]
        if not (0 <= key_idx < _MAX_SUPPORTED_KEYS):
            return None

        # Payload at offset 8: <12H
        # field[0] = raw_adc, field[1] = travel_um (bytes 10..11),
        # field[2] = rest_adc, field[3] = bottom_adc,
        # field[9] = max_travel_um (bytes 26..27, e.g. 3950)
        travel_um = data[10] | (data[11] << 8)
        raw_max_travel_um = data[26] | (data[27] << 8)
        if _MIN_VALID_MAX_TRAVEL_UM <= raw_max_travel_um <= _MAX_VALID_MAX_TRAVEL_UM:
            max_travel = float(raw_max_travel_um)
        else:
            max_travel = DEFAULT_MAX_TRAVEL_UM

        normalized = max(0.0, min(1.0, float(travel_um) / max_travel))
        return AnalogSample(
            device_id=device_id,
            key_id=f"vendor:sayo:{key_idx}",
            normalized=normalized,
            raw_value=float(travel_um),
            raw_unit="um",
            timestamp=timestamp,
        )

    def poll_once(
        self,
        handle: HidHandle,
        device_id: str,
        watched_keys: set[str] | None,
        timestamp: float,
    ) -> list[AnalogSample]:
        keys_to_poll = self._keys_for_watch_set(watched_keys)
        if not keys_to_poll:
            return []

        for k in keys_to_poll:
            handle.write(self._poll_packets[k])

        latest_by_key: dict[str, AnalogSample] = {}
        # Read available replies (draining interleaved 0xFF heartbeats or extra queued packets)
        max_reads = max(6, len(keys_to_poll) * 3 + 2)
        for _ in range(max_reads):
            data = handle.read(64, timeout_ms=2)
            if not data:
                break
            sample = self.parse_reply_packet(data, device_id=device_id, timestamp=timestamp)
            if sample is not None:
                latest_by_key[sample.key_id] = sample
                if len(latest_by_key) >= len(keys_to_poll):
                    # Check once more non-blocking? Keep reading only if queue isn't empty;
                    # stopping once all polled keys answered keeps latency minimal.
                    break

        return list(latest_by_key.values())
