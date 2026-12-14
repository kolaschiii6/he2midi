"""Zero-dependency Windows MIDI Output using native winmm.dll via ctypes."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import time


class MIDIOUTCAPSW(ctypes.Structure):
    _fields_ = [
        ("wMid", wintypes.WORD),
        ("wPid", wintypes.WORD),
        ("vDriverVersion", wintypes.UINT),
        ("szPname", wintypes.WCHAR * 32),
        ("wTechnology", wintypes.WORD),
        ("wVoices", wintypes.WORD),
        ("wNotes", wintypes.WORD),
        ("wChannelMask", wintypes.WORD),
        ("dwSupport", wintypes.DWORD),
    ]


_winmm = ctypes.WinDLL("winmm")
_HMIDIOUT = wintypes.HANDLE
_LPHMIDIOUT = ctypes.POINTER(_HMIDIOUT)

_winmm.midiOutGetNumDevs.argtypes = []
_winmm.midiOutGetNumDevs.restype = wintypes.UINT

_winmm.midiOutGetDevCapsW.argtypes = [wintypes.UINT, ctypes.POINTER(MIDIOUTCAPSW), wintypes.UINT]
_winmm.midiOutGetDevCapsW.restype = wintypes.UINT

_winmm.midiOutOpen.argtypes = [_LPHMIDIOUT, wintypes.UINT, wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD]
_winmm.midiOutOpen.restype = wintypes.UINT

_winmm.midiOutShortMsg.argtypes = [_HMIDIOUT, wintypes.DWORD]
_winmm.midiOutShortMsg.restype = wintypes.UINT

_winmm.midiOutClose.argtypes = [_HMIDIOUT]
_winmm.midiOutClose.restype = wintypes.UINT


def list_output_ports() -> list[tuple[int, str]]:
    """Return list of (device_id, port_name) for all Windows MIDI output ports."""
    count = _winmm.midiOutGetNumDevs()
    ports: list[tuple[int, str]] = []
    caps = MIDIOUTCAPSW()
    for idx in range(count):
        if _winmm.midiOutGetDevCapsW(idx, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
            ports.append((idx, caps.szPname))
    return ports


def find_preferred_port(preferred_name: str = "") -> tuple[int, str] | None:
    """Find preferred port by name, or auto-select loopMIDI / he2midi virtual port."""
    ports = list_output_ports()
    if not ports:
        return None
    if preferred_name:
        for idx, name in ports:
            if preferred_name.lower() in name.lower():
                return (idx, name)
    for idx, name in ports:
        low = name.lower()
        if "loopmidi" in low or "he2midi" in low:
            return (idx, name)
    return None


class WinMMMidiOut:
    """Lightweight Windows MIDI Output wrapper."""

    def __init__(self) -> None:
        self._handle: _HMIDIOUT | None = None
        self.port_name: str = ""
        self.port_id: int = -1

    @property
    def is_open(self) -> bool:
        return self._handle is not None

    def open(self, port_id: int, port_name: str = "") -> None:
        self.close()
        handle = _HMIDIOUT()
        res = _winmm.midiOutOpen(ctypes.byref(handle), port_id, None, None, 0)
        if res != 0:
            raise RuntimeError(f"midiOutOpen failed for port {port_id} ({port_name}), error={res}")
        self._handle = handle
        self.port_id = port_id
        self.port_name = port_name

    def close(self) -> None:
        if self._handle is not None:
            _winmm.midiOutClose(self._handle)
            self._handle = None
            self.port_id = -1
            self.port_name = ""

    def send_cc(self, channel: int, cc_number: int, value: int) -> None:
        """Send MIDI Control Change (channel 1-16, cc 0-127, value 0-127)."""
        if self._handle is None:
            return
        ch = max(0, min(15, channel - 1))
        cc = max(0, min(127, int(cc_number)))
        val = max(0, min(127, int(value)))
        status = 0xB0 | ch
        dw_msg = status | (cc << 8) | (val << 16)
        _winmm.midiOutShortMsg(self._handle, dw_msg)

    def send_learn_sweep(self, channel: int, cc_number: int) -> None:
        """Emit a clean 0 -> 127 -> 0 CC sweep for DAW/VST MIDI Learn."""
        if self._handle is None:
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
