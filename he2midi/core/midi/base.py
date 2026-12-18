"""Platform-neutral MIDI CC output backend interface and factory."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
import sys
import time


@dataclass(frozen=True)
class MidiPortInfo:
    """Metadata describing an available or open MIDI output port."""

    port_id: str
    name: str
    is_virtual: bool = False


class MidiOutputBackend(ABC):
    """Platform-neutral MIDI Control Change output backend."""

    @property
    @abstractmethod
    def supports_virtual_port(self) -> bool:
        """False on Windows WinMM (needs loopMIDI); True on Linux/macOS (python-rtmidi)."""

    @property
    @abstractmethod
    def is_open(self) -> bool:
        """Return True if a MIDI output port is currently open."""

    @property
    @abstractmethod
    def active_port_name(self) -> str:
        """Human-readable name of the currently open port, or empty string."""

    @abstractmethod
    def list_ports(self) -> list[MidiPortInfo]:
        """Enumerate available OS MIDI output ports."""

    @abstractmethod
    def open_port(self, port_id_or_name: str) -> MidiPortInfo:
        """Open an existing OS MIDI output port by port_id or name."""

    def open_virtual_port(self, name: str = "he2midi") -> MidiPortInfo:
        """Create and open a virtual MIDI output port (Linux ALSA/JACK, macOS CoreMIDI)."""
        raise NotImplementedError("Virtual MIDI ports are not supported on this platform.")

    @abstractmethod
    def close(self) -> None:
        """Close any currently open MIDI output port."""

    @abstractmethod
    def send_cc(self, channel: int, cc_number: int, value: int) -> None:
        """Send MIDI Control Change (channel 1-16, cc 0-127, value 0-127)."""

    def _resolve_port(self, port_id_or_name: str) -> MidiPortInfo:
        """Resolve an output port by exact port_id, exact name, or case-insensitive substring."""
        ports = self.list_ports()
        for p in ports:
            if p.port_id == port_id_or_name or p.name == port_id_or_name:
                return p
        low = port_id_or_name.lower()
        for p in ports:
            if low in p.name.lower():
                return p
        raise RuntimeError(f"MIDI output port not found: {port_id_or_name!r}")

    def find_preferred_port(self, preferred_name: str = "") -> MidiPortInfo | None:
        """Find preferred port by name, or auto-select a loopMIDI / he2midi port."""
        ports = self.list_ports()
        if not ports:
            return None
        if preferred_name:
            pref_low = preferred_name.lower()
            for port in ports:
                if port.name.lower() == pref_low:
                    return port
            for port in ports:
                if pref_low in port.name.lower():
                    return port
        for port in ports:
            low = port.name.lower()
            if "loopmidi" in low or "he2midi" in low:
                return port
        return None

    def send_learn_sweep(self, channel: int, cc_number: int) -> None:
        """Emit a clean 0 -> 127 -> 0 CC sweep for DAW/VST MIDI Learn."""
        if not self.is_open:
            return
        for val in range(0, 128, 8):
            self.send_cc(channel, cc_number, val)
            time.sleep(0.01)
        self.send_cc(channel, cc_number, 127)
        time.sleep(0.05)
        for val in range(127, -1, -8):
            self.send_cc(channel, cc_number, val)
            time.sleep(0.01)
        self.send_cc(channel, cc_number, 0)


def create_midi_backend() -> MidiOutputBackend:
    """Lazy OS factory — never imports winmm on Linux/macOS or rtmidi on Windows."""
    if sys.platform == "win32":
        from .winmm import WinMMMidiOut

        return WinMMMidiOut()
    from .rtmidi_backend import RtMidiOutBackend

    return RtMidiOutBackend()
