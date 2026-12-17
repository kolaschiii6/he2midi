"""Keychron HE & Lemokey HE Direct HID adapter (VID 0x3434 / 0x362D, QMK Raw HID 0xFF60:0x61).

Supports both:
  - Stock Keychron/Lemokey QMK firmware (single-key polled AMC_GET_REALTIME_TRAVEL 0xA9:0x30)
    with POLLING_STOCK_WARNING guidance and watched-key polling optimization.
  - AnalogSense custom QMK firmware (detected via report[31] == 0x45 on AMC_GET_VERSION 0xA9:0x01),
    using full-matrix AMC_GET_REALTIME_TRAVEL_ALL (0xA9:0x31) and upgrading status to READY.

Protocol commands and matrix layouts adapted from the MIT-licensed AnalogSense.js
and Soup projects (Copyright (c) Calamity, Inc.; see THIRD_PARTY_NOTICES.md).
"""

from __future__ import annotations

from dataclasses import dataclass

from ..base import AnalogSample, DeviceStatus, InputDeviceDescriptor, TransportMode
from ..hardware_db import KEYCHRON_CUSTOM_FW_URL
from ..hid_transport import HidDeviceInfo, HidHandle
from ..keycodes import analogsense_scancode_to_key_id
from .base import HidProtocolAdapter, build_stable_hid_device_id

KEYCHRON_VID = 0x3434
LEMOKEY_VID = 0x362D
QMK_RAW_HID_USAGE_PAGE = 0xFF60
QMK_RAW_HID_USAGE = 0x61

KC_HE_CMD = 0xA9
AMC_GET_VERSION = 0x01
AMC_GET_REALTIME_TRAVEL = 0x30
AMC_GET_REALTIME_TRAVEL_ALL = 0x31
ANALOGSENSE_CUSTOM_FW_MARKER = 0x45

KEYCHRON_NOISE_FLOOR = 5
KEYCHRON_MAX_TRAVEL = 235.0
_FULL_REPORT_CHUNK_SIZE = 30
_FULL_REPORT_CHUNKS = 4
_STOCK_SCAN_BATCH_SIZE = 8

_STOCK_WARNING_MESSAGE = (
    "Keychron/Lemokey stock firmware uses polled analog mode. "
    f"For lowest latency, consider flashing AnalogSense custom firmware ({KEYCHRON_CUSTOM_FW_URL})."
)

# Short scancode aliases for readable matrix layout definitions
_NONE = 0x00
_ESC = 0x29
_F1, _F2, _F3, _F4, _F5, _F6 = 0x3A, 0x3B, 0x3C, 0x3D, 0x3E, 0x3F
_F7, _F8, _F9, _F10, _F11, _F12 = 0x40, 0x41, 0x42, 0x43, 0x44, 0x45
_PRTSCR, _INS, _HOME, _PGUP, _DEL, _END, _PGDN = 0x46, 0x49, 0x4A, 0x4B, 0x4C, 0x4D, 0x4E
_GRV = 0x35
_1, _2, _3, _4, _5, _6, _7, _8, _9, _0 = 0x1E, 0x1F, 0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27
_MINS, _EQL, _BSPC, _TAB = 0x2D, 0x2E, 0x2A, 0x2B
_Q, _W, _E, _R, _T, _Y, _U, _I, _O, _P = 0x14, 0x1A, 0x08, 0x15, 0x17, 0x1C, 0x18, 0x0C, 0x12, 0x13
_LBRC, _RBRC, _BSLS, _NUHS = 0x2F, 0x30, 0x31, 0x32
_CAPS = 0x39
_A, _S, _D, _F, _G, _H, _J, _K, _L = 0x04, 0x16, 0x07, 0x09, 0x0A, 0x0B, 0x0D, 0x0E, 0x0F
_SCLN, _QUOT, _ENT = 0x33, 0x34, 0x28
_LSFT, _NUBS = 0xE1, 0x64
_Z, _X, _C, _V, _B, _N, _M = 0x1D, 0x1B, 0x06, 0x19, 0x05, 0x11, 0x10
_COMM, _DOT, _SLSH, _RSFT = 0x36, 0x37, 0x38, 0xE5
_LCTL, _LGUI, _LALT, _SPC, _RALT, _RGUI, _RCTL = 0xE0, 0xE3, 0xE2, 0x2C, 0xE6, 0xE7, 0xE4
_UP, _DOWN, _LEFT, _RIGHT = 0x52, 0x51, 0x50, 0x4F
_NLCK, _PSLS, _PAST, _PMNS, _PPLS, _PENT = 0x53, 0x54, 0x55, 0x56, 0x57, 0x58
_P1, _P2, _P3, _P4, _P5, _P6, _P7, _P8, _P9, _P0, _PDOT = (
    0x59, 0x5A, 0x5B, 0x5C, 0x5D, 0x5E, 0x5F, 0x60, 0x61, 0x62, 0x63
)
_OEM1, _OEM2, _OEM3, _FN = 0x403, 0x404, 0x405, 0x409


