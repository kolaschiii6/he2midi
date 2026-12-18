"""Concise CustomTkinter desktop GUI for he2midi (System / Dark / Light themes)."""

from __future__ import annotations

import ctypes
from pathlib import Path
import queue
import sys
import threading
import tkinter as tk
from tkinter import messagebox
from typing import Callable
import webbrowser

import customtkinter as ctk

from .. import __version__
from ..core.config import PRESETS, AppConfig
from ..core.diagnostics import (
    DiagnosticBanner,
    format_device_key_summary,
    format_tier_badge,
    format_travel_readout,
)
from ..core.engine import SMART_BIND_AUTO_LOCK_DELTA, MidiEngine
from ..core.inputs.base import DeviceStatus
from .tray import create_tray_icon

_CURVE_LABELS = {
    "linear": "Linear",
    "exp": "Exp",
    "log": "Log",
    "s_curve": "S-Curve",
}
_LABEL_TO_CURVE = {v: k for k, v in _CURVE_LABELS.items()}

_THEME_LABELS = {"system": "System", "dark": "Dark", "light": "Light"}
_LABEL_TO_THEME = {v: k for k, v in _THEME_LABELS.items()}

_MODE_LABELS = {"continuous": "Continuous", "latch": "Latch"}
_LABEL_TO_MODE = {v: k for k, v in _MODE_LABELS.items()}

_LOOPMIDI_URL = "https://www.tobias-erichsen.de/software/loopmidi.html"

# Clean dual-mode palette: (light_mode, dark_mode)
_BG_APP = ("#F4F5F7", "#0C0C0C")
_BG_CARD = ("#FFFFFF", "#161616")
_BORDER_CARD = ("#E2E5EB", "#262626")
_TEXT_MUTED = ("#5A6270", "#9A9A9A")
_ACCENT = "#FDECE2"
_ACCENT_HOVER = "#F2D4C3"
_ACCENT_TEXT = "#18181B"
_MENU_FG = ("#EFEFF2", "#222222")
_MENU_BTN = ("#E2E4E9", "#303030")
_MENU_BTN_HOVER = ("#D5D8DF", "#3D3D3D")
_MENU_TEXT = ("#18181B", "#F2F2F2")
_SEG_TRACK = ("#E5E7EB", "#202020")
_SEG_HOVER = ("#D5D9E0", "#2E2E2E")
_SEG_TEXT_UNSEL = ("#374151", "#D4D4D4")
_BTN_SECONDARY_FG = ("#DCDEE3", "#262626")
_BTN_SECONDARY_HOVER = ("#CFD2D9", "#343434")
_BTN_SECONDARY_TEXT = ("#18181B", "#F0F0F0")
_BTN_OUTLINE_HOVER = ("#E4E6EB", "#222222")
_METER_TRACK = ("#E2E5EB", "#2A2A2A")
_SWITCH_TRACK = ("#C8CCD4", "#333333")
_SWITCH_KNOB = ("#525252", "#E5E5E5")
_SWITCH_KNOB_HOVER = ("#3A3A3A", "#FFFFFF")
_ENTRY_FG = ("#F9F9FA", "#1F1F1F")
_ENTRY_BORDER = ("#D0D4DC", "#363636")
_ENTRY_TEXT = ("#18181B", "#F2F2F2")

_BADGE_BG = ("#ECEFF4", "#242424")
_BADGE_TEXT = ("#374151", "#D4D4D4")
_BADGE_WARN_BG = ("#FEF3C7", "#332610")
_BADGE_WARN_TEXT = ("#92400E", "#FCD34D")
_BADGE_ERR_BG = ("#FEE2E2", "#351A1C")
_BADGE_ERR_TEXT = ("#991B1B", "#FCA5A5")

_BANNER_COLORS: dict[str, tuple[tuple[str, str], tuple[str, str]]] = {
    "info": (("#EFF6FF", "#162436"), ("#1E40AF", "#93C5FD")),
    "warning": (("#FEF3C7", "#2B2210"), ("#92400E", "#FCD34D")),
    "error": (("#FEE2E2", "#2F1618"), ("#991B1B", "#FCA5A5")),
}

_BIND_KEY_TIP = (
    "Tip: Reading analog HID does not block OS typing — consider Right Ctrl, "
    "Menu, F13–F24, or unbinding the key in your keyboard software."
)


def _find_icon_path() -> Path | None:
    """Locate platform-appropriate app icon (.ico on Windows, .png/.ico elsewhere)."""
    filenames = ("icon.ico",) if sys.platform == "win32" else ("icon.png", "icon.ico")
    roots: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass) / "assets")
    roots.append(Path(__file__).resolve().parents[2] / "assets")
    roots.append(Path.cwd() / "assets")
    for filename in filenames:
        for root in roots:
            candidate = root / filename
            if candidate.is_file():
                return candidate
    return None


def _apply_window_icon(window: tk.Misc, *, is_closed=lambda: False) -> tk.PhotoImage | None:
    """Apply the custom he2midi app icon to a CTk or CTkToplevel window."""
    icon_path = _find_icon_path()
    if icon_path is None:
        return None
    icon_str = str(icon_path)

    if sys.platform == "win32" and icon_path.suffix.lower() == ".ico":
        def _set_win() -> None:
            if is_closed():
                return
            try:
                if window.winfo_exists():
                    window.iconbitmap(icon_str)
            except Exception:
                pass

        _set_win()
        # Re-apply after CTk / CTkToplevel's delayed default icon hook (~200ms) on Windows
        try:
            window.after(250, _set_win)
        except Exception:
            pass
        return None

    if icon_path.suffix.lower() == ".png":
        try:
            photo = tk.PhotoImage(file=icon_str)
            window.iconphoto(True, photo)
            return photo
        except Exception:
            return None

    return None


class _SegmentedControl(ctk.CTkFrame):
    """Artifact-free segmented control (avoids CTkSegmentedButton's 1px HiDPI edge line)."""

    def __init__(
        self,
        master: ctk.CTkBaseClass,
        values: list[str],
        command=None,
        height: int = 28,
        width: int = 0,
        min_segment_width: int = 0,
        font: ctk.CTkFont | None = None,
    ) -> None:
        super().__init__(
            master,
            fg_color=_SEG_TRACK,
            corner_radius=4,
            border_width=0,
            height=height,
            width=width,
        )
        self._command = command
        self._values = list(values)
        self._current = ""
        self._buttons: dict[str, ctk.CTkButton] = {}
        inner_h = max(20, height - 4)

        for idx, val in enumerate(self._values):
            self.grid_columnconfigure(idx, weight=1, uniform="seg", minsize=min_segment_width)
            btn = ctk.CTkButton(
                self,
                text=val,
                height=inner_h,
                width=max(0, min_segment_width - 2),
                corner_radius=3,
                border_width=0,
                anchor="center",
                font=font or ctk.CTkFont(size=12),
                fg_color="transparent",
                hover_color=_SEG_HOVER,
                text_color=_SEG_TEXT_UNSEL,
                command=lambda v=val: self._on_click(v),
            )
            pad_l = 2 if idx == 0 else 1
            pad_r = 2 if idx == len(self._values) - 1 else 1
            btn.grid(row=0, column=idx, sticky="nsew", padx=(pad_l, pad_r), pady=2)
            self._buttons[val] = btn

    def _on_click(self, value: str) -> None:
        if value == self._current:
            return
        self.set(value)
        if self._command:
            self._command(value)

    def set(self, value: str) -> None:
        if value not in self._buttons:
            return
        self._current = value
        for val, btn in self._buttons.items():
            if val == value:
                btn.configure(fg_color=_ACCENT, hover_color=_ACCENT_HOVER, text_color=_ACCENT_TEXT)
            else:
                btn.configure(fg_color="transparent", hover_color=_SEG_HOVER, text_color=_SEG_TEXT_UNSEL)

    def get(self) -> str:
        return self._current


