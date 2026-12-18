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
from ..keycodes import SC, analogsense_scancode_to_key_id
from .base import (
    DEFAULT_POLL_TIMEOUT_MS,
    HidProtocolAdapter,
    PollResult,
    build_stable_hid_device_id,
    drain_stale_input,
    emit_released_samples,
)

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
KEYCHRON_HANDSHAKE_TIMEOUT_MS = 50
_FULL_REPORT_CHUNK_SIZE = 30
_FULL_REPORT_CHUNKS = 4
_STOCK_SCAN_BATCH_SIZE = 8

_STOCK_WARNING_MESSAGE = (
    "Keychron/Lemokey stock firmware uses polled analog mode. "
    f"For lowest latency, consider flashing AnalogSense custom firmware ({KEYCHRON_CUSTOM_FW_URL})."
)


@dataclass(frozen=True)
class KeychronLayout:
    rows: int
    cols: int
    cells: tuple[int, ...]

    @property
    def size(self) -> int:
        return self.rows * self.cols


def _layout_overrides(
    base: KeychronLayout,
    overrides: dict[tuple[int, int], int],
) -> KeychronLayout:
    cells = list(base.cells)
    for (row, col), sc in overrides.items():
        cells[row * base.cols + col] = sc
    return KeychronLayout(rows=base.rows, cols=base.cols, cells=tuple(cells))


# NOTE: Enter at (2, 13) vs ISO Hash at (3, 12) wiring is extrapolated from ANSI
# and still requires physical-hardware verification on Keychron/Lemokey ISO HE boards.
_ISO_75_OVERRIDES: dict[tuple[int, int], int] = {
    (2, 13): SC.ENT,
    (3, 12): SC.NUHS,
    (4, 1): SC.NUBS,
}

LAYOUT_KEYCHRON_Q1_HE_ANSI = KeychronLayout(
    rows=6,
    cols=15,
    cells=(
        SC.ESC,  SC.F1,   SC.F2,   SC.F3,   SC.F4,   SC.F5,   SC.F6,   SC.F7,   SC.F8,   SC.F9,   SC.F10,  SC.F11,  SC.F12,  SC.DEL,  SC.NONE,
        SC.GRV,  SC.K1,   SC.K2,   SC.K3,   SC.K4,   SC.K5,   SC.K6,   SC.K7,   SC.K8,   SC.K9,   SC.K0,   SC.MINS, SC.EQL,  SC.BSPC, SC.PGUP,
        SC.TAB,  SC.Q,    SC.W,    SC.E,    SC.R,    SC.T,    SC.Y,    SC.U,    SC.I,    SC.O,    SC.P,    SC.LBRC, SC.RBRC, SC.BSLS, SC.PGDN,
        SC.CAPS, SC.A,    SC.S,    SC.D,    SC.F,    SC.G,    SC.H,    SC.J,    SC.K,    SC.L,    SC.SCLN, SC.QUOT, SC.ENT,  SC.HOME, SC.NONE,
        SC.LSFT, SC.NONE, SC.Z,    SC.X,    SC.C,    SC.V,    SC.B,    SC.N,    SC.M,    SC.COMM, SC.DOT,  SC.NONE, SC.SLSH, SC.RSFT, SC.UP,
        SC.LCTL, SC.LGUI, SC.LALT, SC.NONE, SC.NONE, SC.NONE, SC.SPC,  SC.NONE, SC.NONE, SC.RGUI, SC.FN,   SC.RCTL, SC.LEFT, SC.DOWN, SC.RIGHT,
    ),
)

LAYOUT_KEYCHRON_Q1_HE_ISO = _layout_overrides(LAYOUT_KEYCHRON_Q1_HE_ANSI, _ISO_75_OVERRIDES)