@dataclass(frozen=True)
class KeychronLayout:
    rows: int
    cols: int
    cells: tuple[int, ...]

    @property
    def size(self) -> int:
        return self.rows * self.cols


LAYOUT_KEYCHRON_Q1_HE_ANSI = KeychronLayout(
    rows=6,
    cols=15,
    cells=(
        _ESC,  _F1,   _F2,   _F3,   _F4,   _F5,   _F6,   _F7,   _F8,   _F9,   _F10,  _F11,  _F12,  _DEL,  _NONE,
        _GRV,  _1,    _2,    _3,    _4,    _5,    _6,    _7,    _8,    _9,    _0,    _MINS, _EQL,  _BSPC, _PGUP,
        _TAB,  _Q,    _W,    _E,    _R,    _T,    _Y,    _U,    _I,    _O,    _P,    _LBRC, _RBRC, _BSLS, _PGDN,
        _CAPS, _A,    _S,    _D,    _F,    _G,    _H,    _J,    _K,    _L,    _SCLN, _QUOT, _ENT,  _HOME, _NONE,
        _LSFT, _NONE, _Z,    _X,    _C,    _V,    _B,    _N,    _M,    _COMM, _DOT,  _NONE, _SLSH, _RSFT, _UP,
        _LCTL, _LGUI, _LALT, _NONE, _NONE, _NONE, _SPC,  _NONE, _NONE, _RGUI, _FN,   _RCTL, _LEFT, _DOWN, _RIGHT,
    ),
)

LAYOUT_KEYCHRON_Q1_HE_ISO = KeychronLayout(
    rows=6,
    cols=15,
    cells=(
        _ESC,  _F1,   _F2,   _F3,   _F4,   _F5,   _F6,   _F7,   _F8,   _F9,   _F10,  _F11,  _F12,  _DEL,  _NONE,
        _GRV,  _1,    _2,    _3,    _4,    _5,    _6,    _7,    _8,    _9,    _0,    _MINS, _EQL,  _BSPC, _PGUP,
        _TAB,  _Q,    _W,    _E,    _R,    _T,    _Y,    _U,    _I,    _O,    _P,    _LBRC, _RBRC, _ENT,  _PGDN,
        _CAPS, _A,    _S,    _D,    _F,    _G,    _H,    _J,    _K,    _L,    _SCLN, _QUOT, _NUHS, _HOME, _NONE,
        _LSFT, _NUBS, _Z,    _X,    _C,    _V,    _B,    _N,    _M,    _COMM, _DOT,  _NONE, _SLSH, _RSFT, _UP,
        _LCTL, _LGUI, _LALT, _NONE, _NONE, _NONE, _SPC,  _NONE, _NONE, _RGUI, _FN,   _RCTL, _LEFT, _DOWN, _RIGHT,
    ),
)

LAYOUT_KEYCHRON_Q3_HE = KeychronLayout(
    rows=6,
    cols=16,
    cells=(
        _ESC,  _F1,   _F2,   _F3,   _F4,   _F5,   _F6,   _F7,   _F8,   _F9,   _F10,  _F11,  _F12,  _PRTSCR, _OEM1, _OEM2,
        _GRV,  _1,    _2,    _3,    _4,    _5,    _6,    _7,    _8,    _9,    _0,    _MINS, _EQL,  _BSPC,   _INS,  _HOME,
        _TAB,  _Q,    _W,    _E,    _R,    _T,    _Y,    _U,    _I,    _O,    _P,    _LBRC, _RBRC, _BSLS,   _DEL,  _END,
        _CAPS, _A,    _S,    _D,    _F,    _G,    _H,    _J,    _K,    _L,    _SCLN, _QUOT, _NONE, _ENT,    _PGUP, _PGDN,
        _LSFT, _NONE, _Z,    _X,    _C,    _V,    _B,    _N,    _M,    _COMM, _DOT,  _NONE, _SLSH, _RSFT,   _NONE, _UP,
        _LCTL, _LGUI, _LALT, _NONE, _NONE, _NONE, _SPC,  _NONE, _NONE, _RALT, _RGUI, _FN,   _RCTL, _LEFT,   _DOWN, _RIGHT,
    ),
)

