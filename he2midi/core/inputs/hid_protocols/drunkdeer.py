"""DrunkDeer Hall Effect keyboard Direct HID adapter (VID 0x352D, Usage Page 0xFF00).

Protocol layout and 21-column matrix map adapted from the MIT-licensed AnalogSense.js
and Soup projects (Copyright (c) Calamity, Inc.; see THIRD_PARTY_NOTICES.md).
"""

from __future__ import annotations

from ..base import AnalogSample, DeviceStatus, InputDeviceDescriptor, TransportMode
from ..hid_transport import HidDeviceInfo, HidHandle
from ..keycodes import analogsense_scancode_to_key_id
from .base import HidProtocolAdapter, build_stable_hid_device_id

DRUNKDEER_VID = 0x352D
DRUNKDEER_USAGE_PAGE = 0xFF00
DRUNKDEER_REPORT_ID = 0x04
DRUNKDEER_MAX_TRAVEL = 40.0
DRUNKDEER_CHUNK_PAYLOAD_LEN = 59  # 64 - 5 bytes per chunk (3 chunks = 177 matrix positions)

DRUNKDEER_MODEL_NAMES: dict[int, str] = {
    0x2382: "DrunkDeer G65",
    0x2383: "DrunkDeer A75",
    0x2384: "DrunkDeer G60",
    0x2386: "DrunkDeer G75",
    0x2391: "DrunkDeer G75 JP",
}

DRUNKDEER_POLL_PACKET: bytes = bytes([DRUNKDEER_REPORT_ID, 0xB6, 0x03, 0x01]) + bytes(60)

# 6-row x 21-column DrunkDeer matrix index -> AnalogSense/HID scancode.
# Includes ANSI + ISO physical slots (ISO Hash at row 3 col 12, ISO Backslash at row 4 col 1).
DRUNKDEER_MATRIX_TO_SCANCODE: dict[int, int] = {
    # Row 0
    (0 * 21) + 0: 0x29,   # Esc
    (0 * 21) + 2: 0x3A,   # F1
    (0 * 21) + 3: 0x3B,   # F2
    (0 * 21) + 4: 0x3C,   # F3
    (0 * 21) + 5: 0x3D,   # F4
    (0 * 21) + 6: 0x3E,   # F5
    (0 * 21) + 7: 0x3F,   # F6
    (0 * 21) + 8: 0x40,   # F7
    (0 * 21) + 9: 0x41,   # F8
    (0 * 21) + 10: 0x42,  # F9
    (0 * 21) + 11: 0x43,  # F10
    (0 * 21) + 12: 0x44,  # F11
    (0 * 21) + 13: 0x45,  # F12
    (0 * 21) + 14: 0x4C,  # Delete
    # Row 1
    (1 * 21) + 0: 0x35,   # `
    (1 * 21) + 1: 0x1E,   # 1
    (1 * 21) + 2: 0x1F,   # 2
    (1 * 21) + 3: 0x20,   # 3
    (1 * 21) + 4: 0x21,   # 4
    (1 * 21) + 5: 0x22,   # 5
    (1 * 21) + 6: 0x23,   # 6
    (1 * 21) + 7: 0x24,   # 7
    (1 * 21) + 8: 0x25,   # 8
    (1 * 21) + 9: 0x26,   # 9
    (1 * 21) + 10: 0x27,  # 0
    (1 * 21) + 11: 0x2D,  # -
    (1 * 21) + 12: 0x2E,  # =
    (1 * 21) + 13: 0x2A,  # Backspace
    (1 * 21) + 15: 0x4A,  # Home
    # Row 2
    (2 * 21) + 0: 0x2B,   # Tab
    (2 * 21) + 1: 0x14,   # Q
    (2 * 21) + 2: 0x1A,   # W
    (2 * 21) + 3: 0x08,   # E
    (2 * 21) + 4: 0x15,   # R
    (2 * 21) + 5: 0x17,   # T
    (2 * 21) + 6: 0x1C,   # Y
    (2 * 21) + 7: 0x18,   # U
    (2 * 21) + 8: 0x0C,   # I
    (2 * 21) + 9: 0x12,   # O
    (2 * 21) + 10: 0x13,  # P
    (2 * 21) + 11: 0x2F,  # [
    (2 * 21) + 12: 0x30,  # ]
    (2 * 21) + 13: 0x31,  # Backslash
    (2 * 21) + 15: 0x4B,  # Page Up
    # Row 3
    (3 * 21) + 0: 0x39,   # Caps Lock
    (3 * 21) + 1: 0x04,   # A
    (3 * 21) + 2: 0x16,   # S
    (3 * 21) + 3: 0x07,   # D
    (3 * 21) + 4: 0x09,   # F
    (3 * 21) + 5: 0x0A,   # G
    (3 * 21) + 6: 0x0B,   # H
    (3 * 21) + 7: 0x0D,   # J
    (3 * 21) + 8: 0x0E,   # K
    (3 * 21) + 9: 0x0F,   # L
    (3 * 21) + 10: 0x33,  # ;
    (3 * 21) + 11: 0x34,  # '
    (3 * 21) + 12: 0x32,  # ISO Hash
    (3 * 21) + 13: 0x28,  # Enter
    (3 * 21) + 15: 0x4E,  # Page Down
    # Row 4
    (4 * 21) + 0: 0xE1,   # Left Shift
    (4 * 21) + 1: 0x64,   # ISO Backslash
    (4 * 21) + 2: 0x1D,   # Z
    (4 * 21) + 3: 0x1B,   # X
    (4 * 21) + 4: 0x06,   # C
    (4 * 21) + 5: 0x19,   # V
    (4 * 21) + 6: 0x05,   # B
    (4 * 21) + 7: 0x11,   # N
    (4 * 21) + 8: 0x10,   # M
    (4 * 21) + 9: 0x36,   # ,
    (4 * 21) + 10: 0x37,  # .
    (4 * 21) + 11: 0x38,  # /
    (4 * 21) + 13: 0xE5,  # Right Shift
    (4 * 21) + 14: 0x52,  # Up Arrow
    (4 * 21) + 15: 0x4D,  # End
    # Row 5
    (5 * 21) + 0: 0xE0,   # Left Ctrl
    (5 * 21) + 1: 0xE3,   # Left Meta
    (5 * 21) + 2: 0xE2,   # Left Alt
    (5 * 21) + 6: 0x2C,   # Space
    (5 * 21) + 10: 0xE6,  # Right Alt
    (5 * 21) + 11: 0x409, # Fn
    (5 * 21) + 12: 0x65,  # Menu
    (5 * 21) + 14: 0x50,  # Left Arrow
    (5 * 21) + 15: 0x51,  # Down Arrow
    (5 * 21) + 16: 0x4F,  # Right Arrow
}

