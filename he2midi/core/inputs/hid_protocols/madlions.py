"""Madlions MAD60HE / MAD68HE / MAD68R Direct HID adapter (VID 0x373B, 0xFF60:0x61).

Protocol commands and layouts adapted from the MIT-licensed AnalogSense.js and Soup
projects (Copyright (c) Calamity, Inc.; see THIRD_PARTY_NOTICES.md).

Unrecognized Madlions PIDs exposing 0xFF60:0x61 fall back gracefully to canonical
``matrix:<idx>`` identifiers so newer variants remain bindable out of the box.
"""

from __future__ import annotations

from ..base import AnalogSample, DeviceStatus, InputDeviceDescriptor, TransportMode
from ..hid_transport import HidDeviceInfo, HidHandle
from ..keycodes import analogsense_scancode_to_key_id
from .base import HidProtocolAdapter, build_stable_hid_device_id

MADLIONS_VID = 0x373B
MADLIONS_USAGE_PAGE = 0xFF60
MADLIONS_USAGE = 0x61
MADLIONS_MAX_TRAVEL = 350.0  # 0.01 mm units (3.50 mm full travel)
MADLIONS_CHUNK_KEYS = 4
MADLIONS_FALLBACK_SLOTS = 80

MAD60HE_PIDS = frozenset({0x1053, 0x1054, 0x1055, 0x1056, 0x105D})
MAD68HE_PIDS = frozenset({0x1058, 0x1059, 0x105A, 0x105C, 0x1125})
MAD68R_PIDS = frozenset({0x10A7})

_NONE = 0x00
_ESC = 0x29
_1, _2, _3, _4, _5, _6, _7, _8, _9, _0 = 0x1E, 0x1F, 0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27
_MINS, _EQL, _BSPC, _TAB = 0x2D, 0x2E, 0x2A, 0x2B
_Q, _W, _E, _R, _T, _Y, _U, _I, _O, _P = 0x14, 0x1A, 0x08, 0x15, 0x17, 0x1C, 0x18, 0x0C, 0x12, 0x13
_LBRC, _RBRC, _BSLS = 0x2F, 0x30, 0x31
_CAPS = 0x39
_A, _S, _D, _F, _G, _H, _J, _K, _L = 0x04, 0x16, 0x07, 0x09, 0x0A, 0x0B, 0x0D, 0x0E, 0x0F
_SCLN, _QUOT, _ENT = 0x33, 0x34, 0x28
_LSFT, _RSFT = 0xE1, 0xE5
_Z, _X, _C, _V, _B, _N, _M = 0x1D, 0x1B, 0x06, 0x19, 0x05, 0x11, 0x10
_COMM, _DOT, _SLSH = 0x36, 0x37, 0x38
_LCTL, _LGUI, _LALT, _SPC, _RALT, _RGUI, _CTX, _RCTL = 0xE0, 0xE3, 0xE2, 0x2C, 0xE6, 0xE7, 0x65, 0xE4
_INS, _DEL, _PGUP, _PGDN = 0x49, 0x4C, 0x4B, 0x4E
_UP, _DOWN, _LEFT, _RIGHT = 0x52, 0x51, 0x50, 0x4F
_FN = 0x409

# 5 x 14 = 70 matrix positions
LAYOUT_MADLIONS_MAD60HE: tuple[int, ...] = (
    _ESC,  _1,    _2,    _3,    _4,    _5,    _6,    _7,    _8,    _9,    _0,    _MINS, _EQL,  _BSPC,
    _TAB,  _Q,    _W,    _E,    _R,    _T,    _Y,    _U,    _I,    _O,    _P,    _LBRC, _RBRC, _BSLS,
    _CAPS, _A,    _S,    _D,    _F,    _G,    _H,    _J,    _K,    _L,    _SCLN, _QUOT, _NONE, _ENT,
    _LSFT, _NONE, _Z,    _X,    _C,    _V,    _B,    _N,    _M,    _COMM, _DOT,  _SLSH, _NONE, _RSFT,
    _LCTL, _LGUI, _LALT, _NONE, _NONE, _NONE, _SPC,  _NONE, _NONE, _RGUI, _RALT, _CTX,  _RCTL, _FN,
)

