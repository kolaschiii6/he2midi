"""Synthetic vendor HID reply/report builders for unit tests and JSONL fixtures (test-only)."""

from __future__ import annotations

import struct

from he2midi.core.inputs.hid_protocols.drunkdeer import (
    DRUNKDEER_CHUNK_PAYLOAD_LEN,
    DRUNKDEER_REPORT_ID,
)
from he2midi.core.inputs.hid_protocols.keychron import (
    AMC_GET_REALTIME_TRAVEL,
    AMC_GET_REALTIME_TRAVEL_ALL,
    AMC_GET_VERSION,
    ANALOGSENSE_CUSTOM_FW_MARKER,
    KC_HE_CMD,
)
from he2midi.core.inputs.hid_protocols.madlions import MADLIONS_CHUNK_KEYS
from he2midi.core.inputs.hid_protocols.nuphy import NUPHY_REPORT_TYPE
from he2midi.core.inputs.hid_protocols.razer_hid import (
    RAZER_REPORT_ID_V2,
    RAZER_REPORT_ID_V3,
)
from he2midi.core.inputs.hid_protocols.sayo_v2 import (
    CMD_ANALOG_KEY_INFO,
    SAYO_REPORT_ID,
)

_KEYCHRON_FULL_CHUNK_SIZE = 30
_KEYCHRON_FULL_CHUNKS = 4


def build_sayo_v2_reply_packet(
    key_index: int,
    travel_um: int,
    max_travel_um: int = 3950,
    raw_adc: int = 0,
    rest_adc: int = 0,
    bottom_adc: int = 0,
    echo: int = 3,
) -> bytes:
    """Build a synthetic 64-byte SayoDevice API v2 cmd 0x1C reply."""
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


def build_wooting_v1_report(entries: list[tuple[int, int]], report_size: int = 48) -> bytes:
    """Build a synthetic Wooting Analog v1 (0xFF54) input report."""
    buf = bytearray(max(report_size, len(entries) * 3))
    offset = 0
    for scancode, value in entries:
        if offset + 3 > len(buf):
            break
        buf[offset] = (scancode >> 8) & 0xFF
        buf[offset + 1] = scancode & 0xFF
        buf[offset + 2] = max(0, min(255, int(value)))
        offset += 3
    return bytes(buf)


def build_wooting_v2_report(
    entries: list[tuple[int, int, int, bool]] | list[tuple[int, int]],
    report_size: int = 64,
) -> bytes:
    """Build a synthetic Wooting Analog v2 (0xFF53) input report."""
    buf = bytearray(max(report_size, len(entries) * 4))
    offset = 0
    for entry in entries:
        if offset + 4 > len(buf):
            break
        if len(entry) == 2:
            scancode, value = entry
            matrix_pos = 0
            actuated = value > 0
        else:
            scancode, value, matrix_pos, actuated = entry
        clamped = max(0, min(1023, int(value)))
        scancode_lo = scancode & 0xFF
        scancode_hi = (scancode >> 8) & 0x0F
        value_lo = clamped & 0x03
        value_hi = (clamped >> 2) & 0xFF
        packed = (value_lo << 6) | (scancode_hi << 2) | (1 if actuated else 0)
        buf[offset] = matrix_pos & 0xFF
        buf[offset + 1] = scancode_lo
        buf[offset + 2] = packed
        buf[offset + 3] = value_hi
        offset += 4
    return bytes(buf)


def build_drunkdeer_reply_chunks(
    matrix_values: dict[int, int],
    include_report_id: bool = True,
) -> list[bytes]:
    """Build 3 synthetic DrunkDeer reply chunks (n=0, 1, 2)."""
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


def build_nuphy_report(
    raw_scancode: int,
    value_u16: int = 0,
    travel_u16: int = 0,
    max_travel_u16: int = 0,
    report_size: int = 16,
) -> bytes:
    """Build a synthetic NuPhy 0xA0 push report."""
    buf = bytearray(max(16, report_size))
    buf[0] = NUPHY_REPORT_TYPE
    buf[1] = 0x10
    buf[2] = (raw_scancode >> 8) & 0xFF
    buf[3] = raw_scancode & 0xFF
    buf[4] = (value_u16 >> 8) & 0xFF
    buf[5] = value_u16 & 0xFF
    buf[6] = (travel_u16 >> 8) & 0xFF
    buf[7] = travel_u16 & 0xFF
    buf[14] = (max_travel_u16 >> 8) & 0xFF
    buf[15] = max_travel_u16 & 0xFF
    return bytes(buf)