LAYOUT_KEYCHRON_Q3_HE = KeychronLayout(
    rows=6,
    cols=16,
    cells=(
        SC.ESC,  SC.F1,   SC.F2,   SC.F3,   SC.F4,   SC.F5,   SC.F6,   SC.F7,   SC.F8,   SC.F9,   SC.F10,  SC.F11,  SC.F12,  SC.PRTSCR, SC.OEM1, SC.OEM2,
        SC.GRV,  SC.K1,   SC.K2,   SC.K3,   SC.K4,   SC.K5,   SC.K6,   SC.K7,   SC.K8,   SC.K9,   SC.K0,   SC.MINS, SC.EQL,  SC.BSPC,   SC.INS,  SC.HOME,
        SC.TAB,  SC.Q,    SC.W,    SC.E,    SC.R,    SC.T,    SC.Y,    SC.U,    SC.I,    SC.O,    SC.P,    SC.LBRC, SC.RBRC, SC.BSLS,   SC.DEL,  SC.END,
        SC.CAPS, SC.A,    SC.S,    SC.D,    SC.F,    SC.G,    SC.H,    SC.J,    SC.K,    SC.L,    SC.SCLN, SC.QUOT, SC.NONE, SC.ENT,    SC.PGUP, SC.PGDN,
        SC.LSFT, SC.NONE, SC.Z,    SC.X,    SC.C,    SC.V,    SC.B,    SC.N,    SC.M,    SC.COMM, SC.DOT,  SC.NONE, SC.SLSH, SC.RSFT,   SC.NONE, SC.UP,
        SC.LCTL, SC.LGUI, SC.LALT, SC.NONE, SC.NONE, SC.NONE, SC.SPC,  SC.NONE, SC.NONE, SC.RALT, SC.RGUI, SC.FN,   SC.RCTL, SC.LEFT,   SC.DOWN, SC.RIGHT,
    ),
)

LAYOUT_KEYCHRON_Q5_HE = KeychronLayout(
    rows=6,
    cols=19,
    cells=(
        SC.ESC,  SC.NONE, SC.F1,   SC.F2,   SC.F3,   SC.F4,   SC.F5,   SC.F6,   SC.F7,   SC.F8,   SC.F9,   SC.F10,  SC.F11,  SC.F12,  SC.DEL,   SC.OEM1, SC.OEM2, SC.OEM3, SC.NONE,
        SC.GRV,  SC.K1,   SC.K2,   SC.K3,   SC.K4,   SC.K5,   SC.K6,   SC.K7,   SC.K8,   SC.K9,   SC.K0,   SC.MINS, SC.EQL,  SC.BSPC, SC.PGUP,  SC.NLCK, SC.PSLS, SC.PAST, SC.PMNS,
        SC.TAB,  SC.Q,    SC.W,    SC.E,    SC.R,    SC.T,    SC.Y,    SC.U,    SC.I,    SC.O,    SC.P,    SC.LBRC, SC.RBRC, SC.BSLS, SC.PGDN,  SC.P7,   SC.P8,   SC.P9,   SC.PPLS,
        SC.CAPS, SC.A,    SC.S,    SC.D,    SC.F,    SC.G,    SC.H,    SC.J,    SC.K,    SC.L,    SC.SCLN, SC.QUOT, SC.ENT,  SC.HOME, SC.NONE,  SC.P4,   SC.P5,   SC.P6,   SC.NONE,
        SC.LSFT, SC.NONE, SC.Z,    SC.X,    SC.C,    SC.V,    SC.B,    SC.N,    SC.M,    SC.COMM, SC.DOT,  SC.NONE, SC.SLSH, SC.RSFT, SC.UP,    SC.P1,   SC.P2,   SC.P3,   SC.PENT,
        SC.LCTL, SC.LGUI, SC.LALT, SC.NONE, SC.NONE, SC.NONE, SC.SPC,  SC.NONE, SC.NONE, SC.RGUI, SC.FN,   SC.RCTL, SC.LEFT, SC.DOWN, SC.RIGHT, SC.NONE, SC.P0,   SC.PDOT, SC.NONE,
    ),
)