LAYOUT_KEYCHRON_Q5_HE = KeychronLayout(
    rows=6,
    cols=19,
    cells=(
        _ESC,  _NONE, _F1,   _F2,   _F3,   _F4,   _F5,   _F6,   _F7,   _F8,   _F9,   _F10,  _F11,  _F12,  _DEL,   _OEM1, _OEM2, _OEM3, _NONE,
        _GRV,  _1,    _2,    _3,    _4,    _5,    _6,    _7,    _8,    _9,    _0,    _MINS, _EQL,  _BSPC, _PGUP,  _NLCK, _PSLS, _PAST, _PMNS,
        _TAB,  _Q,    _W,    _E,    _R,    _T,    _Y,    _U,    _I,    _O,    _P,    _LBRC, _RBRC, _BSLS, _PGDN,  _P7,   _P8,   _P9,   _PPLS,
        _CAPS, _A,    _S,    _D,    _F,    _G,    _H,    _J,    _K,    _L,    _SCLN, _QUOT, _ENT,  _HOME, _NONE,  _P4,   _P5,   _P6,   _NONE,
        _LSFT, _NONE, _Z,    _X,    _C,    _V,    _B,    _N,    _M,    _COMM, _DOT,  _NONE, _SLSH, _RSFT, _UP,    _P1,   _P2,   _P3,   _PENT,
        _LCTL, _LGUI, _LALT, _NONE, _NONE, _NONE, _SPC,  _NONE, _NONE, _RGUI, _FN,   _RCTL, _LEFT, _DOWN, _RIGHT, _NONE, _P0,   _PDOT, _NONE,
    ),
)

LAYOUT_KEYCHRON_K2_HE_ANSI = KeychronLayout(
    rows=6,
    cols=16,
    cells=(
        _ESC,  _F1,   _F2,   _F3,   _F4,   _F5,   _F6,   _F7,   _F8,   _F9,   _F10,  _F11,  _F12,  _PRTSCR, _DEL,  _OEM2,
        _GRV,  _1,    _2,    _3,    _4,    _5,    _6,    _7,    _8,    _9,    _0,    _MINS, _EQL,  _BSPC,   _PGUP, _NONE,
        _TAB,  _Q,    _W,    _E,    _R,    _T,    _Y,    _U,    _I,    _O,    _P,    _LBRC, _RBRC, _BSLS,   _PGDN, _NONE,
        _CAPS, _A,    _S,    _D,    _F,    _G,    _H,    _J,    _K,    _L,    _SCLN, _QUOT, _ENT,  _HOME,   _NONE, _NONE,
        _LSFT, _NONE, _Z,    _X,    _C,    _V,    _B,    _N,    _M,    _COMM, _DOT,  _SLSH, _RSFT, _UP,     _END,  _NONE,
        _LCTL, _LGUI, _LALT, _NONE, _NONE, _NONE, _SPC,  _NONE, _NONE, _RALT, _FN,   _RCTL, _LEFT, _DOWN,   _RIGHT, _NONE,
    ),
)

LAYOUT_KEYCHRON_K2_HE_ISO = KeychronLayout(
    rows=6,
    cols=16,
    cells=(
        _ESC,  _F1,   _F2,   _F3,   _F4,   _F5,   _F6,   _F7,   _F8,   _F9,   _F10,  _F11,  _F12,  _PRTSCR, _DEL,  _OEM2,
        _GRV,  _1,    _2,    _3,    _4,    _5,    _6,    _7,    _8,    _9,    _0,    _MINS, _EQL,  _BSPC,   _PGUP, _NONE,
        _TAB,  _Q,    _W,    _E,    _R,    _T,    _Y,    _U,    _I,    _O,    _P,    _LBRC, _RBRC, _ENT,    _PGDN, _NONE,
        _CAPS, _A,    _S,    _D,    _F,    _G,    _H,    _J,    _K,    _L,    _SCLN, _QUOT, _NUHS, _HOME,   _NONE, _NONE,
        _LSFT, _NUBS, _Z,    _X,    _C,    _V,    _B,    _N,    _M,    _COMM, _DOT,  _SLSH, _RSFT, _UP,     _END,  _NONE,
        _LCTL, _LGUI, _LALT, _NONE, _NONE, _NONE, _SPC,  _NONE, _NONE, _RALT, _FN,   _RCTL, _LEFT, _DOWN,   _RIGHT, _NONE,
    ),
)

