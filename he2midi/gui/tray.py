"""Cross-platform system tray controller (native Win32 Shell_NotifyIconW + NullTrayController)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
import sys
import threading
from typing import Callable, Literal

# Cross-platform constants for Win32 power & hotplug message classification (unit-testable on any OS)
WM_POWERBROADCAST = 0x0218
WM_DEVICECHANGE = 0x0219
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMEAUTOMATIC = 0x0012
DBT_DEVNODES_CHANGED = 0x0007
DBT_DEVICEARRIVAL = 0x8000
DBT_DEVICEREMOVECOMPLETE = 0x8004


def classify_win32_system_event(
    msg: int,
    wparam: int,
) -> Literal["device_change", "power_resume"] | None:
    """Classify Win32 WM_DEVICECHANGE / WM_POWERBROADCAST messages into high-level events."""
    if msg == WM_DEVICECHANGE and wparam in (
        DBT_DEVICEARRIVAL,
        DBT_DEVICEREMOVECOMPLETE,
        DBT_DEVNODES_CHANGED,
    ):
        return "device_change"
    if msg == WM_POWERBROADCAST and wparam in (
        PBT_APMRESUMEAUTOMATIC,
        PBT_APMRESUMESUSPEND,
    ):
        return "power_resume"
    return None


class TrayController(ABC):
    """Minimal OS-neutral system tray interface."""

    @property
    @abstractmethod
    def is_supported(self) -> bool:
        """Return True if minimizing to system tray is supported on this platform."""

    @abstractmethod
    def show(self) -> None: ...

    @abstractmethod
    def hide(self) -> None: ...

    @abstractmethod
    def stop(self) -> None: ...


class NullTrayController(TrayController):
    """No-op tray controller used on platforms without a native tray implementation."""

    @property
    def is_supported(self) -> bool:
        return False

    def show(self) -> None:
        pass

    def hide(self) -> None:
        pass

    def stop(self) -> None:
        pass


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    shell32 = ctypes.windll.shell32
    kernel32 = ctypes.windll.kernel32

    # 64-bit safe LRESULT
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)

    # Win32 constants
    WM_NULL = 0x0000
    WM_DESTROY = 0x0002
    WM_CLOSE = 0x0010
    WM_COMMAND = 0x0111
    WM_USER = 0x0400
    WM_TRAYICON = WM_USER + 20
    WM_LBUTTONUP = 0x0202
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205

    NIM_ADD = 0x00000000
    NIM_MODIFY = 0x00000001
    NIM_DELETE = 0x00000002

    NIF_MESSAGE = 0x00000001
    NIF_ICON = 0x00000002
    NIF_TIP = 0x00000004

    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x00000010
    LR_DEFAULTSIZE = 0x00000040
    IDI_APPLICATION = 32512

    MF_STRING = 0x00000000
    MF_SEPARATOR = 0x00000800
    TPM_LEFTALIGN = 0x0000
    TPM_BOTTOMALIGN = 0x0020
    TPM_RIGHTBUTTON = 0x0002

    _CMD_SHOW = 1001
    _CMD_QUIT = 1002
    _WM_SHOW_ICON = WM_USER + 21
    _WM_HIDE_ICON = WM_USER + 22
    DBT_DEVTYP_DEVICEINTERFACE = 0x00000005
    DEVICE_NOTIFY_WINDOW_HANDLE = 0x00000000

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    # GUID_DEVINTERFACE_HID = {4D1E55B2-F16F-11CF-88CB-001111000030}
    _GUID_DEVINTERFACE_HID = GUID(
        0x4D1E55B2,
        0xF16F,
        0x11CF,
        (ctypes.c_ubyte * 8)(0x88, 0xCB, 0x00, 0x11, 0x11, 0x00, 0x00, 0x30),
    )

    class DEV_BROADCAST_DEVICEINTERFACE_W(ctypes.Structure):
        _fields_ = [
            ("dbcc_size", wintypes.DWORD),
            ("dbcc_devicetype", wintypes.DWORD),
            ("dbcc_reserved", wintypes.DWORD),
            ("dbcc_classguid", GUID),
            ("dbcc_name", wintypes.WCHAR * 1),
        ]

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", wintypes.UINT),
            ("lpfnWndProc", WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HICON),
            ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HBRUSH),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    class NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", wintypes.HICON),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("uVersion", wintypes.UINT),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
        ]

    # Explicit 64-bit safe Win32 signatures
    user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
    user32.RegisterClassW.restype = wintypes.ATOM
    user32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
    ]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE, wintypes.LPCWSTR, wintypes.UINT,
        ctypes.c_int, ctypes.c_int, wintypes.UINT,
    ]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
    user32.LoadIconW.restype = wintypes.HICON
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.DestroyIcon.restype = wintypes.BOOL
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL
    user32.DestroyWindow.argtypes = [wintypes.HWND]
    user32.DestroyWindow.restype = wintypes.BOOL
    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = wintypes.HMENU
    user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, wintypes.WPARAM, wintypes.LPCWSTR]
    user32.AppendMenuW.restype = wintypes.BOOL
    user32.DestroyMenu.argtypes = [wintypes.HMENU]
    user32.DestroyMenu.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    user32.GetCursorPos.restype = wintypes.BOOL
    user32.TrackPopupMenu.argtypes = [
        wintypes.HMENU, wintypes.UINT, ctypes.c_int, ctypes.c_int,
        ctypes.c_int, wintypes.HWND, wintypes.LPVOID,
    ]
    user32.TrackPopupMenu.restype = wintypes.BOOL
    user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    user32.GetMessageW.restype = wintypes.BOOL
    user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.TranslateMessage.restype = wintypes.BOOL
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    user32.DispatchMessageW.restype = LRESULT
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None
    user32.RegisterDeviceNotificationW.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD]
    user32.RegisterDeviceNotificationW.restype = wintypes.HANDLE
    user32.UnregisterDeviceNotification.argtypes = [wintypes.HANDLE]
    user32.UnregisterDeviceNotification.restype = wintypes.BOOL
    shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = wintypes.BOOL
    kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel32.GetModuleHandleW.restype = wintypes.HMODULE

    class Win32TrayIcon(TrayController):
        """Manages a lightweight Windows notification-area icon on a background message thread."""

        _class_counter = 0

        def __init__(
            self,
            tooltip: str,
            icon_path: Path | None,
            on_restore: Callable[[], None],
            on_quit: Callable[[], None],
            on_device_change: Callable[[], None] | None = None,
            on_power_resume: Callable[[], None] | None = None,
        ) -> None:
            self._tooltip = tooltip[:127]
            self._icon_path = icon_path
            self._on_restore = on_restore
            self._on_quit = on_quit
            self._on_device_change = on_device_change
            self._on_power_resume = on_power_resume

            self._hwnd: int | None = None
            self._hicon: int | None = None
            self._hdevnotify: int | None = None
            self._owns_icon = False
            self._visible = False
            self._ready = threading.Event()
            self._wndproc_ref = WNDPROC(self._wndproc)

            self._thread = threading.Thread(target=self._message_loop, daemon=True)
            self._thread.start()
            self._ready.wait(timeout=2.0)

        @property
        def is_supported(self) -> bool:
            return True

        def _load_icon(self) -> int:
            if self._icon_path is not None and self._icon_path.is_file():
                hicon = user32.LoadImageW(
                    None,
                    str(self._icon_path),
                    IMAGE_ICON,
                    0,
                    0,
                    LR_LOADFROMFILE | LR_DEFAULTSIZE,
                )
                if hicon:
                    self._owns_icon = True
                    return hicon
            self._owns_icon = False
            return user32.LoadIconW(None, ctypes.cast(IDI_APPLICATION, wintypes.LPCWSTR))

        def _make_nid(self) -> NOTIFYICONDATAW:
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = self._hwnd
            nid.uID = 1
            nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            nid.uCallbackMessage = WM_TRAYICON
            nid.hIcon = self._hicon
            nid.szTip = self._tooltip
            return nid

        def _message_loop(self) -> None:
            Win32TrayIcon._class_counter += 1
            class_name = f"He2MidiTrayWnd_{Win32TrayIcon._class_counter}"
            hinst = kernel32.GetModuleHandleW(None)

            wc = WNDCLASSW()
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = hinst
            wc.lpszClassName = class_name
            user32.RegisterClassW(ctypes.byref(wc))

            self._hicon = self._load_icon()
            self._hwnd = user32.CreateWindowExW(
                0, class_name, "he2midi_tray", 0,
                0, 0, 0, 0,
                None, None, hinst, None,
            )
            if self._hwnd:
                try:
                    dbi = DEV_BROADCAST_DEVICEINTERFACE_W()
                    dbi.dbcc_size = ctypes.sizeof(DEV_BROADCAST_DEVICEINTERFACE_W)
                    dbi.dbcc_devicetype = DBT_DEVTYP_DEVICEINTERFACE
                    dbi.dbcc_classguid = _GUID_DEVINTERFACE_HID
                    self._hdevnotify = user32.RegisterDeviceNotificationW(
                        self._hwnd,
                        ctypes.byref(dbi),
                        DEVICE_NOTIFY_WINDOW_HANDLE,
                    )
                except Exception:
                    self._hdevnotify = None
            self._ready.set()

            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))

            if self._hdevnotify:
                try:
                    user32.UnregisterDeviceNotification(self._hdevnotify)
                except Exception:
                    pass
                self._hdevnotify = None
            if self._owns_icon and self._hicon:
                user32.DestroyIcon(self._hicon)
                self._hicon = None

        def _show_context_menu(self, hwnd: int) -> None:
            hmenu = user32.CreatePopupMenu()
            try:
                user32.AppendMenuW(hmenu, MF_STRING, _CMD_SHOW, "Show he2midi")
                user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
                user32.AppendMenuW(hmenu, MF_STRING, _CMD_QUIT, "Quit")

                pt = wintypes.POINT()
                user32.GetCursorPos(ctypes.byref(pt))
                user32.SetForegroundWindow(hwnd)
                user32.TrackPopupMenu(
                    hmenu,
                    TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RIGHTBUTTON,
                    pt.x,
                    pt.y,
                    0,
                    hwnd,
                    None,
                )
                user32.PostMessageW(hwnd, WM_NULL, 0, 0)
            finally:
                user32.DestroyMenu(hmenu)

        def _wndproc(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            if msg == _WM_SHOW_ICON:
                if not self._visible and self._hwnd:
                    nid = self._make_nid()
                    if shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
                        self._visible = True
                return 0
            if msg == _WM_HIDE_ICON:
                if self._visible and self._hwnd:
                    nid = self._make_nid()
                    shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
                    self._visible = False
                return 0
            if msg == WM_TRAYICON:
                event = lparam & 0xFFFF
                if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self._on_restore()
                elif event == WM_RBUTTONUP:
                    self._show_context_menu(hwnd)
                return 0
            if msg == WM_COMMAND:
                cmd = wparam & 0xFFFF
                if cmd == _CMD_SHOW:
                    self._on_restore()
                elif cmd == _CMD_QUIT:
                    self._on_quit()
                return 0
            sys_event = classify_win32_system_event(msg, wparam)
            if sys_event == "device_change":
                if self._on_device_change is not None:
                    try:
                        self._on_device_change()
                    except Exception:
                        pass
                return 1
            if sys_event == "power_resume":
                if self._on_power_resume is not None:
                    try:
                        self._on_power_resume()
                    except Exception:
                        pass
                return 1
            if msg == WM_CLOSE:
                if self._visible and self._hwnd:
                    nid = self._make_nid()
                    shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
                    self._visible = False
                if self._hdevnotify:
                    try:
                        user32.UnregisterDeviceNotification(self._hdevnotify)
                    except Exception:
                        pass
                    self._hdevnotify = None
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

        def show(self) -> None:
            if self._hwnd:
                user32.PostMessageW(self._hwnd, _WM_SHOW_ICON, 0, 0)

        def hide(self) -> None:
            if self._hwnd:
                user32.PostMessageW(self._hwnd, _WM_HIDE_ICON, 0, 0)

        def stop(self) -> None:
            if self._hwnd:
                user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
                self._thread.join(timeout=1.0)
                self._hwnd = None


def create_tray_icon(
    tooltip: str,
    icon_path: Path | None,
    on_restore: Callable[[], None],
    on_quit: Callable[[], None],
    on_device_change: Callable[[], None] | None = None,
    on_power_resume: Callable[[], None] | None = None,
) -> TrayController:
    """Create a platform-appropriate system tray controller."""
    if sys.platform == "win32":
        return Win32TrayIcon(
            tooltip=tooltip,
            icon_path=icon_path,
            on_restore=on_restore,
            on_quit=on_quit,
            on_device_change=on_device_change,
            on_power_resume=on_power_resume,
        )
    return NullTrayController()