LAYOUT_KEYCHRON_K2_HE_ANSI = KeychronLayout(
    rows=6,
    cols=16,
    cells=(
        SC.ESC,  SC.F1,   SC.F2,   SC.F3,   SC.F4,   SC.F5,   SC.F6,   SC.F7,   SC.F8,   SC.F9,   SC.F10,  SC.F11,  SC.F12,  SC.PRTSCR, SC.DEL,  SC.OEM2,
        SC.GRV,  SC.K1,   SC.K2,   SC.K3,   SC.K4,   SC.K5,   SC.K6,   SC.K7,   SC.K8,   SC.K9,   SC.K0,   SC.MINS, SC.EQL,  SC.BSPC,   SC.PGUP, SC.NONE,
        SC.TAB,  SC.Q,    SC.W,    SC.E,    SC.R,    SC.T,    SC.Y,    SC.U,    SC.I,    SC.O,    SC.P,    SC.LBRC, SC.RBRC, SC.BSLS,   SC.PGDN, SC.NONE,
        SC.CAPS, SC.A,    SC.S,    SC.D,    SC.F,    SC.G,    SC.H,    SC.J,    SC.K,    SC.L,    SC.SCLN, SC.QUOT, SC.ENT,  SC.HOME,   SC.NONE, SC.NONE,
        SC.LSFT, SC.NONE, SC.Z,    SC.X,    SC.C,    SC.V,    SC.B,    SC.N,    SC.M,    SC.COMM, SC.DOT,  SC.SLSH, SC.RSFT, SC.UP,     SC.END,  SC.NONE,
        SC.LCTL, SC.LGUI, SC.LALT, SC.NONE, SC.NONE, SC.NONE, SC.SPC,  SC.NONE, SC.NONE, SC.RALT, SC.FN,   SC.RCTL, SC.LEFT, SC.DOWN,   SC.RIGHT, SC.NONE,
    ),
)

LAYOUT_KEYCHRON_K2_HE_ISO = _layout_overrides(LAYOUT_KEYCHRON_K2_HE_ANSI, _ISO_75_OVERRIDES)

LAYOUT_LEMOKEY_P1_HE_ANSI = KeychronLayout(
    rows=6,
    cols=15,
    cells=(
        SC.ESC,  SC.F1,   SC.F2,   SC.F3,   SC.F4,   SC.F5,   SC.F6,   SC.F7,   SC.F8,   SC.F9,   SC.F10,  SC.F11,  SC.F12,  SC.DEL,  SC.NONE,
        SC.GRV,  SC.K1,   SC.K2,   SC.K3,   SC.K4,   SC.K5,   SC.K6,   SC.K7,   SC.K8,   SC.K9,   SC.K0,   SC.MINS, SC.EQL,  SC.BSPC, SC.HOME,
        SC.TAB,  SC.Q,    SC.W,    SC.E,    SC.R,    SC.T,    SC.Y,    SC.U,    SC.I,    SC.O,    SC.P,    SC.LBRC, SC.RBRC, SC.BSLS, SC.PGUP,
        SC.CAPS, SC.A,    SC.S,    SC.D,    SC.F,    SC.G,    SC.H,    SC.J,    SC.K,    SC.L,    SC.SCLN, SC.QUOT, SC.ENT,  SC.PGDN, SC.NONE,
        SC.LSFT, SC.NONE, SC.Z,    SC.X,    SC.C,    SC.V,    SC.B,    SC.N,    SC.M,    SC.COMM, SC.DOT,  SC.NONE, SC.SLSH, SC.RSFT, SC.UP,
        SC.LCTL, SC.LGUI, SC.LALT, SC.NONE, SC.NONE, SC.NONE, SC.SPC,  SC.NONE, SC.NONE, SC.RGUI, SC.FN,   SC.RCTL, SC.LEFT, SC.DOWN, SC.RIGHT,
    ),
)

LAYOUT_LEMOKEY_P1_HE_ISO = _layout_overrides(LAYOUT_LEMOKEY_P1_HE_ANSI, _ISO_75_OVERRIDES)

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


def _normalize_travel(travel: int) -> float:
    if travel < KEYCHRON_NOISE_FLOOR:
        return 0.0
    return min(1.0, float(travel) / KEYCHRON_MAX_TRAVEL)