LAYOUT_LEMOKEY_P1_HE_ANSI = KeychronLayout(
    rows=6,
    cols=15,
    cells=(
        _ESC,  _F1,   _F2,   _F3,   _F4,   _F5,   _F6,   _F7,   _F8,   _F9,   _F10,  _F11,  _F12,  _DEL,  _NONE,
        _GRV,  _1,    _2,    _3,    _4,    _5,    _6,    _7,    _8,    _9,    _0,    _MINS, _EQL,  _BSPC, _HOME,
        _TAB,  _Q,    _W,    _E,    _R,    _T,    _Y,    _U,    _I,    _O,    _P,    _LBRC, _RBRC, _BSLS, _PGUP,
        _CAPS, _A,    _S,    _D,    _F,    _G,    _H,    _J,    _K,    _L,    _SCLN, _QUOT, _ENT,  _PGDN, _NONE,
        _LSFT, _NONE, _Z,    _X,    _C,    _V,    _B,    _N,    _M,    _COMM, _DOT,  _NONE, _SLSH, _RSFT, _UP,
        _LCTL, _LGUI, _LALT, _NONE, _NONE, _NONE, _SPC,  _NONE, _NONE, _RGUI, _FN,   _RCTL, _LEFT, _DOWN, _RIGHT,
    ),
)

LAYOUT_LEMOKEY_P1_HE_ISO = KeychronLayout(
    rows=6,
    cols=15,
    cells=(
        _ESC,  _F1,   _F2,   _F3,   _F4,   _F5,   _F6,   _F7,   _F8,   _F9,   _F10,  _F11,  _F12,  _DEL,  _NONE,
        _GRV,  _1,    _2,    _3,    _4,    _5,    _6,    _7,    _8,    _9,    _0,    _MINS, _EQL,  _BSPC, _HOME,
        _TAB,  _Q,    _W,    _E,    _R,    _T,    _Y,    _U,    _I,    _O,    _P,    _LBRC, _RBRC, _ENT,  _PGUP,
        _CAPS, _A,    _S,    _D,    _F,    _G,    _H,    _J,    _K,    _L,    _SCLN, _QUOT, _NUHS, _PGDN, _NONE,
        _LSFT, _NUBS, _Z,    _X,    _C,    _V,    _B,    _N,    _M,    _COMM, _DOT,  _NONE, _SLSH, _RSFT, _UP,
        _LCTL, _LGUI, _LALT, _NONE, _NONE, _NONE, _SPC,  _NONE, _NONE, _RGUI, _FN,   _RCTL, _LEFT, _DOWN, _RIGHT,
    ),
)

KEYCHRON_MODELS: dict[tuple[int, int], tuple[str, str, KeychronLayout]] = {
    (KEYCHRON_VID, 0x0B10): ("Keychron", "Keychron Q1 HE", LAYOUT_KEYCHRON_Q1_HE_ANSI),
    (KEYCHRON_VID, 0x0B11): ("Keychron", "Keychron Q1 HE ISO", LAYOUT_KEYCHRON_Q1_HE_ISO),
    (KEYCHRON_VID, 0x0B12): ("Keychron", "Keychron Q1 HE JIS", LAYOUT_KEYCHRON_Q1_HE_ANSI),
    (KEYCHRON_VID, 0x0B30): ("Keychron", "Keychron Q3 HE", LAYOUT_KEYCHRON_Q3_HE),
    (KEYCHRON_VID, 0x0B50): ("Keychron", "Keychron Q5 HE", LAYOUT_KEYCHRON_Q5_HE),
    (KEYCHRON_VID, 0x0E20): ("Keychron", "Keychron K2 HE", LAYOUT_KEYCHRON_K2_HE_ANSI),
    (KEYCHRON_VID, 0x0E21): ("Keychron", "Keychron K2 HE ISO", LAYOUT_KEYCHRON_K2_HE_ISO),
    (KEYCHRON_VID, 0x0E22): ("Keychron", "Keychron K2 HE JIS", LAYOUT_KEYCHRON_K2_HE_ANSI),
    (LEMOKEY_VID, 0x0610): ("Lemokey", "Lemokey P1 HE ANSI", LAYOUT_LEMOKEY_P1_HE_ANSI),
    (LEMOKEY_VID, 0x0611): ("Lemokey", "Lemokey P1 HE ISO", LAYOUT_LEMOKEY_P1_HE_ISO),
}


