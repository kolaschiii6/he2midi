"""Madlions MAD60HE / MAD68HE / MAD68R Direct HID adapter (VID 0x373B, 0xFF60:0x61).

Protocol commands and layouts adapted from the MIT-licensed AnalogSense.js and Soup
projects (Copyright (c) Calamity, Inc.; see THIRD_PARTY_NOTICES.md).

Unrecognized Madlions PIDs exposing 0xFF60:0x61 fall back gracefully to canonical
``matrix:<idx>`` identifiers so newer variants remain bindable out of the box.
"""

from __future__ import annotations

from ..base import AnalogSample, DeviceStatus, InputDeviceDescriptor, TransportMode
from ..hid_transport import HidDeviceInfo, HidHandle
from ..keycodes import SC, analogsense_scancode_to_key_id
from .base import (
    DEFAULT_POLL_TIMEOUT_MS,
    HidProtocolAdapter,
    PollResult,
    build_stable_hid_device_id,
    drain_stale_input,
)

MADLIONS_VID = 0x373B
MADLIONS_USAGE_PAGE = 0xFF60
MADLIONS_USAGE = 0x61
MADLIONS_REPLY_HEADER = b"\x02\x96\x1c"
MADLIONS_MAX_TRAVEL = 350.0  # 0.01 mm units (3.50 mm full travel)
MADLIONS_CHUNK_KEYS = 4
MADLIONS_FALLBACK_SLOTS = 80

MAD60HE_PIDS = frozenset({0x1053, 0x1054, 0x1055, 0x1056, 0x105D})
MAD68HE_PIDS = frozenset({0x1058, 0x1059, 0x105A, 0x105C, 0x1125})
MAD68R_PIDS = frozenset({0x10A7})

# 5 x 14 = 70 matrix positions
LAYOUT_MADLIONS_MAD60HE: tuple[int, ...] = (
    SC.ESC,  SC.K1,   SC.K2,   SC.K3,   SC.K4,   SC.K5,   SC.K6,   SC.K7,   SC.K8,   SC.K9,   SC.K0,   SC.MINS, SC.EQL,  SC.BSPC,
    SC.TAB,  SC.Q,    SC.W,    SC.E,    SC.R,    SC.T,    SC.Y,    SC.U,    SC.I,    SC.O,    SC.P,    SC.LBRC, SC.RBRC, SC.BSLS,
    SC.CAPS, SC.A,    SC.S,    SC.D,    SC.F,    SC.G,    SC.H,    SC.J,    SC.K,    SC.L,    SC.SCLN, SC.QUOT, SC.NONE, SC.ENT,
    SC.LSFT, SC.NONE, SC.Z,    SC.X,    SC.C,    SC.V,    SC.B,    SC.N,    SC.M,    SC.COMM, SC.DOT,  SC.SLSH, SC.NONE, SC.RSFT,
    SC.LCTL, SC.LGUI, SC.LALT, SC.NONE, SC.NONE, SC.NONE, SC.SPC,  SC.NONE, SC.NONE, SC.RGUI, SC.RALT, SC.CTX,  SC.RCTL, SC.FN,
)

# 5 x 15 = 75 matrix positions
LAYOUT_MADLIONS_MAD68HE: tuple[int, ...] = (
    SC.ESC,  SC.K1,   SC.K2,   SC.K3,   SC.K4,   SC.K5,   SC.K6,   SC.K7,   SC.K8,   SC.K9,   SC.K0,   SC.MINS, SC.EQL,  SC.BSPC, SC.INS,
    SC.TAB,  SC.Q,    SC.W,    SC.E,    SC.R,    SC.T,    SC.Y,    SC.U,    SC.I,    SC.O,    SC.P,    SC.LBRC, SC.RBRC, SC.BSLS, SC.DEL,
    SC.CAPS, SC.A,    SC.S,    SC.D,    SC.F,    SC.G,    SC.H,    SC.J,    SC.K,    SC.L,    SC.SCLN, SC.QUOT, SC.NONE, SC.ENT,  SC.PGUP,
    SC.LSFT, SC.NONE, SC.Z,    SC.X,    SC.C,    SC.V,    SC.B,    SC.N,    SC.M,    SC.COMM, SC.DOT,  SC.SLSH, SC.RSFT, SC.UP,   SC.PGDN,
    SC.LCTL, SC.LGUI, SC.LALT, SC.NONE, SC.NONE, SC.NONE, SC.SPC,  SC.NONE, SC.NONE, SC.RALT, SC.FN,   SC.RCTL, SC.LEFT, SC.DOWN, SC.RIGHT,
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
                if sc != SC.NONE:
                    kid = analogsense_scancode_to_key_id(sc)
                    if kid is not None and kid not in self._key_id_to_index:
                        self._key_id_to_index[kid] = idx

        self._scan_offset: int = 0
        self._active_keys: set[str] = set()

    def _index_to_key_id(self, idx: int) -> str:
        if self._layout is not None and 0 <= idx < len(self._layout):
            sc = self._layout[idx]
            if sc != SC.NONE:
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
            sum(1 for sc in layout if sc != SC.NONE)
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
        drain_stale_input(handle, max_reads=16)

    def poll_once(
        self,
        handle: HidHandle,
        device_id: str,
        watched_keys: set[str] | None,
        timestamp: float,
    ) -> PollResult:
        if watched_keys is not None:
            self._active_keys.intersection_update(watched_keys)
            chunk_offsets = self._chunk_offsets_for_watched(watched_keys)
            if not chunk_offsets:
                return PollResult([], responded=True)
        else:
            chunk_offsets = [self._scan_offset]
            self._scan_offset += MADLIONS_CHUNK_KEYS
            if self._scan_offset >= self._layout_size:
                self._scan_offset = 0

        samples: list[AnalogSample] = []
        any_replied = False

        for offset in chunk_offsets:
            drain_stale_input(handle)
            handle.write(build_madlions_poll_request(offset, MADLIONS_CHUNK_KEYS))

            expected_offset = offset & 0xFF
            data: bytes | None = None
            for _ in range(6):
                raw = handle.read(64, timeout_ms=DEFAULT_POLL_TIMEOUT_MS)
                if not raw:
                    break
                pkt = bytes(raw)
                if len(pkt) >= 27 and pkt[:3] == MADLIONS_REPLY_HEADER and pkt[6] == expected_offset:
                    data = pkt
                    break
            if data is None:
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
                    and self._layout[idx] == SC.NONE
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

        return PollResult(samples, responded=any_replied)
