"""Zero-dependency Windows MIDI Output using native winmm.dll via ctypes."""

from __future__ import annotations

import ctypes
import sys

from .base import MidiOutputBackend, MidiPortInfo

_IS_WINDOWS = sys.platform == "win32"

if _IS_WINDOWS:
    from ctypes import wintypes

    class _MIDIOUTCAPSW(ctypes.Structure):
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

    _winmm.midiOutGetDevCapsW.argtypes = [
        wintypes.UINT,
        ctypes.POINTER(_MIDIOUTCAPSW),
        wintypes.UINT,
    ]
    _winmm.midiOutGetDevCapsW.restype = wintypes.UINT

    _winmm.midiOutOpen.argtypes = [
        _LPHMIDIOUT,
        wintypes.UINT,
        wintypes.LPVOID,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    _winmm.midiOutOpen.restype = wintypes.UINT

    _winmm.midiOutShortMsg.argtypes = [_HMIDIOUT, wintypes.DWORD]
    _winmm.midiOutShortMsg.restype = wintypes.UINT

    _winmm.midiOutClose.argtypes = [_HMIDIOUT]
    _winmm.midiOutClose.restype = wintypes.UINT
else:
    _winmm = None
    _HMIDIOUT = None


class WinMMMidiOut(MidiOutputBackend):
    """Lightweight Windows MIDI Output wrapper over winmm.dll."""

    def __init__(self) -> None:
        self._handle: object | None = None
        self._port_name: str = ""
        self._port_id: int = -1

    @property
    def supports_virtual_port(self) -> bool:
        return False

    @property
    def is_open(self) -> bool:
        return self._handle is not None

    @property
    def active_port_name(self) -> str:
        return self._port_name

    def list_ports(self) -> list[MidiPortInfo]:
        if not _IS_WINDOWS or _winmm is None:
            return []
        count = _winmm.midiOutGetNumDevs()
        ports: list[MidiPortInfo] = []
        caps = _MIDIOUTCAPSW()
        for idx in range(count):
            if _winmm.midiOutGetDevCapsW(idx, ctypes.byref(caps), ctypes.sizeof(caps)) == 0:
                ports.append(MidiPortInfo(port_id=str(idx), name=caps.szPname, is_virtual=False))
        return ports

    def open_port(self, port_id_or_name: str) -> MidiPortInfo:
        if not _IS_WINDOWS or _winmm is None or _HMIDIOUT is None:
            raise RuntimeError("WinMMMidiOut is only supported on Windows.")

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

        port_idx = int(target.port_id)
        self.close()
        handle = _HMIDIOUT()
        res = _winmm.midiOutOpen(ctypes.byref(handle), port_idx, None, None, 0)
        if res != 0:
            raise RuntimeError(f"midiOutOpen failed for port {port_idx} ({target.name}), error={res}")
        self._handle = handle
        self._port_id = port_idx
        self._port_name = target.name
        return target

    def close(self) -> None:
        if self._handle is not None and _winmm is not None:
            _winmm.midiOutClose(self._handle)
            self._handle = None
            self._port_id = -1
            self._port_name = ""

    def send_cc(self, channel: int, cc_number: int, value: int) -> None:
        if self._handle is None or _winmm is None:
            return
        ch = max(0, min(15, int(channel) - 1))
        cc = max(0, min(127, int(cc_number)))
        val = max(0, min(127, int(value)))
        status = 0xB0 | ch
        dw_msg = status | (cc << 8) | (val << 16)
        _winmm.midiOutShortMsg(self._handle, dw_msg)