# 5 x 15 = 75 matrix positions
LAYOUT_MADLIONS_MAD68HE: tuple[int, ...] = (
    _ESC,  _1,    _2,    _3,    _4,    _5,    _6,    _7,    _8,    _9,    _0,    _MINS, _EQL,  _BSPC, _INS,
    _TAB,  _Q,    _W,    _E,    _R,    _T,    _Y,    _U,    _I,    _O,    _P,    _LBRC, _RBRC, _BSLS, _DEL,
    _CAPS, _A,    _S,    _D,    _F,    _G,    _H,    _J,    _K,    _L,    _SCLN, _QUOT, _NONE, _ENT,  _PGUP,
    _LSFT, _NONE, _Z,    _X,    _C,    _V,    _B,    _N,    _M,    _COMM, _DOT,  _SLSH, _RSFT, _UP,   _PGDN,
    _LCTL, _LGUI, _LALT, _NONE, _NONE, _NONE, _SPC,  _NONE, _NONE, _RALT, _FN,   _RCTL, _LEFT, _DOWN, _RIGHT,
)


def build_madlions_poll_request(offset: int, count: int = MADLIONS_CHUNK_KEYS) -> bytes:
    """Build a 33-byte Madlions chunk poll packet (Report ID 0x00 + 32-byte payload)."""
    buf = bytearray(33)
    buf[1] = 0x02
    buf[2] = 0x96
    buf[3] = 0x1C
    buf[7] = offset & 0xFF
    buf[8] = max(1, min(MADLIONS_CHUNK_KEYS, int(count))) & 0xFF
    return bytes(buf)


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


def _model_and_layout_for_pid(product_id: int) -> tuple[str, tuple[int, ...] | None]:
    if product_id in MAD60HE_PIDS:
        return "Madlions MAD60HE", LAYOUT_MADLIONS_MAD60HE
    if product_id in MAD68HE_PIDS:
        return "Madlions MAD68HE", LAYOUT_MADLIONS_MAD68HE
    if product_id in MAD68R_PIDS:
        return "Madlions MAD68R", LAYOUT_MADLIONS_MAD68HE
    # Graceful fallback for newer/unmapped Madlions variants -> matrix:<idx>
    return "Madlions HE Keyboard", None