def _read_matching_packet(
    handle: HidHandle,
    cmd: int,
    subcmd: int,
    max_reads: int = 6,
    timeout_ms: int = DEFAULT_POLL_TIMEOUT_MS,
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
            if sc != SC.NONE:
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

    @property
    def has_custom_firmware(self) -> bool:
        return self._has_full_report

    @property
    def am_version(self) -> int:
        return self._am_version

    def _index_to_key_id(self, idx: int) -> str:
        if 0 <= idx < len(self._layout.cells):
            sc = self._layout.cells[idx]
            if sc != SC.NONE:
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
        key_count = sum(1 for sc in layout.cells if sc != SC.NONE)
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
        drain_stale_input(handle)
        handle.write(build_keychron_version_request())
        reply = _read_matching_packet(
            handle,
            KC_HE_CMD,
            AMC_GET_VERSION,
            max_reads=8,
            timeout_ms=KEYCHRON_HANDSHAKE_TIMEOUT_MS,
        )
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

        drain_stale_input(handle, max_reads=16)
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

        samples.extend(emit_released_samples(self._active_keys, current_keys, device_id, "u8", timestamp))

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

    def _poll_full_matrix(
        self,
        handle: HidHandle,
        device_id: str,
        watched_keys: set[str] | None,
        timestamp: float,
    ) -> PollResult:
        drain_stale_input(handle)
        handle.write(build_keychron_all_request())
        chunks: list[bytes] = []
        for _ in range(_FULL_REPORT_CHUNKS):
            pkt = _read_matching_packet(
                handle,
                KC_HE_CMD,
                AMC_GET_REALTIME_TRAVEL_ALL,
                max_reads=6,
                timeout_ms=DEFAULT_POLL_TIMEOUT_MS,
            )
            if pkt is None or len(pkt) < 32:
                drain_stale_input(handle)
                return PollResult([], responded=False)
            chunks.append(pkt[2:32])

        combined = b"".join(chunks)
        samples = self._decode_full_matrix(
            combined,
            device_id=device_id,
            watched_keys=watched_keys,
            timestamp=timestamp,
        )
        return PollResult(samples, responded=True)

    def _poll_stock_single(
        self,
        handle: HidHandle,
        device_id: str,
        watched_keys: set[str] | None,
        timestamp: float,
    ) -> PollResult:
        if watched_keys is not None:
            indices_to_poll = self._resolve_watched_indices(watched_keys)
            watched_resolved = {self._index_to_key_id(idx) for idx in indices_to_poll} | watched_keys
            self._active_keys.intersection_update(watched_resolved)
            self._active_indices.intersection_update(indices_to_poll)
        else:
            # Bind/Learn scan: poll a bounded slice per tick plus any currently pressed keys
            total = len(self._valid_indices)
            if total == 0:
                return PollResult([], responded=True)
            batch: list[int] = []
            for _ in range(min(_STOCK_SCAN_BATCH_SIZE, total)):
                batch.append(self._valid_indices[self._scan_cursor])
                self._scan_cursor = (self._scan_cursor + 1) % total
            for active_idx in sorted(self._active_indices):
                if active_idx not in batch:
                    batch.append(active_idx)
            indices_to_poll = batch

        if not indices_to_poll:
            return PollResult([], responded=True)

        value_offset = 6 if self._am_version >= 4 else 3
        samples: list[AnalogSample] = []
        any_replied = False

        for idx in indices_to_poll:
            row = idx // self._layout.cols
            col = idx % self._layout.cols
            drain_stale_input(handle)
            handle.write(build_keychron_single_request(row, col))
            pkt = _read_matching_packet(
                handle,
                KC_HE_CMD,
                AMC_GET_REALTIME_TRAVEL,
                max_reads=4,
                timeout_ms=DEFAULT_POLL_TIMEOUT_MS,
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

        return PollResult(samples, responded=any_replied)

    def poll_once(
        self,
        handle: HidHandle,
        device_id: str,
        watched_keys: set[str] | None,
        timestamp: float,
    ) -> PollResult:
        if not self._handshake_done and not self._run_handshake(handle):
            return PollResult([], responded=False)

        if self._has_full_report:
            return self._poll_full_matrix(handle, device_id, watched_keys, timestamp)
        return self._poll_stock_single(handle, device_id, watched_keys, timestamp)
