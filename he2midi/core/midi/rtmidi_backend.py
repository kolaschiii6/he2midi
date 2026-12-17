"""Cross-platform MIDI Output via python-rtmidi (Linux ALSA/JACK & macOS CoreMIDI)."""

from __future__ import annotations

from typing import Any

from .base import MidiOutputBackend, MidiPortInfo


def _import_rtmidi() -> Any:
    try:
        import rtmidi  # type: ignore[import-not-found]

        return rtmidi
    except ImportError as exc:
        raise RuntimeError(
            "python-rtmidi is required for MIDI output on Linux/macOS. "
            "Install it with: pip install python-rtmidi"
        ) from exc


class RtMidiOutBackend(MidiOutputBackend):
    """MIDI output backend powered by python-rtmidi (supports native virtual ports)."""

    def __init__(self) -> None:
        self._midiout: Any | None = None
        self._port_name: str = ""
        self._is_open: bool = False

    def _ensure_client(self) -> Any:
        if self._midiout is None:
            rtmidi = _import_rtmidi()
            self._midiout = rtmidi.MidiOut()
        return self._midiout

    @property
    def supports_virtual_port(self) -> bool:
        return True

    @property
    def is_open(self) -> bool:
        return self._is_open and self._midiout is not None

    @property
    def active_port_name(self) -> str:
        return self._port_name

    def list_ports(self) -> list[MidiPortInfo]:
        try:
            client = self._ensure_client()
            raw_ports = client.get_ports()
        except Exception:
            return []
        return [
            MidiPortInfo(port_id=str(idx), name=str(name), is_virtual=False)
            for idx, name in enumerate(raw_ports)
        ]

    def open_port(self, port_id_or_name: str) -> MidiPortInfo:
        client = self._ensure_client()
        ports = self.list_ports()
        target: MidiPortInfo | None = None
        for p in ports:
            if p.port_id == port_id_or_name or p.name == port_id_or_name:
                target = p
                break
        if target is None:
            low = port_id_or_name.lower()
            for p in ports:
                if low in p.name.lower():
                    target = p
                    break
        if target is None:
            raise RuntimeError(f"MIDI output port not found: {port_id_or_name!r}")

        self.close()
        client = self._ensure_client()
        client.open_port(int(target.port_id))
        self._is_open = True
        self._port_name = target.name
        return target

    def open_virtual_port(self, name: str = "he2midi") -> MidiPortInfo:
        self.close()
        client = self._ensure_client()
        client.open_virtual_port(name)
        self._is_open = True
        self._port_name = name
        return MidiPortInfo(port_id=f"virtual:{name}", name=name, is_virtual=True)

    def close(self) -> None:
        if self._midiout is not None and self._is_open:
            try:
                self._midiout.close_port()
            except Exception:
                pass
        self._is_open = False
        self._port_name = ""

    def send_cc(self, channel: int, cc_number: int, value: int) -> None:
        if not self.is_open or self._midiout is None:
            return
        ch = max(0, min(15, int(channel) - 1))
        cc = max(0, min(127, int(cc_number)))
        val = max(0, min(127, int(value)))
        self._midiout.send_message([0xB0 | ch, cc, val])