def build_keychron_version_request() -> bytes:
    buf = bytearray(33)
    buf[1] = KC_HE_CMD
    buf[2] = AMC_GET_VERSION
    return bytes(buf)


def build_keychron_single_request(row: int, col: int) -> bytes:
    buf = bytearray(33)
    buf[1] = KC_HE_CMD
    buf[2] = AMC_GET_REALTIME_TRAVEL
    buf[3] = row & 0xFF
    buf[4] = col & 0xFF
    return bytes(buf)


def build_keychron_all_request() -> bytes:
    buf = bytearray(33)
    buf[1] = KC_HE_CMD
    buf[2] = AMC_GET_REALTIME_TRAVEL_ALL
    return bytes(buf)


def build_keychron_version_reply(am_version: int = 4, custom_firmware: bool = False) -> bytes:
    """Build a synthetic 32-byte Keychron AMC_GET_VERSION reply for fixtures/tests."""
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
    combined = bytearray(_FULL_REPORT_CHUNK_SIZE * _FULL_REPORT_CHUNKS)
    for idx, val in matrix_travels.items():
        if 0 <= idx < len(combined):
            combined[idx] = max(0, min(255, int(val)))
    packets: list[bytes] = []
    for chunk in range(_FULL_REPORT_CHUNKS):
        buf = bytearray(32)
        buf[0] = KC_HE_CMD
        buf[1] = AMC_GET_REALTIME_TRAVEL_ALL
        start = chunk * _FULL_REPORT_CHUNK_SIZE
        buf[2:32] = combined[start : start + _FULL_REPORT_CHUNK_SIZE]
        packets.append(bytes(buf))
    return packets


def _normalize_travel(travel: int) -> float:
    if travel < KEYCHRON_NOISE_FLOOR:
        return 0.0
    return min(1.0, float(travel) / KEYCHRON_MAX_TRAVEL)


def _read_matching_packet(
    handle: HidHandle,
    cmd: int,
    subcmd: int,
    max_reads: int = 6,
    timeout_ms: int = 2,
) -> bytes | None:
    for _ in range(max_reads):
        data = handle.read(64, timeout_ms=timeout_ms)
        if not data:
            return None
        if len(data) >= 3 and data[0] == cmd and data[1] == subcmd:
            return bytes(data)
    return None


