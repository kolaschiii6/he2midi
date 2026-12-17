"""Zero-dependency Windows Gamepad/Joystick axis reader (XInput + WinMM joyGetPosEx)."""

from __future__ import annotations

import ctypes
import sys

from .base import LegacyAnalogInputBackend

_IS_WINDOWS = sys.platform == "win32"
_JOY_RETURNALL = 0x000000FF

if _IS_WINDOWS:
    from ctypes import wintypes

    class _XINPUT_GAMEPAD(ctypes.Structure):
        _fields_ = [
            ("wButtons", wintypes.WORD),
            ("bLeftTrigger", ctypes.c_ubyte),
            ("bRightTrigger", ctypes.c_ubyte),
            ("sThumbLX", ctypes.c_short),
            ("sThumbLY", ctypes.c_short),
            ("sThumbRX", ctypes.c_short),
            ("sThumbRY", ctypes.c_short),
        ]

    class _XINPUT_STATE(ctypes.Structure):
        _fields_ = [
            ("dwPacketNumber", wintypes.DWORD),
            ("Gamepad", _XINPUT_GAMEPAD),
        ]

    class _JOYINFOEX(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("dwXpos", wintypes.DWORD),
            ("dwYpos", wintypes.DWORD),
            ("dwZpos", wintypes.DWORD),
            ("dwRpos", wintypes.DWORD),
            ("dwUpos", wintypes.DWORD),
            ("dwVpos", wintypes.DWORD),
            ("dwButtons", wintypes.DWORD),
            ("dwButtonNumber", wintypes.DWORD),
            ("dwPOV", wintypes.DWORD),
            ("dwReserved1", wintypes.DWORD),
            ("dwReserved2", wintypes.DWORD),
        ]

    def _load_xinput():
        for dll_name in ("xinput1_4", "xinput1_3", "xinput9_1_0"):
            try:
                lib = ctypes.WinDLL(dll_name)
                lib.XInputGetState.argtypes = [wintypes.DWORD, ctypes.POINTER(_XINPUT_STATE)]
                lib.XInputGetState.restype = wintypes.DWORD
                return lib
            except OSError:
                continue
        return None

    _xinput = _load_xinput()
    _winmm = ctypes.WinDLL("winmm")
    _winmm.joyGetPosEx.argtypes = [wintypes.UINT, ctypes.POINTER(_JOYINFOEX)]
    _winmm.joyGetPosEx.restype = wintypes.UINT
else:
    _xinput = None
    _winmm = None


class GamepadWinBackend(LegacyAnalogInputBackend):
    """Reads analog axes from XInput (virtual Xbox / Wooting / HallJoy) and WinMM Joysticks."""

    name = "gamepad"

    def __init__(self) -> None:
        self._active_xinput_ids: list[int] = []
        self._active_joy_ids: list[int] = []

    def open(self) -> bool:
        self._active_xinput_ids.clear()
        self._active_joy_ids.clear()
        if not _IS_WINDOWS:
            return False

        if _xinput is not None:
            state = _XINPUT_STATE()
            for uid in range(4):
                if _xinput.XInputGetState(uid, ctypes.byref(state)) == 0:
                    self._active_xinput_ids.append(uid)

        if _winmm is not None:
            info = _JOYINFOEX()
            info.dwSize = ctypes.sizeof(_JOYINFOEX)
            info.dwFlags = _JOY_RETURNALL
            for jid in range(16):
                if _winmm.joyGetPosEx(jid, ctypes.byref(info)) == 0:
                    self._active_joy_ids.append(jid)

        return bool(self._active_xinput_ids or self._active_joy_ids)

    def close(self) -> None:
        self._active_xinput_ids.clear()
        self._active_joy_ids.clear()

    def read_channels(self) -> dict[int, float]:
        channels: dict[int, float] = {}
        if not _IS_WINDOWS:
            return channels

        # XInput channels: 0..5 per controller (LT, RT, LX, LY, RX, RY)
        if _xinput is not None:
            state = _XINPUT_STATE()
            for uid in self._active_xinput_ids:
                if _xinput.XInputGetState(uid, ctypes.byref(state)) == 0:
                    gp = state.Gamepad
                    base = uid * 6
                    channels[base + 0] = gp.bLeftTrigger / 255.0
                    channels[base + 1] = gp.bRightTrigger / 255.0
                    channels[base + 2] = (gp.sThumbLX + 32768) / 65535.0
                    channels[base + 3] = (gp.sThumbLY + 32768) / 65535.0
                    channels[base + 4] = (gp.sThumbRX + 32768) / 65535.0
                    channels[base + 5] = (gp.sThumbRY + 32768) / 65535.0

        # WinMM DirectInput Joystick channels: 100 + jid*6 + axis(0..5)
        if _winmm is not None:
            info = _JOYINFOEX()
            info.dwSize = ctypes.sizeof(_JOYINFOEX)
            info.dwFlags = _JOY_RETURNALL
            for jid in self._active_joy_ids:
                if _winmm.joyGetPosEx(jid, ctypes.byref(info)) == 0:
                    base = 100 + jid * 6
                    channels[base + 0] = info.dwXpos / 65535.0
                    channels[base + 1] = info.dwYpos / 65535.0
                    channels[base + 2] = info.dwZpos / 65535.0
                    channels[base + 3] = info.dwRpos / 65535.0
                    channels[base + 4] = info.dwUpos / 65535.0
                    channels[base + 5] = info.dwVpos / 65535.0

        return channels