class MadlionsAdapter(HidProtocolAdapter):
    """Polled Direct HID adapter for Madlions MAD60HE / MAD68HE / MAD68R and newer variants."""

    protocol_id = "madlions"
    vendor_name = "Madlions"
    transport_mode = TransportMode.POLLED
    default_poll_hz = 250
    consecutive_miss_limit = 20
    busy_message = (
        "Madlions keyboard is not responding or is occupied by another app. "
        "Close the Madlions web driver tab and reconnect."
    )

    def __init__(self, product_id: int = 0x105D) -> None:
        self._product_id = int(product_id)
        _, layout = _model_and_layout_for_pid(self._product_id)
        self._layout: tuple[int, ...] | None = layout
        self._layout_size: int = len(layout) if layout is not None else MADLIONS_FALLBACK_SLOTS

        self._key_id_to_index: dict[str, int] = {}
        if layout is not None:
            for idx, sc in enumerate(layout):
                if sc != _NONE:
                    kid = analogsense_scancode_to_key_id(sc)
                    if kid is not None and kid not in self._key_id_to_index:
                        self._key_id_to_index[kid] = idx

        self._scan_offset: int = 0
        self._active_keys: set[str] = set()

    def _index_to_key_id(self, idx: int) -> str:
        if self._layout is not None and 0 <= idx < len(self._layout):
            sc = self._layout[idx]
            if sc != _NONE:
                mapped = analogsense_scancode_to_key_id(sc)
                if mapped is not None:
                    return mapped
        return f"matrix:{idx}"

    def _chunk_offsets_for_watched(self, watched_keys: set[str]) -> list[int]:
        offsets: set[int] = set()
        for kid in watched_keys:
            idx: int | None = self._key_id_to_index.get(kid)
            if idx is None and kid.startswith("matrix:"):
                try:
                    parsed = int(kid.split(":", 1)[1])
                except ValueError:
                    parsed = -1
                if 0 <= parsed < self._layout_size:
                    idx = parsed
            if idx is not None:
                offsets.add((idx // MADLIONS_CHUNK_KEYS) * MADLIONS_CHUNK_KEYS)
        return sorted(offsets)

    def match(self, info: HidDeviceInfo) -> InputDeviceDescriptor | None:
        if (
            info.vendor_id != MADLIONS_VID
            or info.usage_page != MADLIONS_USAGE_PAGE
            or info.usage != MADLIONS_USAGE
        ):
            return None
        model_name, layout = _model_and_layout_for_pid(info.product_id)
        key_count = (
            sum(1 for sc in layout if sc != _NONE)
            if layout is not None
            else MADLIONS_FALLBACK_SLOTS
        )
        return InputDeviceDescriptor(
            backend="hid",
            protocol_id=self.protocol_id,
            device_id=build_stable_hid_device_id(info),
            os_path=info.path,
            vendor_id=info.vendor_id,
            product_id=info.product_id,
            vendor_name=self.vendor_name,
            product_name=info.product_string or model_name,
            transport_mode=self.transport_mode,
            status=DeviceStatus.READY,
            is_precalibrated=True,
            raw_unit="mm",
            key_count_hint=key_count,
        )

    def create_session_adapter(self, descriptor: InputDeviceDescriptor) -> "MadlionsAdapter":
        return MadlionsAdapter(product_id=descriptor.product_id)

    def initialize(self, handle: HidHandle) -> None:
        handle.set_nonblocking(True)
        self._scan_offset = 0
        self._active_keys.clear()
        for _ in range(16):
            if not handle.read(64):
                break

    def poll_once(
        self,
        handle: HidHandle,
        device_id: str,
        watched_keys: set[str] | None,
        timestamp: float,
    ) -> list[AnalogSample]:
        if watched_keys is not None:
            chunk_offsets = self._chunk_offsets_for_watched(watched_keys)
            if not chunk_offsets:
                return []
        else:
            chunk_offsets = [self._scan_offset]
            self._scan_offset += MADLIONS_CHUNK_KEYS
            if self._scan_offset >= self._layout_size:
                self._scan_offset = 0

        samples: list[AnalogSample] = []
        any_replied = False

        for offset in chunk_offsets:
            handle.write(build_madlions_poll_request(offset, MADLIONS_CHUNK_KEYS))
            data = handle.read(64, timeout_ms=2)
            if not data or len(data) < 27:
                continue
            any_replied = True

            for i in range(MADLIONS_CHUNK_KEYS):
                idx = offset + i
                if idx >= self._layout_size:
                    break
                pos = 7 + (i * 5) + 3
                travel = (data[pos] << 8) | data[pos + 1]
                key_id = self._index_to_key_id(idx)

                is_known_empty = (
                    self._layout is not None
                    and idx < len(self._layout)
                    and self._layout[idx] == _NONE
                )
                is_watched = watched_keys is not None and key_id in watched_keys
                was_active = key_id in self._active_keys

                if travel == 0:
                    self._active_keys.discard(key_id)
                    if not is_watched and not was_active:
                        continue
                    if is_known_empty and not is_watched and not was_active:
                        continue
                    norm = 0.0
                else:
                    self._active_keys.add(key_id)
                    norm = min(1.0, float(travel) / MADLIONS_MAX_TRAVEL)

                samples.append(
                    AnalogSample(
                        device_id=device_id,
                        key_id=key_id,
                        normalized=norm,
                        raw_value=float(travel) / 100.0,
                        raw_unit="mm",
                        timestamp=timestamp,
                    )
                )

        self.last_poll_responded = any_replied
        return samples