_DRUNKDEER_KEY_ID_TO_INDEX: dict[str, int] = {
    kid: idx
    for idx, sc in DRUNKDEER_MATRIX_TO_SCANCODE.items()
    if (kid := analogsense_scancode_to_key_id(sc)) is not None
}


def drunkdeer_index_to_key_id(matrix_index: int) -> str:
    """Convert a DrunkDeer 21-column matrix index to canonical HID KeyId or matrix fallback."""
    scancode = DRUNKDEER_MATRIX_TO_SCANCODE.get(matrix_index)
    if scancode is not None:
        mapped = analogsense_scancode_to_key_id(scancode)
        if mapped is not None:
            return mapped
    return f"matrix:{matrix_index}"


def build_drunkdeer_reply_chunks(
    matrix_values: dict[int, int],
    include_report_id: bool = True,
) -> list[bytes]:
    """Build 3 synthetic DrunkDeer reply chunks (n=0, 1, 2) for fixtures and tests."""
    combined = bytearray(DRUNKDEER_CHUNK_PAYLOAD_LEN * 3)
    for idx, val in matrix_values.items():
        if 0 <= idx < len(combined):
            combined[idx] = max(0, min(255, int(val)))

    chunks: list[bytes] = []
    for n in range(3):
        start = n * DRUNKDEER_CHUNK_PAYLOAD_LEN
        payload = combined[start : start + DRUNKDEER_CHUNK_PAYLOAD_LEN]
        if include_report_id:
            pkt = bytearray(64)
            pkt[0] = DRUNKDEER_REPORT_ID
            pkt[1] = 0xB6
            pkt[2] = 0x03
            pkt[3] = 0x01
            pkt[4] = n
            pkt[5:64] = payload
            chunks.append(bytes(pkt))
        else:
            pkt = bytearray(63)
            pkt[0] = 0xB6
            pkt[1] = 0x03
            pkt[2] = 0x01
            pkt[3] = n
            pkt[4:63] = payload
            chunks.append(bytes(pkt))
    return chunks


def _extract_chunk(packet: bytes | list[int]) -> tuple[int, bytes] | None:
    """Extract (chunk_index, 59-byte payload) from a 64-byte hidapi or 63-byte WebHID packet."""
    raw = bytes(packet)
    if len(raw) >= 64 and raw[0] == DRUNKDEER_REPORT_ID:
        chunk_idx = raw[4]
        if 0 <= chunk_idx <= 2:
            return chunk_idx, raw[5:64]
        return None
    if len(raw) >= 63 and raw[0] != DRUNKDEER_REPORT_ID:
        chunk_idx = raw[3]
        if 0 <= chunk_idx <= 2:
            return chunk_idx, raw[4:63]
    return None