def build_keychron_version_reply(am_version: int = 4, custom_firmware: bool = False) -> bytes:
    """Build a synthetic 32-byte Keychron AMC_GET_VERSION reply."""
    buf = bytearray(32)
    buf[0] = KC_HE_CMD
    buf[1] = AMC_GET_VERSION
    buf[2] = am_version & 0xFF
    if custom_firmware:
        buf[31] = ANALOGSENSE_CUSTOM_FW_MARKER
    return bytes(buf)


def build_keychron_single_reply(travel: int, am_version: int = 4) -> bytes:
    """Build a synthetic 32-byte Keychron stock single-key travel reply."""
    buf = bytearray(32)
    buf[0] = KC_HE_CMD
    buf[1] = AMC_GET_REALTIME_TRAVEL
    offset = 6 if am_version >= 4 else 3
    buf[offset] = max(0, min(255, int(travel)))
    return bytes(buf)


def build_keychron_full_replies(matrix_travels: dict[int, int]) -> list[bytes]:
    """Build 4 synthetic 32-byte AnalogSense custom-firmware full-matrix replies (4 x 30 bytes)."""
    combined = bytearray(_KEYCHRON_FULL_CHUNK_SIZE * _KEYCHRON_FULL_CHUNKS)
    for idx, val in matrix_travels.items():
        if 0 <= idx < len(combined):
            combined[idx] = max(0, min(255, int(val)))
    packets: list[bytes] = []
    for chunk in range(_KEYCHRON_FULL_CHUNKS):
        buf = bytearray(32)
        buf[0] = KC_HE_CMD
        buf[1] = AMC_GET_REALTIME_TRAVEL_ALL
        start = chunk * _KEYCHRON_FULL_CHUNK_SIZE
        buf[2:32] = combined[start : start + _KEYCHRON_FULL_CHUNK_SIZE]
        packets.append(bytes(buf))
    return packets


def build_madlions_reply_packet(travels: list[int], offset: int = 0) -> bytes:
    """Build a synthetic 32-byte Madlions chunk reply packet (up to 4 keys, big-endian u16)."""
    buf = bytearray(32)
    buf[0] = 0x02
    buf[1] = 0x96
    buf[2] = 0x1C
    buf[6] = offset & 0xFF
    for i, travel in enumerate(travels[:MADLIONS_CHUNK_KEYS]):
        clamped = max(0, min(0xFFFF, int(travel)))
        pos = 7 + (i * 5) + 3
        buf[pos] = (clamped >> 8) & 0xFF
        buf[pos + 1] = clamped & 0xFF
    return bytes(buf)


def build_razer_v2_report(entries: list[tuple[int, int]], report_size: int = 23) -> bytes:
    """Build a synthetic Razer Huntsman V2 / Mini Analog Report ID 7 packet."""
    buf = bytearray(max(report_size, 1 + len(entries) * 2))
    buf[0] = RAZER_REPORT_ID_V2
    offset = 1
    for scancode, value in entries:
        if offset + 2 > len(buf):
            break
        buf[offset] = scancode & 0xFF
        buf[offset + 1] = max(0, min(255, int(value)))
        offset += 2
    return bytes(buf)


def build_razer_v3_report(entries: list[tuple[int, int]], report_size: int = 46) -> bytes:
    """Build a synthetic Razer Huntsman V3 Pro series Report ID 11 packet."""
    buf = bytearray(max(report_size, 1 + len(entries) * 3))
    buf[0] = RAZER_REPORT_ID_V3
    offset = 1
    for idx, (scancode, value) in enumerate(entries):
        if offset + 3 > len(buf):
            break
        buf[offset] = scancode & 0xFF
        buf[offset + 1] = max(0, min(255, int(value)))
        buf[offset + 2] = idx & 0xFF
        offset += 3
    return bytes(buf)
