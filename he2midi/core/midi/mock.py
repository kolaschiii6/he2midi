"""In-memory mock MIDI output backend for deterministic hardware-free testing."""

from __future__ import annotations

from dataclasses import dataclass

from .base import MidiOutputBackend, MidiPortInfo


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