class _BindKeyDialog(ctk.CTkToplevel):
    """Modal Smart Bind dialog that swallows all Tk keystrokes and locks on delta >= 0.35."""

    def __init__(
        self,
        parent: "He2MidiApp",
        engine: MidiEngine,
        on_finished,
    ) -> None:
        super().__init__(parent)
        self._parent = parent
        self._engine = engine
        self._on_finished = on_finished
        self._closed = False
        self._after_id: str | None = None
        self._icon_photo: tk.PhotoImage | None = None

        self.title("Bind Analog Key")
        self.geometry("430x220")
        self.resizable(False, False)
        self.configure(fg_color=_BG_APP)
        self.transient(parent)
        self._icon_photo = _apply_window_icon(self, is_closed=lambda: self._closed)

        self.grid_columnconfigure(0, weight=1)
        card = ctk.CTkFrame(
            self,
            fg_color=_BG_CARD,
            border_width=1,
            border_color=_BORDER_CARD,
            corner_radius=6,
        )
        card.grid(row=0, column=0, sticky="nsew", padx=16, pady=16)
        card.grid_columnconfigure(0, weight=1)

        ctk.CTkLabel(
            card,
            text="Press any Hall Effect key or analog axis",
            font=ctk.CTkFont(size=14, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=14, pady=(14, 4))

        self._preview_label = ctk.CTkLabel(
            card,
            text="Listening... press firmly (locks automatically at 35% travel).",
            font=ctk.CTkFont(size=12),
            text_color=_TEXT_MUTED,
            anchor="w",
        )
        self._preview_label.grid(row=1, column=0, sticky="ew", padx=14, pady=(0, 8))

        self._progress = ctk.CTkProgressBar(
            card,
            height=8,
            corner_radius=3,
            fg_color=_METER_TRACK,
            progress_color=_ACCENT,
        )
        self._progress.set(0.0)
        self._progress.grid(row=2, column=0, sticky="ew", padx=14, pady=(0, 10))

        ctk.CTkLabel(
            card,
            text=_BIND_KEY_TIP,
            font=ctk.CTkFont(size=11),
            text_color=_TEXT_MUTED,
            wraplength=370,
            justify="left",
            anchor="w",
        ).grid(row=3, column=0, sticky="ew", padx=14, pady=(0, 10))

        cancel_btn = ctk.CTkButton(
            card,
            text="Cancel",
            width=88,
            height=28,
            corner_radius=4,
            font=ctk.CTkFont(size=12),
            fg_color=_BTN_SECONDARY_FG,
            hover_color=_BTN_SECONDARY_HOVER,
            text_color=_BTN_SECONDARY_TEXT,
            command=self._on_cancel,
        )
        # Prevent Space/Enter from triggering Cancel while binding those keys
        try:
            cancel_btn.configure(takefocus=False)
        except Exception:
            pass
        cancel_btn.grid(row=4, column=0, sticky="e", padx=14, pady=(0, 12))

        # Swallow all Tk keypresses so bound keys (Space, Enter, Tab, Esc, letters) cannot leak
        self.bind("<KeyPress>", self._swallow_key)
        self.bind("<KeyRelease>", self._swallow_key)
        self.protocol("WM_DELETE_WINDOW", self._on_cancel)

        self.update_idletasks()
        try:
            px = parent.winfo_rootx() + max(0, (parent.winfo_width() - self.winfo_width()) // 2)
            py = parent.winfo_rooty() + max(0, (parent.winfo_height() - self.winfo_height()) // 2)
            self.geometry(f"+{px}+{py}")
        except Exception:
            pass

        self.grab_set()
        self.focus_force()

        if not self._engine.begin_learn_capture(auto_lock_delta=SMART_BIND_AUTO_LOCK_DELTA):
            self._finish(False, "No Hall Effect HID or Gamepad devices detected.")
            return

        self._after_id = self.after(30, self._poll_bind)

    @staticmethod
    def _swallow_key(_event: tk.Event) -> str:
        return "break"

    def _poll_bind(self) -> None:
        if self._closed:
            return

        if self._engine.is_learn_locked():
            ok, msg = self._engine.finish_learn_capture()
            self._finish(ok, msg)
            return

        preview = self._engine.get_learn_preview()
        if preview is not None:
            dev_name, key_label, delta = preview
            pct = int(round(min(1.0, delta) * 100))
            prefix = f"{dev_name} · " if dev_name else ""
            self._preview_label.configure(text=f"Detecting: {prefix}{key_label} ({pct}%)")
            self._progress.set(min(1.0, delta / SMART_BIND_AUTO_LOCK_DELTA))
        else:
            self._progress.set(0.0)

        self._after_id = self.after(30, self._poll_bind)

    def _on_cancel(self) -> None:
        if self._closed:
            return
        self._engine.cancel_learn_capture()
        self._finish(False, "Key binding cancelled.")

    def _finish(self, ok: bool, msg: str) -> None:
        if self._closed:
            return
        self._closed = True
        if self._after_id is not None:
            try:
                self.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        try:
            self.grab_release()
        except Exception:
            pass
        try:
            self.destroy()
        except Exception:
            pass
        self._on_finished(ok, msg)


class He2MidiApp(ctk.CTk):
    """Single-window desktop UI wrapping MidiEngine."""

    def __init__(self, reset_config: bool = False, no_wooting_sdk: bool = False) -> None:
        if reset_config:
            AppConfig.delete()

        self.cfg, self._config_existed = AppConfig.load()
        if no_wooting_sdk:
            self.cfg.backends.enable_wooting_sdk = False
        ctk.set_appearance_mode(self.cfg.ui.theme)
        ctk.set_default_color_theme("blue")

        # Set Windows AppUserModelID so the taskbar uses our custom icon.ico
        if sys.platform == "win32":
            try:
                ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("he2midi.app")
            except Exception:
                pass

        super().__init__()
        self.title(f"he2midi v{__version__}")
        self.geometry("560x690")
        self.minsize(520, 640)
        self.configure(fg_color=_BG_APP)
        self._closing = False
        self._icon_photo: tk.PhotoImage | None = None
        self._last_device_ui_key: tuple | None = None
        self._active_banner: DiagnosticBanner | None = None
        self._bind_dialog: _BindKeyDialog | None = None

        self._apply_window_icon()

        self.engine = MidiEngine(self.cfg)
        self._busy = False
        self._syncing_ui = False
        self._in_tray = False
        self._ui_queue: queue.SimpleQueue[Callable[[], None]] = queue.SimpleQueue()
        self._poll_after_id: str | None = None
        self._save_debounce_after_id: str | None = None
        self._tray = create_tray_icon(
            tooltip=f"he2midi v{__version__} — Running in background",
            icon_path=_find_icon_path(),
            on_restore=lambda: self._enqueue_ui(self._restore_from_tray),
            on_quit=lambda: self._enqueue_ui(self._on_close),
            on_device_change=self._on_system_device_change,
            on_power_resume=self._on_system_power_resume,
        )

        self._build_ui()
        self._sync_ui_from_config()
        self._init_hardware()

        self.bind("<Unmap>", self._on_unmap)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._schedule_poll(33)

    def _enqueue_ui(self, callback: Callable[[], None]) -> None:
        """Thread-safely queue a UI callback to execute on the main Tk thread."""
        if not self._closing:
            self._ui_queue.put(callback)

    def _drain_ui_queue(self) -> None:
        """Drain queued callbacks on the main Tk thread."""
        while not self._closing:
            try:
                cb = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            cb()

    def _schedule_poll(self, delay_ms: int) -> None:
        if self._closing:
            return
        if self._poll_after_id is not None:
            try:
                self.after_cancel(self._poll_after_id)
            except Exception:
                pass
        self._poll_after_id = self.after(delay_ms, self._poll_snapshot)

    def _schedule_debounced_save(self, delay_ms: int = 250) -> None:
        if self._closing:
            return
        if self._save_debounce_after_id is not None:
            try:
                self.after_cancel(self._save_debounce_after_id)
            except Exception:
                pass
        self._save_debounce_after_id = self.after(delay_ms, self._flush_debounced_save)

    def _cancel_debounced_save(self) -> None:
        if self._save_debounce_after_id is not None:
            try:
                self.after_cancel(self._save_debounce_after_id)
            except Exception:
                pass
            self._save_debounce_after_id = None

    def _flush_debounced_save(self) -> None:
        self._save_debounce_after_id = None
        if self._closing:
            return
        try:
            self.cfg.save()
        except OSError:
            pass

    def _apply_window_icon(self) -> None:
        photo = _apply_window_icon(self, is_closed=lambda: self._closing)
        if photo is not None:
            self._icon_photo = photo

    # ------------------------------------------------------------------ UI Build
    def _build_ui(self) -> None:
        self.grid_columnconfigure(0, weight=1)

        # Header
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=18, pady=(14, 8))
        header.grid_columnconfigure(0, weight=1)

        title_box = ctk.CTkFrame(header, fg_color="transparent")
        title_box.grid(row=0, column=0, sticky="w")
        ctk.CTkLabel(
            title_box,
            text="he2midi",
            font=ctk.CTkFont(size=20, weight="bold"),
        ).pack(side="left")
        ctk.CTkLabel(
            title_box,
            text=f"v{__version__}  ·  Hall Effect → MIDI CC",
            font=ctk.CTkFont(size=12),
            text_color=_TEXT_MUTED,
        ).pack(side="left", padx=(8, 0), pady=(3, 0))

        self.theme_seg = _SegmentedControl(
            header,
            values=["System", "Dark", "Light"],
            command=self._on_theme_change,
            min_segment_width=64,
            height=28,
            font=ctk.CTkFont(size=12),
        )
        self.theme_seg.grid(row=0, column=1, sticky="e")

        # Card 1: Connection & Live Monitor
        conn_card = self._make_card(row=1)
        conn_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            conn_card,
            text="MIDI Output",
            font=ctk.CTkFont(size=12, weight="bold"),
        ).grid(row=0, column=0, sticky="w", padx=(14, 8), pady=(12, 6))

        self.midi_port_var = tk.StringVar(value="")
        self.midi_port_menu = ctk.CTkOptionMenu(
            conn_card,
            variable=self.midi_port_var,
            values=["No MIDI ports"],
            command=self._on_midi_port_selected,
            height=28,
            corner_radius=4,
            fg_color=_MENU_FG,
            button_color=_MENU_BTN,
            button_hover_color=_MENU_BTN_HOVER,
            text_color=_MENU_TEXT,
            font=ctk.CTkFont(size=12),
        )
        self.midi_port_menu.grid(row=0, column=1, sticky="ew", padx=(0, 8), pady=(12, 6))

        ctk.CTkButton(
            conn_card,
            text="Refresh",
            width=72,
            height=28,
            corner_radius=4,
            font=ctk.CTkFont(size=12),
            fg_color=_BTN_SECONDARY_FG,
            hover_color=_BTN_SECONDARY_HOVER,
            text_color=_BTN_SECONDARY_TEXT,
            command=self._refresh_midi_ports,
        ).grid(row=0, column=2, sticky="e", padx=(0, 14), pady=(12, 6))

        # Optional loopMIDI helper banner (only shown when no loopMIDI port found)
        self.loopmidi_banner = ctk.CTkFrame(
            conn_card,
            fg_color=("#FEF3C7", "#2B2210"),
            corner_radius=4,
        )
        self.loopmidi_banner.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(
            self.loopmidi_banner,
            text="No virtual MIDI port found. Install & open loopMIDI, then click Refresh.",
            font=ctk.CTkFont(size=11),
            text_color=("#92400E", "#FCD34D"),
        ).grid(row=0, column=0, sticky="w", padx=(10, 6), pady=5)
        ctk.CTkButton(
            self.loopmidi_banner,
            text="Get loopMIDI",
            width=84,
            height=22,
            corner_radius=3,
            fg_color=_ACCENT,
            hover_color=_ACCENT_HOVER,
            text_color=_ACCENT_TEXT,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=lambda: webbrowser.open(_LOOPMIDI_URL),
        ).grid(row=0, column=1, sticky="e", padx=(0, 8), pady=4)

        # Device & status bar (shows device name + key label, protocol/tier badge, Reconnect)
        device_bar = ctk.CTkFrame(conn_card, fg_color="transparent")
        device_bar.grid(row=2, column=0, columnspan=3, sticky="ew", padx=14, pady=(4, 6))
        device_bar.grid_columnconfigure(0, weight=1)

        self.input_info_label = ctk.CTkLabel(
            device_bar,
            text="Input: detecting...",
            font=ctk.CTkFont(size=12, weight="bold"),
            anchor="w",
        )
        self.input_info_label.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        self.tier_badge_label = ctk.CTkLabel(
            device_bar,
            text="Scanning...",
            font=ctk.CTkFont(size=10, weight="bold"),
            fg_color=_BADGE_BG,
            text_color=_BADGE_TEXT,
            corner_radius=4,
            padx=8,
            pady=2,
        )
        self.tier_badge_label.grid(row=0, column=1, sticky="e", padx=(0, 6))

        self.reconnect_btn = ctk.CTkButton(
            device_bar,
            text="Reconnect",
            width=74,
            height=24,
            corner_radius=4,
            font=ctk.CTkFont(size=11),
            fg_color=_BTN_SECONDARY_FG,
            hover_color=_BTN_SECONDARY_HOVER,
            text_color=_BTN_SECONDARY_TEXT,
            command=self._on_reconnect_inputs,
        )
        self.reconnect_btn.grid(row=0, column=2, sticky="e")

        # Actionable diagnostic banner (BUSY_IN_USE, NEEDS_VENDOR_SOFTWARE, POLLING_STOCK_WARNING, UNSUPPORTED_HARDWARE)
        self.diagnostic_banner = ctk.CTkFrame(
            conn_card,
            fg_color=_BANNER_COLORS["warning"][0],
            corner_radius=4,
        )
        self.diagnostic_banner.grid_columnconfigure(0, weight=1)
        self.diagnostic_banner_label = ctk.CTkLabel(
            self.diagnostic_banner,
            text="",
            font=ctk.CTkFont(size=11),
            text_color=_BANNER_COLORS["warning"][1],
            wraplength=390,
            justify="left",
            anchor="w",
        )
        self.diagnostic_banner_label.grid(row=0, column=0, sticky="ew", padx=(10, 8), pady=6)
        self.diagnostic_banner_btn = ctk.CTkButton(
            self.diagnostic_banner,
            text="Reconnect",
            width=96,
            height=24,
            corner_radius=3,
            fg_color=_ACCENT,
            hover_color=_ACCENT_HOVER,
            text_color=_ACCENT_TEXT,
            font=ctk.CTkFont(size=11, weight="bold"),
            command=self._on_diagnostic_action,
        )

        # Primary actions: Bind Key (instant smart bind) | Send MIDI Learn Sweep | Calibrate Range (optional)
        actions = ctk.CTkFrame(conn_card, fg_color="transparent")
        actions.grid(row=4, column=0, columnspan=3, sticky="ew", padx=14, pady=(2, 10))
        actions.grid_columnconfigure(0, weight=3)
        actions.grid_columnconfigure(1, weight=3)
        actions.grid_columnconfigure(2, weight=2)

        self.bind_btn = ctk.CTkButton(
            actions,
            text="Bind Key",
            height=34,
            corner_radius=4,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=_ACCENT,
            hover_color=_ACCENT_HOVER,
            text_color=_ACCENT_TEXT,
            command=self._on_bind_key,
        )
        self.bind_btn.grid(row=0, column=0, sticky="ew", padx=(0, 6))

        self.learn_btn = ctk.CTkButton(
            actions,
            text="Send MIDI Learn Sweep",
            height=34,
            corner_radius=4,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=_BTN_SECONDARY_FG,
            hover_color=_BTN_SECONDARY_HOVER,
            text_color=_BTN_SECONDARY_TEXT,
            command=self._on_learn_sweep,
        )
        self.learn_btn.grid(row=0, column=1, sticky="ew", padx=(3, 3))

        self.calibrate_btn = ctk.CTkButton(
            actions,
            text="Calibrate Range",
            height=34,
            corner_radius=4,
            font=ctk.CTkFont(size=11),
            fg_color="transparent",
            border_width=1,
            border_color=_BORDER_CARD,
            text_color=_TEXT_MUTED,
            hover_color=_BTN_OUTLINE_HOVER,
            command=self._on_calibrate_range,
        )
        self.calibrate_btn.grid(row=0, column=2, sticky="ew", padx=(6, 0))

        # Live meters
        meter_frame = ctk.CTkFrame(conn_card, fg_color="transparent")
        meter_frame.grid(row=5, column=0, columnspan=3, sticky="ew", padx=14, pady=(0, 12))
        meter_frame.grid_columnconfigure(0, weight=1)

        trv_head = ctk.CTkFrame(meter_frame, fg_color="transparent")
        trv_head.grid(row=0, column=0, sticky="ew")
        trv_head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(trv_head, text="Switch Travel", font=ctk.CTkFont(size=11), text_color=_TEXT_MUTED).grid(
            row=0, column=0, sticky="w"
        )
        self.travel_val_label = ctk.CTkLabel(trv_head, text="0%", font=ctk.CTkFont(size=11, weight="bold"))
        self.travel_val_label.grid(row=0, column=1, sticky="e")

        self.travel_bar = ctk.CTkProgressBar(
            meter_frame,
            height=8,
            corner_radius=3,
            fg_color=_METER_TRACK,
            progress_color=_ACCENT,
        )
        self.travel_bar.set(0.0)
        self.travel_bar.grid(row=1, column=0, sticky="ew", pady=(2, 8))

        cc_head = ctk.CTkFrame(meter_frame, fg_color="transparent")
        cc_head.grid(row=2, column=0, sticky="ew")
        cc_head.grid_columnconfigure(0, weight=1)
        self.cc_title_label = ctk.CTkLabel(
            cc_head, text="MIDI CC #11 (Ch 1)", font=ctk.CTkFont(size=11), text_color=_TEXT_MUTED
        )
        self.cc_title_label.grid(row=0, column=0, sticky="w")
        self.cc_val_label = ctk.CTkLabel(cc_head, text="0", font=ctk.CTkFont(size=11, weight="bold"))
        self.cc_val_label.grid(row=0, column=1, sticky="e")

        self.cc_bar = ctk.CTkProgressBar(
            meter_frame,
            height=8,
            corner_radius=3,
            fg_color=_METER_TRACK,
            progress_color=_ACCENT,
        )
        self.cc_bar.set(0.0)
        self.cc_bar.grid(row=3, column=0, sticky="ew", pady=(2, 0))

        # Card 2: MIDI & Preset
        midi_card = self._make_card(row=2)
        midi_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            midi_card, text="Preset", font=ctk.CTkFont(size=12, weight="bold")
        ).grid(row=0, column=0, sticky="w", padx=(14, 10), pady=(12, 8))

        self.preset_var = tk.StringVar(value="Custom")
        self.preset_menu = ctk.CTkOptionMenu(
            midi_card,
            variable=self.preset_var,
            values=["Custom", *PRESETS.keys()],
            command=self._on_preset_selected,
            height=28,
            corner_radius=4,
            fg_color=_MENU_FG,
            button_color=_MENU_BTN,
            button_hover_color=_MENU_BTN_HOVER,
            text_color=_MENU_TEXT,
            font=ctk.CTkFont(size=12),
        )
        self.preset_menu.grid(row=0, column=1, sticky="ew", padx=(0, 14), pady=(12, 8))

        midi_row = ctk.CTkFrame(midi_card, fg_color="transparent")
        midi_row.grid(row=1, column=0, columnspan=2, sticky="ew", padx=14, pady=(0, 12))
        midi_row.grid_columnconfigure(4, weight=1)

        ctk.CTkLabel(midi_row, text="Ch", font=ctk.CTkFont(size=12), text_color=_TEXT_MUTED).grid(
            row=0, column=0, sticky="w", padx=(0, 6)
        )
        self.channel_var = tk.StringVar(value="1")
        self.channel_menu = ctk.CTkOptionMenu(
            midi_row,
            variable=self.channel_var,
            values=[str(i) for i in range(1, 17)],
            command=self._on_channel_change,
            width=66,
            height=28,
            corner_radius=4,
            fg_color=_MENU_FG,
            button_color=_MENU_BTN,
            button_hover_color=_MENU_BTN_HOVER,
            text_color=_MENU_TEXT,
            font=ctk.CTkFont(size=12),
        )
        self.channel_menu.grid(row=0, column=1, sticky="w", padx=(0, 14))

        ctk.CTkLabel(midi_row, text="CC #", font=ctk.CTkFont(size=12), text_color=_TEXT_MUTED).grid(
            row=0, column=2, sticky="w", padx=(0, 6)
        )
        self.cc_var = tk.StringVar(value="11")
        self.cc_entry = ctk.CTkEntry(
            midi_row,
            textvariable=self.cc_var,
            width=60,
            height=28,
            corner_radius=4,
            fg_color=_ENTRY_FG,
            border_color=_ENTRY_BORDER,
            text_color=_ENTRY_TEXT,
            font=ctk.CTkFont(size=12),
        )
        self.cc_entry.grid(row=0, column=3, sticky="w", padx=(0, 12))
        self.cc_entry.bind("<FocusOut>", lambda _e: self._on_cc_commit())
        self.cc_entry.bind("<Return>", lambda _e: self._on_cc_commit())

        self.mode_seg = _SegmentedControl(
            midi_row,
            values=["Continuous", "Latch"],
            command=self._on_mode_change,
            height=28,
            min_segment_width=94,
            font=ctk.CTkFont(size=12),
        )
        self.mode_seg.grid(row=0, column=4, sticky="e")

        # Card 3: Response & Feel
        dsp_card = self._make_card(row=3)
        dsp_card.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            dsp_card, text="Curve", font=ctk.CTkFont(size=12, weight="bold")
        ).grid(row=0, column=0, sticky="w", padx=(14, 10), pady=(12, 8))

        self.curve_seg = _SegmentedControl(
            dsp_card,
            values=["Linear", "Exp", "Log", "S-Curve"],
            command=self._on_curve_change,
            height=28,
            font=ctk.CTkFont(size=12),
        )
        self.curve_seg.grid(row=0, column=1, columnspan=2, sticky="ew", padx=(0, 14), pady=(12, 8))

        # Smoothing slider
        ctk.CTkLabel(
            dsp_card, text="Smoothing", font=ctk.CTkFont(size=12), text_color=_TEXT_MUTED
        ).grid(row=1, column=0, sticky="w", padx=(14, 10), pady=4)
        self.smooth_slider = ctk.CTkSlider(
            dsp_card,
            from_=0,
            to=30,
            number_of_steps=30,
            fg_color=_METER_TRACK,
            progress_color=_ACCENT,
            button_color=_ACCENT,
            button_hover_color=_ACCENT_HOVER,
            command=self._on_smooth_change,
        )
        self.smooth_slider.grid(row=1, column=1, sticky="ew", padx=(0, 8), pady=4)
        self.smooth_val_label = ctk.CTkLabel(dsp_card, text="8 ms", width=48, anchor="e", font=ctk.CTkFont(size=12))
        self.smooth_val_label.grid(row=1, column=2, sticky="e", padx=(0, 14), pady=4)

        # Deadzone slider
        ctk.CTkLabel(
            dsp_card, text="Deadzone", font=ctk.CTkFont(size=12), text_color=_TEXT_MUTED
        ).grid(row=2, column=0, sticky="w", padx=(14, 10), pady=4)
        self.dz_slider = ctk.CTkSlider(
            dsp_card,
            from_=0,
            to=20,
            number_of_steps=20,
            fg_color=_METER_TRACK,
            progress_color=_ACCENT,
            button_color=_ACCENT,
            button_hover_color=_ACCENT_HOVER,
            command=self._on_deadzone_change,
        )
        self.dz_slider.grid(row=2, column=1, sticky="ew", padx=(0, 8), pady=4)
        self.dz_val_label = ctk.CTkLabel(dsp_card, text="5%", width=48, anchor="e", font=ctk.CTkFont(size=12))
        self.dz_val_label.grid(row=2, column=2, sticky="e", padx=(0, 14), pady=4)

        # Toggles row: Invert + Auto-Gate + Gate CC
        toggles = ctk.CTkFrame(dsp_card, fg_color="transparent")
        toggles.grid(row=3, column=0, columnspan=3, sticky="ew", padx=14, pady=(8, 12))
        toggles.grid_columnconfigure(2, weight=1)

        self.invert_var = tk.BooleanVar(value=False)
        self.invert_switch = ctk.CTkSwitch(
            toggles,
            text="Invert",
            variable=self.invert_var,
            fg_color=_SWITCH_TRACK,
            progress_color=_ACCENT,
            button_color=_SWITCH_KNOB,
            button_hover_color=_SWITCH_KNOB_HOVER,
            command=self._on_invert_toggle,
            font=ctk.CTkFont(size=12),
        )
        self.invert_switch.grid(row=0, column=0, sticky="w", padx=(0, 20))

        self.gate_var = tk.BooleanVar(value=False)
        self.gate_switch = ctk.CTkSwitch(
            toggles,
            text="Auto-Gate CC",
            variable=self.gate_var,
            fg_color=_SWITCH_TRACK,
            progress_color=_ACCENT,
            button_color=_SWITCH_KNOB,
            button_hover_color=_SWITCH_KNOB_HOVER,
            command=self._on_gate_toggle,
            font=ctk.CTkFont(size=12),
        )
        self.gate_switch.grid(row=0, column=1, sticky="w")

        gate_cc_box = ctk.CTkFrame(toggles, fg_color="transparent")
        gate_cc_box.grid(row=0, column=2, sticky="e")
        ctk.CTkLabel(gate_cc_box, text="Gate CC #", font=ctk.CTkFont(size=11), text_color=_TEXT_MUTED).pack(
            side="left", padx=(0, 6)
        )
        self.gate_cc_var = tk.StringVar(value="12")
        self.gate_cc_entry = ctk.CTkEntry(
            gate_cc_box,
            textvariable=self.gate_cc_var,
            width=54,
            height=26,
            corner_radius=4,
            fg_color=_ENTRY_FG,
            border_color=_ENTRY_BORDER,
            text_color=_ENTRY_TEXT,
            font=ctk.CTkFont(size=12),
        )
        self.gate_cc_entry.pack(side="left")
        self.gate_cc_entry.bind("<FocusOut>", lambda _e: self._on_gate_cc_commit())
        self.gate_cc_entry.bind("<Return>", lambda _e: self._on_gate_cc_commit())

        # Footer
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=4, column=0, sticky="ew", padx=18, pady=(8, 14))
        footer.grid_columnconfigure(0, weight=1)

        self.status_label = ctk.CTkLabel(
            footer,
            text="",
            font=ctk.CTkFont(size=11),
            text_color=_TEXT_MUTED,
            anchor="w",
        )
        self.status_label.grid(row=0, column=0, sticky="ew")

        ctk.CTkButton(
            footer,
            text="Reset Defaults",
            width=108,
            height=26,
            corner_radius=4,
            font=ctk.CTkFont(size=11),
            fg_color="transparent",
            border_width=1,
            border_color=_BORDER_CARD,
            text_color=_TEXT_MUTED,
            hover_color=_BTN_OUTLINE_HOVER,
            command=self._on_reset_defaults,
        ).grid(row=0, column=1, sticky="e")

    def _make_card(self, row: int) -> ctk.CTkFrame:
        card = ctk.CTkFrame(
            self,
            fg_color=_BG_CARD,
            border_width=1,
            border_color=_BORDER_CARD,
            corner_radius=6,
        )
        card.grid(row=row, column=0, sticky="ew", padx=18, pady=6)
        return card

    # ------------------------------------------------------------ Hardware Init
    def _init_hardware(self) -> None:
        self._refresh_midi_ports(announce_connected=False)

        connected = self.engine.connect_input()
        binding = self.cfg.active_binding
        self._update_input_bar_and_banner()

        if connected and binding.source.key_id:
            if self.engine.midi.is_open:
                self._set_status("")
        elif connected and not binding.source.key_id:
            self._set_status("Device ready — click Bind Key and press your Hall Effect switch.")
        elif not self._config_existed or not binding.source.key_id:
            self._set_status("First run: connect your Hall Effect keyboard/keypad and click Bind Key.")
        else:
            self._set_status(self.engine.snapshot.status_message or "Waiting for input device...")

        self.engine.start()

    def _refresh_midi_ports(self, *, announce_connected: bool = True) -> None:
        ports = self.engine.midi.list_ports()
        names = [port.name for port in ports]
        has_virtual = self.engine.midi.supports_virtual_port or any(
            "loopmidi" in n.lower() or "he2midi" in n.lower() for n in names
        )

        if has_virtual:
            self.loopmidi_banner.grid_forget()
        else:
            self.loopmidi_banner.grid(row=1, column=0, columnspan=3, sticky="ew", padx=14, pady=(0, 6))

        if self.engine.connect_midi():
            active_name = self.engine.snapshot.midi_port_name
            display_names = names if active_name in names else [active_name, *names]
            self.midi_port_menu.configure(values=display_names or ["No MIDI ports"])
            self.midi_port_var.set(active_name)
            if announce_connected:
                self._set_status(f"MIDI connected: {active_name}")
            return

        if not names:
            self.midi_port_menu.configure(values=["No MIDI ports"])
            self.midi_port_var.set("No MIDI ports")
            self._set_status("No MIDI output ports found.")
            return

        self.midi_port_menu.configure(values=names)
        self.midi_port_var.set(names[0])
        if self.engine.midi.supports_virtual_port:
            self._set_status("Choose a MIDI output port to connect.")
        else:
            self._set_status("No loopMIDI port selected. Choose a port or open loopMIDI.")

    def _build_device_ui_key(self, banner: DiagnosticBanner | None) -> tuple:
        snap = self.engine.snapshot
        binding = self.cfg.active_binding
        banner_key = (banner.status, banner.title, banner.message) if banner is not None else None
        return (
            snap.input_connected,
            snap.device_id,
            snap.device_name,
            snap.protocol_id,
            snap.input_tier,
            snap.transport_mode,
            snap.device_status,
            snap.status_message,
            snap.key_label,
            binding.source.use_custom_range,
            binding.source.raw_min,
            binding.source.raw_max,
            banner_key,
        )

    def _update_input_bar_and_banner(self) -> None:
        snap = self.engine.snapshot
        binding = self.cfg.active_binding

        summary = format_device_key_summary(
            connected=snap.input_connected,
            device_name=snap.device_name,
            key_label=snap.key_label,
            source=binding.source,
            status=snap.device_status,
        )
        self.input_info_label.configure(
            text=summary,
            text_color=_MENU_TEXT if snap.input_connected else _TEXT_MUTED,
        )

        if snap.input_connected:
            badge_text = format_tier_badge(
                binding.source.backend if not snap.input_tier else "",
                snap.protocol_id or snap.input_backend,
                tier=snap.input_tier,
                transport_mode=snap.transport_mode,
            )
            if snap.device_status == DeviceStatus.POLLING_STOCK_WARNING:
                badge_bg, badge_fg = _BADGE_WARN_BG, _BADGE_WARN_TEXT
            else:
                badge_bg, badge_fg = _BADGE_BG, _BADGE_TEXT
        elif snap.device_status in (DeviceStatus.BUSY_IN_USE, DeviceStatus.NEEDS_VENDOR_SOFTWARE):
            badge_text = "Action Needed"
            badge_bg, badge_fg = _BADGE_WARN_BG, _BADGE_WARN_TEXT
        elif snap.device_status in (DeviceStatus.UNSUPPORTED_HARDWARE, DeviceStatus.PERMISSION_DENIED, DeviceStatus.ERROR):
            badge_text = "Unsupported" if snap.device_status == DeviceStatus.UNSUPPORTED_HARDWARE else "Error"
            badge_bg, badge_fg = _BADGE_ERR_BG, _BADGE_ERR_TEXT
        else:
            badge_text = "Disconnected"
            badge_bg, badge_fg = _BADGE_BG, _BADGE_TEXT

        self.tier_badge_label.configure(text=badge_text, fg_color=badge_bg, text_color=badge_fg)

        banner = self.engine.get_diagnostic_banner()
        self._active_banner = banner
        if banner is None:
            self.diagnostic_banner.grid_forget()
        else:
            bg, fg = _BANNER_COLORS.get(banner.severity, _BANNER_COLORS["warning"])
            self.diagnostic_banner.configure(fg_color=bg)
            self.diagnostic_banner_label.configure(
                text=f"{banner.title}: {banner.message}",
                text_color=fg,
            )
            if banner.action_label:
                self.diagnostic_banner_btn.configure(text=banner.action_label)
                self.diagnostic_banner_btn.grid(row=0, column=1, sticky="e", padx=(0, 8), pady=5)
            else:
                self.diagnostic_banner_btn.grid_forget()
            self.diagnostic_banner.grid(row=3, column=0, columnspan=3, sticky="ew", padx=14, pady=(0, 6))

        self._last_device_ui_key = self._build_device_ui_key(banner)

    # -------------------------------------------------------------- Sync & Loop
    def _sync_ui_from_config(self) -> None:
        self._syncing_ui = True
        try:
            binding = self.cfg.active_binding
            self.theme_seg.set(_THEME_LABELS.get(self.cfg.ui.theme, "System"))
            self.channel_var.set(str(binding.midi.channel))
            self.cc_var.set(str(binding.midi.cc_number))
            self.mode_seg.set(_MODE_LABELS.get(binding.dsp.mode, "Continuous"))
            self.curve_seg.set(_CURVE_LABELS.get(binding.dsp.curve, "Linear"))

            sm = max(0.0, min(30.0, float(binding.dsp.smoothing_ms)))
            self.smooth_slider.set(sm)
            self.smooth_val_label.configure(text=f"{sm:.0f} ms")

            dz = max(0.0, min(20.0, round(binding.dsp.deadzone_start * 100.0)))
            self.dz_slider.set(dz)
            self.dz_val_label.configure(text=f"{dz:.0f}%")

            self.invert_var.set(bool(binding.dsp.invert))
            self.gate_var.set(bool(binding.dsp.gate_enabled))
            self.gate_cc_var.set(str(binding.dsp.gate_cc))
            self.gate_cc_entry.configure(state="normal" if binding.dsp.gate_enabled else "disabled")
        finally:
            self._syncing_ui = False

    def _poll_snapshot(self) -> None:
        self._poll_after_id = None
        if self._closing:
            return

        self._drain_ui_queue()
        if self._closing:
            return

        if self._in_tray:
            self._schedule_poll(100)
            return

        snap = self.engine.snapshot
        binding = self.cfg.active_binding
        ui_key = self._build_device_ui_key(self.engine.get_diagnostic_banner())
        if ui_key != self._last_device_ui_key:
            self._update_input_bar_and_banner()

        unit = snap.raw_unit or binding.source.raw_unit
        self.travel_val_label.configure(
            text=format_travel_readout(snap.normalized_travel, snap.raw_value, unit)
        )
        self.travel_bar.set(max(0.0, min(1.0, snap.normalized_travel)))

        gate_suffix = f"  ·  Gate CC#{binding.dsp.gate_cc}: {snap.gate_value}" if binding.dsp.gate_enabled else ""
        self.cc_title_label.configure(
            text=f"MIDI CC #{binding.midi.cc_number} (Ch {binding.midi.channel}){gate_suffix}"
        )
        self.cc_val_label.configure(text=str(snap.cc_value))
        self.cc_bar.set(max(0.0, min(1.0, snap.cc_value / 127.0)))

        self._schedule_poll(33)

    def _on_unmap(self, event: tk.Event) -> None:
        if event.widget is not self or self._closing or self._in_tray or not self._tray.is_supported:
            return
        try:
            if self.state() == "iconic":
                self._minimize_to_tray()
        except Exception:
            pass

    def _minimize_to_tray(self) -> None:
        if self._in_tray or self._closing:
            return
        self._in_tray = True
        self.withdraw()
        self._tray.show()
        self._schedule_poll(100)

    def _restore_from_tray(self) -> None:
        if not self._in_tray or self._closing:
            return
        self._in_tray = False
        self._tray.hide()
        self.deiconify()
        self.state("normal")
        self.lift()
        self.focus_force()
        self._apply_window_icon()
        self._schedule_poll(33)

    def _set_status(self, text: str) -> None:
        self.status_label.configure(text=text)

    # --------------------------------------------------------------- Callbacks
    def _on_theme_change(self, label: str) -> None:
        theme = _LABEL_TO_THEME.get(label, "system")
        ctk.set_appearance_mode(theme)
        self.cfg.ui.theme = theme
        self.cfg.save()

    def _on_midi_port_selected(self, port_name: str) -> None:
        if port_name == "No MIDI ports":
            return
        self.cfg.midi.port_name = port_name
        if self.engine.connect_midi():
            self.cfg.save()
            self._set_status(f"MIDI connected: {port_name}")
        else:
            self._set_status(f"Failed to open MIDI port: {port_name}")

    def _on_preset_selected(self, preset_name: str) -> None:
        if self._syncing_ui or preset_name == "Custom":
            return
        if self.cfg.apply_preset(preset_name):
            self.engine.dsp.reset()
            self.cfg.save()
            self._sync_ui_from_config()
            self._set_status(f"Applied preset: {preset_name}")

    def _on_channel_change(self, value: str) -> None:
        if self._syncing_ui:
            return
        binding = self.cfg.active_binding
        binding.midi.channel = max(1, min(16, int(value)))
        self.cfg.save()
        self._set_status(f"MIDI Channel set to {binding.midi.channel}")

    def _on_cc_commit(self) -> None:
        if self._syncing_ui:
            return
        binding = self.cfg.active_binding
        try:
            cc = max(0, min(127, int(self.cc_var.get().strip())))
            binding.midi.cc_number = cc
            self.cc_var.set(str(cc))
            self.preset_var.set("Custom")
            self.cfg.save()
            self._set_status(f"MIDI CC set to #{cc}")
        except ValueError:
            self.cc_var.set(str(binding.midi.cc_number))

    def _on_mode_change(self, label: str) -> None:
        if self._syncing_ui:
            return
        self.cfg.active_binding.dsp.mode = _LABEL_TO_MODE.get(label, "continuous")
        self.engine.dsp.reset()
        self.preset_var.set("Custom")
        self.cfg.save()
        self._set_status(f"Mode: {label}")

    def _on_curve_change(self, label: str) -> None:
        if self._syncing_ui:
            return
        self.cfg.active_binding.dsp.curve = _LABEL_TO_CURVE.get(label, "linear")
        self.preset_var.set("Custom")
        self.cfg.save()
        self._set_status(f"Curve: {label}")

    def _on_smooth_change(self, value: float) -> None:
        if self._syncing_ui:
            return
        ms = round(float(value))
        self.cfg.active_binding.dsp.smoothing_ms = float(ms)
        self.smooth_val_label.configure(text=f"{ms} ms")
        self.preset_var.set("Custom")
        self._schedule_debounced_save()

    def _on_deadzone_change(self, value: float) -> None:
        if self._syncing_ui:
            return
        pct = round(float(value))
        frac = pct / 100.0
        binding = self.cfg.active_binding
        binding.dsp.deadzone_start = frac
        binding.dsp.deadzone_end = frac
        self.dz_val_label.configure(text=f"{pct}%")
        self.preset_var.set("Custom")
        self._schedule_debounced_save()

    def _on_invert_toggle(self) -> None:
        if self._syncing_ui:
            return
        binding = self.cfg.active_binding
        binding.dsp.invert = bool(self.invert_var.get())
        self.preset_var.set("Custom")
        self.cfg.save()
        self._set_status(f"Invert: {'ON' if binding.dsp.invert else 'OFF'}")

    def _on_gate_toggle(self) -> None:
        if self._syncing_ui:
            return
        binding = self.cfg.active_binding
        enabled = bool(self.gate_var.get())
        binding.dsp.gate_enabled = enabled
        self.gate_cc_entry.configure(state="normal" if enabled else "disabled")
        self.preset_var.set("Custom")
        self.cfg.save()
        self._set_status(f"Auto-Gate CC#{binding.dsp.gate_cc}: {'ON' if enabled else 'OFF'}")

    def _on_gate_cc_commit(self) -> None:
        if self._syncing_ui:
            return
        binding = self.cfg.active_binding
        try:
            cc = max(0, min(127, int(self.gate_cc_var.get().strip())))
            binding.dsp.gate_cc = cc
            self.gate_cc_var.set(str(cc))
            self.preset_var.set("Custom")
            self.cfg.save()
            self._set_status(f"Gate CC set to #{cc}")
        except ValueError:
            self.gate_cc_var.set(str(binding.dsp.gate_cc))

    def _on_system_device_change(self) -> None:
        """Called from Win32TrayIcon WndProc on USB/HID hotplug events."""
        self.engine.notify_device_change()

    def _on_system_power_resume(self) -> None:
        """Called from Win32TrayIcon WndProc after sleep/hibernate resume."""
        self.engine.notify_power_resume()
        self._enqueue_ui(lambda: None if self._closing else self.after(200, self._on_after_power_resume_ui))

    def _on_after_power_resume_ui(self) -> None:
        if self._closing:
            return
        self._update_input_bar_and_banner()
        self._set_status("Resumed from sleep — refreshed input devices.")

    def _on_reconnect_inputs(self) -> None:
        if self._busy:
            return
        self._busy = True
        self.reconnect_btn.configure(state="disabled", text="Scanning...")
        self._set_status("Scanning and reconnecting input devices...")

        def _worker() -> None:
            if self._closing:
                return
            ok = self.engine.reconnect_inputs(force_reset_unhealthy=True)
            self._enqueue_ui(lambda: self._on_reconnect_done(ok))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_reconnect_done(self, ok: bool) -> None:
        if self._closing:
            return
        self._busy = False
        self.reconnect_btn.configure(state="normal", text="Reconnect")
        self._update_input_bar_and_banner()
        if ok:
            self._set_status(f"Connected: {self.engine.snapshot.device_name or 'input ready'}.")
        else:
            self._set_status(self.engine.snapshot.status_message or "No ready input devices found.")

    def _on_diagnostic_action(self) -> None:
        banner = self._active_banner
        if banner is None:
            return
        if banner.action_url:
            webbrowser.open(banner.action_url)
        elif banner.can_reconnect:
            self._on_reconnect_inputs()

    def _set_action_buttons_enabled(self, enabled: bool) -> None:
        state = "normal" if enabled else "disabled"
        self.bind_btn.configure(state=state)
        self.learn_btn.configure(state=state)
        self.calibrate_btn.configure(state=state)
        self.reconnect_btn.configure(state=state)

    def _on_bind_key(self) -> None:
        if self._busy:
            return
        self._busy = True
        self._set_action_buttons_enabled(False)
        self._set_status("Smart Bind: press any Hall Effect key firmly to lock...")
        self._bind_dialog = _BindKeyDialog(self, self.engine, self._on_bind_key_done)

    def _on_bind_key_done(self, ok: bool, msg: str) -> None:
        self._bind_dialog = None
        if self._closing:
            return
        self._busy = False
        self._set_action_buttons_enabled(True)
        if ok:
            self.cfg.save()
        self._update_input_bar_and_banner()
        self._set_status(msg if ok else f"Bind Key: {msg}")

    def _on_calibrate_range(self) -> None:
        if self._busy:
            return
        self._busy = True
        self._set_action_buttons_enabled(False)
        self.calibrate_btn.configure(text="Press full travel (4s)...")
        self._set_status("Calibrating full travel range: press switch all the way down & release (4s)...")

        def _worker() -> None:
            if self._closing:
                return
            ok, msg = self.engine.calibrate_range(duration_sec=4.0)
            self._enqueue_ui(lambda: self._on_calibrate_done(ok, msg))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_calibrate_done(self, ok: bool, msg: str) -> None:
        if self._closing:
            return
        self._busy = False
        self.calibrate_btn.configure(text="Calibrate Range")
        self._set_action_buttons_enabled(True)
        if ok:
            self.cfg.save()
        self._update_input_bar_and_banner()
        self._set_status(msg if ok else f"Calibration failed: {msg}")

    def _on_learn_sweep(self) -> None:
        if self._busy:
            return
        if not self.engine.midi.is_open:
            if self.engine.midi.supports_virtual_port:
                self._set_status("No MIDI port connected. Select a port or click Refresh.")
            else:
                self._set_status("No MIDI port connected. Open loopMIDI and click Refresh.")
            return
        binding = self.cfg.active_binding
        self._busy = True
        self._set_action_buttons_enabled(False)
        self.learn_btn.configure(text="Sending Sweep...")
        self._set_status(
            f"Sending MIDI Learn Sweep on Ch {binding.midi.channel} CC #{binding.midi.cc_number} (0 → 127 → 0)..."
        )

        def _worker() -> None:
            self.engine.trigger_learn_sweep()
            self._enqueue_ui(self._on_learn_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_learn_done(self) -> None:
        if self._closing:
            return
        self._busy = False
        self.learn_btn.configure(text="Send MIDI Learn Sweep")
        self._set_action_buttons_enabled(True)
        self._set_status("MIDI Learn Sweep sent (0 → 127 → 0).")

    def _on_reset_defaults(self) -> None:
        if self._busy:
            return
        confirmed = messagebox.askyesno(
            "Reset Defaults",
            "Reset all settings and calibration back to factory defaults?",
            parent=self,
        )
        if not confirmed:
            return

        self._cancel_debounced_save()
        AppConfig.delete()
        self.engine.release_active_midi()
        self.cfg.reset_to_defaults()
        self.engine.reset_state_after_config_reset()
        self.preset_var.set("Custom")
        ctk.set_appearance_mode(self.cfg.ui.theme)
        self._sync_ui_from_config()
        self._refresh_midi_ports()
        self.engine.reconnect_inputs()
        self._update_input_bar_and_banner()
        self._set_status("Settings reset to defaults. Click Bind Key to bind your switch.")

    def _on_close(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._cancel_debounced_save()
        if self._poll_after_id is not None:
            try:
                self.after_cancel(self._poll_after_id)
            except Exception:
                pass
            self._poll_after_id = None
        if self._bind_dialog is not None:
            try:
                self._bind_dialog._on_cancel()
            except Exception:
                pass
        try:
            self._tray.stop()
        except Exception:
            pass
        try:
            self.engine.stop()
        finally:
            try:
                self.cfg.save()
            except OSError:
                pass
            self.destroy()


def run_gui(reset_config: bool = False, no_wooting_sdk: bool = False) -> None:
    app = He2MidiApp(reset_config=reset_config, no_wooting_sdk=no_wooting_sdk)
    app.mainloop()