class KeychronAdapter(HidProtocolAdapter):
    """Direct HID adapter for Keychron HE and Lemokey HE keyboards (stock + custom QMK)."""

    protocol_id = "keychron"
    vendor_name = "Keychron"
    transport_mode = TransportMode.POLLED
    default_poll_hz = 250
    consecutive_miss_limit = 20
    busy_message = (
        "Keychron / Lemokey keyboard is not responding or is occupied by another app. "
        "Close Keychron Launcher or any WebHID configurator tab and reconnect."
    )

    def __init__(
        self,
        vendor_id: int = KEYCHRON_VID,
        product_id: int = 0x0B10,
    ) -> None:
        self._vendor_id = int(vendor_id)
        self._product_id = int(product_id)
        _, _, layout = KEYCHRON_MODELS.get(
            (self._vendor_id, self._product_id),
            ("Keychron", "Keychron Q1 HE", LAYOUT_KEYCHRON_Q1_HE_ANSI),
        )
        self._layout: KeychronLayout = layout
        self._key_id_to_index: dict[str, int] = {}
        self._valid_indices: list[int] = []
        for idx, sc in enumerate(layout.cells):
            if sc != _NONE:
                self._valid_indices.append(idx)
                kid = analogsense_scancode_to_key_id(sc)
                if kid is not None and kid not in self._key_id_to_index:
                    self._key_id_to_index[kid] = idx

        self._handshake_done: bool = False
        self._am_version: int = 4
        self._has_full_report: bool = False
        self._scan_cursor: int = 0
        self._active_keys: set[str] = set()
        self._active_indices: set[int] = set()
        self._push_chunks: list[bytes] = []

    @property
    def has_custom_firmware(self) -> bool:
        return self._has_full_report

    @property
    def am_version(self) -> int:
        return self._am_version

    def _index_to_key_id(self, idx: int) -> str:
        if 0 <= idx < len(self._layout.cells):
            sc = self._layout.cells[idx]
            if sc != _NONE:
                mapped = analogsense_scancode_to_key_id(sc)
                if mapped is not None:
                    return mapped
        return f"matrix:{idx}"

    def _resolve_watched_indices(self, watched_keys: set[str] | None) -> list[int]:
        if not watched_keys:
            return []
        indices: list[int] = []
        for kid in watched_keys:
            if kid in self._key_id_to_index:
                indices.append(self._key_id_to_index[kid])
            elif kid.startswith("matrix:"):
                try:
                    idx = int(kid.split(":", 1)[1])
                except ValueError:
                    continue
                if 0 <= idx < self._layout.size:
                    indices.append(idx)
        return sorted(set(indices))

    def match(self, info: HidDeviceInfo) -> InputDeviceDescriptor | None:
        if info.usage_page != QMK_RAW_HID_USAGE_PAGE or info.usage != QMK_RAW_HID_USAGE:
            return None
        model_entry = KEYCHRON_MODELS.get((info.vendor_id, info.product_id))
        if model_entry is None:
            return None
        vendor_name, model_name, layout = model_entry
        key_count = sum(1 for sc in layout.cells if sc != _NONE)
        return InputDeviceDescriptor(
            backend="hid",
            protocol_id=self.protocol_id,
            device_id=build_stable_hid_device_id(info),
            os_path=info.path,
            vendor_id=info.vendor_id,
            product_id=info.product_id,
            vendor_name=vendor_name,
            product_name=info.product_string or model_name,
            transport_mode=self.transport_mode,
            status=DeviceStatus.POLLING_STOCK_WARNING,
            status_message=_STOCK_WARNING_MESSAGE,
            is_precalibrated=True,
            raw_unit="u8",
            key_count_hint=key_count,
        )

    def create_session_adapter(self, descriptor: InputDeviceDescriptor) -> "KeychronAdapter":
        return KeychronAdapter(vendor_id=descriptor.vendor_id, product_id=descriptor.product_id)

    def _run_handshake(self, handle: HidHandle) -> bool:
        handle.write(build_keychron_version_request())
        reply = _read_matching_packet(handle, KC_HE_CMD, AMC_GET_VERSION, max_reads=8, timeout_ms=5)
        if reply is None:
            return False
        self._am_version = reply[2]
        self._has_full_report = len(reply) >= 32 and reply[31] == ANALOGSENSE_CUSTOM_FW_MARKER
        self._handshake_done = True
        return True

    def initialize(self, handle: HidHandle) -> None:
        handle.set_nonblocking(True)
        self._handshake_done = False
        self._has_full_report = False
        self._scan_cursor = 0
        self._active_keys.clear()
        self._active_indices.clear()
        self._push_chunks.clear()

        for _ in range(16):
            if not handle.read(64):
                break
        self._run_handshake(handle)

    def initial_status_override(self) -> tuple[DeviceStatus, str] | None:
        if self._has_full_report:
            return (DeviceStatus.READY, "")
        return None

    def _decode_full_matrix(
        self,
        combined: bytes,
        device_id: str,
        watched_keys: set[str] | None,
        timestamp: float,
    ) -> list[AnalogSample]:
        current_by_key: dict[str, AnalogSample] = {}
        limit = min(self._layout.size, len(combined))
        for idx in range(limit):
            travel = combined[idx]
            norm = _normalize_travel(travel)
            if norm <= 0.0:
                continue
            key_id = self._index_to_key_id(idx)
            current_by_key[key_id] = AnalogSample(
                device_id=device_id,
                key_id=key_id,
                normalized=norm,
                raw_value=float(travel),
                raw_unit="u8",
                timestamp=timestamp,
            )

        samples = list(current_by_key.values())
        current_keys = set(current_by_key.keys())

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

        emitted = current_keys | self._active_keys
        for idx in self._resolve_watched_indices(watched_keys):
            kid = self._index_to_key_id(idx)
            if kid not in emitted:
                travel = combined[idx] if idx < len(combined) else 0
                samples.append(
                    AnalogSample(
                        device_id=device_id,
                        key_id=kid,
                        normalized=_normalize_travel(travel),
                        raw_value=float(travel),
                        raw_unit="u8",
                        timestamp=timestamp,
                    )
                )

        self._active_keys = current_keys
        return samples

    def parse_input_report(
        self,
        report: bytes,
        device_id: str,
        timestamp: float,
    ) -> list[AnalogSample]:
        """Parse unsolicited 4-chunk AnalogSense QMK full-matrix push reports (0xA9:0x31)."""
        if len(report) < 32 or report[0] != KC_HE_CMD or report[1] != AMC_GET_REALTIME_TRAVEL_ALL:
            return []
        self._push_chunks.append(report[2:32])
        if len(self._push_chunks) < _FULL_REPORT_CHUNKS:
            return []
        combined = b"".join(self._push_chunks[:_FULL_REPORT_CHUNKS])
        self._push_chunks.clear()
        return self._decode_full_matrix(combined, device_id=device_id, watched_keys=None, timestamp=timestamp)

    def _poll_full_matrix(
        self,
        handle: HidHandle,
        device_id: str,
        watched_keys: set[str] | None,
        timestamp: float,
    ) -> list[AnalogSample]:
        handle.write(build_keychron_all_request())
        chunks: list[bytes] = []
        for _ in range(_FULL_REPORT_CHUNKS):
            pkt = _read_matching_packet(
                handle,
                KC_HE_CMD,
                AMC_GET_REALTIME_TRAVEL_ALL,
                max_reads=6,
                timeout_ms=2,
            )
            if pkt is None or len(pkt) < 32:
                self.last_poll_responded = False
                return []
            chunks.append(pkt[2:32])

        self.last_poll_responded = True
        combined = b"".join(chunks)
        return self._decode_full_matrix(combined, device_id=device_id, watched_keys=watched_keys, timestamp=timestamp)

    def _poll_stock_single(
        self,
        handle: HidHandle,
        device_id: str,
        watched_keys: set[str] | None,
        timestamp: float,
    ) -> list[AnalogSample]:
        if watched_keys is not None:
            indices_to_poll = self._resolve_watched_indices(watched_keys)
        else:
            # Bind/Learn scan: poll a bounded slice per tick plus any currently pressed keys
            total = len(self._valid_indices)
            if total == 0:
                return []
            batch: list[int] = []
            for _ in range(min(_STOCK_SCAN_BATCH_SIZE, total)):
                batch.append(self._valid_indices[self._scan_cursor])
                self._scan_cursor = (self._scan_cursor + 1) % total
            for active_idx in sorted(self._active_indices):
                if active_idx not in batch:
                    batch.append(active_idx)
            indices_to_poll = batch

        if not indices_to_poll:
            return []

        value_offset = 6 if self._am_version >= 4 else 3
        samples: list[AnalogSample] = []
        any_replied = False

        for idx in indices_to_poll:
            row = idx // self._layout.cols
            col = idx % self._layout.cols
            handle.write(build_keychron_single_request(row, col))
            pkt = _read_matching_packet(
                handle,
                KC_HE_CMD,
                AMC_GET_REALTIME_TRAVEL,
                max_reads=4,
                timeout_ms=2,
            )
            if pkt is None or len(pkt) <= value_offset:
                continue
            any_replied = True
            travel = pkt[value_offset]
            norm = _normalize_travel(travel)
            key_id = self._index_to_key_id(idx)
            if norm > 0.0:
                self._active_keys.add(key_id)
                self._active_indices.add(idx)
            else:
                self._active_keys.discard(key_id)
                self._active_indices.discard(idx)

            samples.append(
                AnalogSample(
                    device_id=device_id,
                    key_id=key_id,
                    normalized=norm,
                    raw_value=float(travel),
                    raw_unit="u8",
                    timestamp=timestamp,
                )
            )

        self.last_poll_responded = any_replied
        return samples

    def poll_once(
        self,
        handle: HidHandle,
        device_id: str,
        watched_keys: set[str] | None,
        timestamp: float,
    ) -> list[AnalogSample]:
        if not self._handshake_done and not self._run_handshake(handle):
            self.last_poll_responded = False
            return []

        if self._has_full_report:
            return self._poll_full_matrix(handle, device_id, watched_keys, timestamp)
        return self._poll_stock_single(handle, device_id, watched_keys, timestamp)
