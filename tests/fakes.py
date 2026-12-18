"""In-memory test doubles for HID transport, Wooting SDK, and MIDI output (test-only)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Callable, Sequence

from he2midi.core.inputs.base import DeviceStatus
from he2midi.core.inputs.hid_transport import HidDeviceInfo, HidHandle
from he2midi.core.inputs.wooting_sdk import (
    WOOTING_RESULT_UNINITIALIZED,
    WootingSdkDeviceInfo,
    WootingSdkError,
)
from he2midi.core.midi.base import MidiOutputBackend, MidiPortInfo


class FakeHidHandle:
    """In-memory HidHandle double for unit tests and HID fixture replay."""

    def __init__(
        self,
        read_queue: list[bytes | list[int] | Exception] | None = None,
        on_write: Callable[[bytes], list[bytes | list[int]] | None] | None = None,
        feature_reports: dict[int, bytes | list[int]] | None = None,
    ) -> None:
        self._read_queue: deque[bytes | list[int] | Exception] = deque(read_queue or [])
        self._on_write = on_write
        self._feature_reports: dict[int, list[int]] = {
            rid: list(data) for rid, data in (feature_reports or {}).items()
        }
        self.written: list[bytes] = []
        self.sent_feature_reports: list[bytes] = []
        self.read_timeouts: list[int] = []
        self.nonblocking: bool = False
        self.closed: bool = False

    def push_input_report(self, report: bytes | list[int] | Exception) -> None:
        self._read_queue.append(report)

    def set_nonblocking(self, nonblocking: bool) -> None:
        self.nonblocking = bool(nonblocking)

    def read(self, max_length: int, timeout_ms: int = 0) -> list[int]:
        if self.closed:
            raise OSError("HID handle is closed")
        if timeout_ms == 0 and not self.nonblocking:
            raise AssertionError(
                "Blocking hidapi read(timeout_ms=0) waits indefinitely when nonblocking=False"
            )
        self.read_timeouts.append(timeout_ms)
        if not self._read_queue:
            return []
        item = self._read_queue.popleft()
        if isinstance(item, Exception):
            raise item
        return list(item)[:max_length]

    def write(self, data: bytes | list[int]) -> int:
        if self.closed:
            raise OSError("HID handle is closed")
        raw = bytes(data)
        self.written.append(raw)
        if self._on_write is not None:
            replies = self._on_write(raw)
            if replies:
                for reply in replies:
                    self._read_queue.append(reply)
        return len(raw)

    def get_feature_report(self, report_id: int, max_length: int) -> list[int]:
        if self.closed:
            raise OSError("HID handle is closed")
        return list(self._feature_reports.get(report_id, []))[:max_length]

    def send_feature_report(self, data: bytes | list[int]) -> int:
        if self.closed:
            raise OSError("HID handle is closed")
        raw = bytes(data)
        self.sent_feature_reports.append(raw)
        return len(raw)

    def close(self) -> None:
        self.closed = True


class FakeHidTransport:
    """In-memory HidTransport double for hardware-free discovery and session tests."""

    def __init__(
        self,
        devices: list[HidDeviceInfo] | None = None,
        handles: dict[bytes, FakeHidHandle | Exception] | None = None,
    ) -> None:
        self.devices: list[HidDeviceInfo] = list(devices or [])
        self.handles: dict[bytes, FakeHidHandle | Exception] = dict(handles or {})

    def enumerate(self, vendor_id: int = 0, product_id: int = 0) -> list[HidDeviceInfo]:
        out: list[HidDeviceInfo] = []
        for dev in self.devices:
            if vendor_id and dev.vendor_id != vendor_id:
                continue
            if product_id and dev.product_id != product_id:
                continue
            out.append(dev)
        return out

    def open_path(self, path: bytes) -> HidHandle:
        entry = self.handles.get(path)
        if entry is None:
            raise OSError(f"FakeHidTransport: path not found {path!r}")
        if isinstance(entry, Exception):
            raise entry
        entry.closed = False
        return entry


class FakeWootingSdkClient:
    """Deterministic in-memory Wooting SDK client for hardware-free unit & integration tests."""

    def __init__(
        self,
        devices: Sequence[WootingSdkDeviceInfo] | None = None,
        *,
        library_path: str = "C:/Program Files/WootingAnalogPlugins/wooting_analog_wrapper.dll",
        init_error: WootingSdkError | None = None,
    ) -> None:
        self._devices: list[WootingSdkDeviceInfo] = list(devices or [])
        self._library_path = library_path
        self._init_error = init_error
        self._initialised = False
        self._buffers: dict[int, list[dict[int, float] | Exception]] = {}
        self._current_state: dict[int, dict[int, float]] = {}
        self.init_calls = 0
        self.uninit_calls = 0
        self.read_calls = 0

    @property
    def library_path(self) -> str:
        return self._library_path

    @property
    def is_initialised(self) -> bool:
        return self._initialised

    def set_devices(self, devices: Sequence[WootingSdkDeviceInfo]) -> None:
        self._devices = list(devices)

    def push_frame(self, device_id: int, readings: dict[int, float]) -> None:
        self._buffers.setdefault(device_id, []).append(dict(readings))

    def push_error(self, device_id: int, exc: Exception) -> None:
        self._buffers.setdefault(device_id, []).append(exc)

    def set_state(self, device_id: int, readings: dict[int, float]) -> None:
        self._current_state[device_id] = dict(readings)

    def initialise(self) -> int:
        self.init_calls += 1
        if self._init_error is not None:
            raise self._init_error
        self._initialised = True
        return len(self._devices)

    def uninitialise(self) -> None:
        self.uninit_calls += 1
        self._initialised = False

    def get_connected_devices(self) -> list[WootingSdkDeviceInfo]:
        if not self._initialised:
            return []
        return list(self._devices)

    def read_full_buffer_device(self, device_id: int, max_keys: int = 64) -> dict[int, float]:
        self.read_calls += 1
        if not self._initialised:
            raise WootingSdkError(
                "SDK uninitialised",
                code=WOOTING_RESULT_UNINITIALIZED,
                status=DeviceStatus.DISCONNECTED,
            )
        queue = self._buffers.get(device_id)
        if queue:
            nxt = queue.pop(0)
            if isinstance(nxt, Exception):
                raise nxt
            self._current_state[device_id] = dict(nxt)
            return dict(nxt)
        return dict(self._current_state.get(device_id, {}))


@dataclass(frozen=True)
class RecordedMidiMessage:
    channel: int
    cc_number: int
    value: int


class MockMidiOut(MidiOutputBackend):
    """Test double that records all emitted MIDI CC messages without OS MIDI calls."""

    def __init__(
        self,
        ports: list[MidiPortInfo] | None = None,
        *,
        supports_virtual: bool = False,
    ) -> None:
        self._ports: list[MidiPortInfo] = (
            list(ports)
            if ports is not None
            else [MidiPortInfo(port_id="0", name="loopMIDI Port", is_virtual=False)]
        )
        self._supports_virtual = supports_virtual
        self._open_port: MidiPortInfo | None = None
        self.messages: list[RecordedMidiMessage] = []

    @property
    def supports_virtual_port(self) -> bool:
        return self._supports_virtual

    @property
    def is_open(self) -> bool:
        return self._open_port is not None

    @property
    def active_port_name(self) -> str:
        return self._open_port.name if self._open_port is not None else ""

    def list_ports(self) -> list[MidiPortInfo]:
        return list(self._ports)

    def open_port(self, port_id_or_name: str) -> MidiPortInfo:
        for p in self._ports:
            if p.port_id == port_id_or_name or p.name == port_id_or_name:
                self._open_port = p
                return p
        low = port_id_or_name.lower()
        for p in self._ports:
            if low in p.name.lower():
                self._open_port = p
                return p
        raise RuntimeError(f"Mock MIDI port not found: {port_id_or_name!r}")

    def open_virtual_port(self, name: str = "he2midi") -> MidiPortInfo:
        if not self._supports_virtual:
            raise NotImplementedError("Virtual MIDI ports are disabled on this MockMidiOut.")
        info = MidiPortInfo(port_id=f"virtual:{name}", name=name, is_virtual=True)
        self._open_port = info
        return info

    def close(self) -> None:
        self._open_port = None

    def send_cc(self, channel: int, cc_number: int, value: int) -> None:
        if not self.is_open:
            return
        ch = max(1, min(16, int(channel)))
        cc = max(0, min(127, int(cc_number)))
        val = max(0, min(127, int(value)))
        self.messages.append(RecordedMidiMessage(channel=ch, cc_number=cc, value=val))

    def send_learn_sweep(self, channel: int, cc_number: int) -> None:
        """Fast, sleep-free learn sweep for deterministic unit tests."""
        if not self.is_open:
            return
        for val in range(0, 128, 8):
            self.send_cc(channel, cc_number, val)
        self.send_cc(channel, cc_number, 127)
        for val in range(127, -1, -8):
            self.send_cc(channel, cc_number, val)
        self.send_cc(channel, cc_number, 0)