class DrunkDeerAdapter(HidProtocolAdapter):
    """Polled Direct HID adapter for DrunkDeer HE keyboards (A75, G65, G60, G75)."""

    protocol_id = "drunkdeer"
    vendor_name = "DrunkDeer"
    transport_mode = TransportMode.POLLED
    default_poll_hz = 250
    consecutive_miss_limit = 20
    busy_message = (
        "DrunkDeer keyboard is not responding or is occupied by another app. "
        "Close DrunkDeer Antler or any WebHID configurator tab and reconnect."
    )

    def __init__(self) -> None:
        self._active_keys: set[str] = set()

    def match(self, info: HidDeviceInfo) -> InputDeviceDescriptor | None:
        if info.vendor_id != DRUNKDEER_VID or info.usage_page != DRUNKDEER_USAGE_PAGE:
            return None
        model = DRUNKDEER_MODEL_NAMES.get(info.product_id, "DrunkDeer HE Keyboard")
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
            raw_unit="u8",
            key_count_hint=82,
        )

    def create_session_adapter(self, descriptor: InputDeviceDescriptor) -> "DrunkDeerAdapter":
        return DrunkDeerAdapter()

    def initialize(self, handle: HidHandle) -> None:
        handle.set_nonblocking(True)
        self._active_keys.clear()
        for _ in range(16):
            if not handle.read(64):
                break

    def _watched_indices(self, watched_keys: set[str] | None) -> dict[int, str]:
        if not watched_keys:
            return {}
        out: dict[int, str] = {}
        for kid in watched_keys:
            if kid in _DRUNKDEER_KEY_ID_TO_INDEX:
                out[_DRUNKDEER_KEY_ID_TO_INDEX[kid]] = kid
            elif kid.startswith("matrix:"):
                try:
                    idx = int(kid.split(":", 1)[1])
                except ValueError:
                    continue
                if 0 <= idx < DRUNKDEER_CHUNK_PAYLOAD_LEN * 3:
                    out[idx] = kid
        return out

    def poll_once(
        self,
        handle: HidHandle,
        device_id: str,
        watched_keys: set[str] | None,
        timestamp: float,
    ) -> list[AnalogSample]:
        handle.write(DRUNKDEER_POLL_PACKET)

        chunks: dict[int, bytes] = {}
        for _ in range(8):
            data = handle.read(64, timeout_ms=2)
            if not data:
                break
            extracted = _extract_chunk(data)
            if extracted is None:
                continue
            chunk_idx, payload = extracted
            chunks[chunk_idx] = payload
            if len(chunks) == 3:
                break

        if len(chunks) < 3:
            self.last_poll_responded = False
            return []

        self.last_poll_responded = True
        combined = chunks[0] + chunks[1] + chunks[2]

        current_by_key: dict[str, AnalogSample] = {}
        for idx, raw_val in enumerate(combined):
            if raw_val == 0:
                continue
            key_id = drunkdeer_index_to_key_id(idx)
            current_by_key[key_id] = AnalogSample(
                device_id=device_id,
                key_id=key_id,
                normalized=min(1.0, float(raw_val) / DRUNKDEER_MAX_TRAVEL),
                raw_value=float(raw_val),
                raw_unit="u8",
                timestamp=timestamp,
            )

        samples = list(current_by_key.values())
        current_keys = set(current_by_key.keys())

        # Emit explicit 0.0 releases for previously pressed keys
        for released_key in sorted(self._active_keys - current_keys):
            samples.append(
                AnalogSample(
                    device_id=device_id,
                    key_id=released_key,
                    normalized=0.0,
                    raw_value=0.0,
                    raw_unit="u8",
                    timestamp=timestamp,
                )
            )

        # Ensure watched keys always have a fresh baseline/resting reading
        emitted_keys = current_keys | self._active_keys
        for idx, kid in self._watched_indices(watched_keys).items():
            if kid not in emitted_keys:
                raw_val = combined[idx] if idx < len(combined) else 0
                samples.append(
                    AnalogSample(
                        device_id=device_id,
                        key_id=kid,
                        normalized=min(1.0, float(raw_val) / DRUNKDEER_MAX_TRAVEL),
                        raw_value=float(raw_val),
                        raw_unit="u8",
                        timestamp=timestamp,
                    )
                )

        self._active_keys = current_keys
        return samples
