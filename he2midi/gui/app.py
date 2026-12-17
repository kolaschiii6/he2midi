"""Concise CustomTkinter desktop GUI for he2midi (System / Dark / Light themes)."""

from __future__ import annotations

import ctypes
from pathlib import Path
import sys
import threading
import tkinter as tk
from tkinter import messagebox
import webbrowser

import customtkinter as ctk

from .. import __version__
from ..core.config import PRESETS, AppConfig, legacy_channel_index_from_source
from ..core.engine import MidiEngine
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
_BG_APP = ("#F4F5F7", "#0E0F12")
_BG_CARD = ("#FFFFFF", "#181A1F")
_BORDER_CARD = ("#E2E5EB", "#282B33")
_TEXT_MUTED = ("#5A6270", "#9AA3B2")
_ACCENT = "#FDECE2"
_ACCENT_HOVER = "#F2D4C3"
_ACCENT_TEXT = "#18181B"
_MENU_FG = ("#EFEFF2", "#242730")
_MENU_BTN = ("#E2E4E9", "#323642")
_MENU_BTN_HOVER = ("#D5D8DF", "#3E4352")
_MENU_TEXT = ("#18181B", "#F3F4F6")
_SEG_TRACK = ("#E5E7EB", "#242730")
_SEG_HOVER = ("#D5D9E0", "#2F3440")
_SEG_TEXT_UNSEL = ("#374151", "#D1D5DB")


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


class He2MidiApp(ctk.CTk):
    """Single-window desktop UI wrapping MidiEngine."""

    def __init__(self, reset_config: bool = False) -> None:
        if reset_config:
            AppConfig.delete()

        self.cfg, self._config_existed = AppConfig.load()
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
        self.geometry("540x640")
        self.minsize(500, 600)
        self.configure(fg_color=_BG_APP)
        self._closing = False
        self._icon_photo: tk.PhotoImage | None = None

        self._apply_window_icon()

        self.engine = MidiEngine(self.cfg)
        self._busy = False
        self._syncing_ui = False
        self._in_tray = False
        self._tray = create_tray_icon(
            tooltip=f"he2midi v{__version__} — Running in background",
            icon_path=_find_icon_path(),
            on_restore=lambda: self.after(0, self._restore_from_tray),
            on_quit=lambda: self.after(0, self._on_close),
        )

        self._build_ui()
        self._sync_ui_from_config()
        self._init_hardware()

        self.bind("<Unmap>", self._on_unmap)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(33, self._poll_snapshot)

    def _apply_window_icon(self) -> None:
        icon_path = _find_icon_path()
        if icon_path is None:
            return
        icon_str = str(icon_path)

        if sys.platform == "win32" and icon_path.suffix.lower() == ".ico":
            def _set_win() -> None:
                if not self._closing:
                    try:
                        self.iconbitmap(icon_str)
                    except Exception:
                        pass

            _set_win()
            # Re-apply after CTk's delayed default icon hook (~200ms) on Windows
            self.after(250, _set_win)
        elif icon_path.suffix.lower() == ".png":
            try:
                self._icon_photo = tk.PhotoImage(file=icon_str)
                self.iconphoto(True, self._icon_photo)
            except Exception:
                pass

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
            fg_color=("gray85", "#2A2E37"),
            hover_color=("gray78", "#353A46"),
            text_color=("gray15", "gray92"),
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

        # Input device & primary actions
        self.input_info_label = ctk.CTkLabel(
            conn_card,
            text="Input: detecting...",
            font=ctk.CTkFont(size=12),
            text_color=_TEXT_MUTED,
        )
        self.input_info_label.grid(row=2, column=0, columnspan=3, sticky="w", padx=14, pady=(4, 6))

        actions = ctk.CTkFrame(conn_card, fg_color="transparent")
        actions.grid(row=3, column=0, columnspan=3, sticky="ew", padx=14, pady=(0, 10))
        actions.grid_columnconfigure((0, 1), weight=1)

        self.calibrate_btn = ctk.CTkButton(
            actions,
            text="Detect & Calibrate Switch",
            height=34,
            corner_radius=4,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=_ACCENT,
            hover_color=_ACCENT_HOVER,
            text_color=_ACCENT_TEXT,
            command=self._on_calibrate,
        )
        self.calibrate_btn.grid(row=0, column=0, sticky="ew", padx=(0, 6))

        self.learn_btn = ctk.CTkButton(
            actions,
            text="Send MIDI Learn Sweep",
            height=34,
            corner_radius=4,
            font=ctk.CTkFont(size=12, weight="bold"),
            fg_color=("gray85", "#2A2E37"),
            hover_color=("gray78", "#353A46"),
            text_color=("gray15", "gray92"),
            command=self._on_learn_sweep,
        )
        self.learn_btn.grid(row=0, column=1, sticky="ew", padx=(6, 0))

        # Live meters
        meter_frame = ctk.CTkFrame(conn_card, fg_color="transparent")
        meter_frame.grid(row=4, column=0, columnspan=3, sticky="ew", padx=14, pady=(0, 12))
        meter_frame.grid_columnconfigure(0, weight=1)

        trv_head = ctk.CTkFrame(meter_frame, fg_color="transparent")
        trv_head.grid(row=0, column=0, sticky="ew")
        trv_head.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(trv_head, text="Switch Travel", font=ctk.CTkFont(size=11), text_color=_TEXT_MUTED).grid(
            row=0, column=0, sticky="w"
        )
        self.travel_val_label = ctk.CTkLabel(trv_head, text="0% (0 µm)", font=ctk.CTkFont(size=11, weight="bold"))
        self.travel_val_label.grid(row=0, column=1, sticky="e")

        self.travel_bar = ctk.CTkProgressBar(meter_frame, height=8, corner_radius=3, progress_color=_ACCENT)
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

        self.cc_bar = ctk.CTkProgressBar(meter_frame, height=8, corner_radius=3, progress_color=_ACCENT)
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
            progress_color=_ACCENT,
            command=self._on_invert_toggle,
            font=ctk.CTkFont(size=12),
        )
        self.invert_switch.grid(row=0, column=0, sticky="w", padx=(0, 20))

        self.gate_var = tk.BooleanVar(value=False)
        self.gate_switch = ctk.CTkSwitch(
            toggles,
            text="Auto-Gate CC",
            variable=self.gate_var,
            progress_color=_ACCENT,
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
            text="Ready",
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
            hover_color=("gray88", "#23262F"),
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
        self._refresh_midi_ports()

        binding = self.cfg.active_binding
        if self._config_existed and binding.source.raw_max > binding.source.raw_min:
            if self.engine.connect_input():
                self._update_input_label()
                self._set_status("Connected and running.")
            else:
                self._update_input_label()
                self._set_status("Device not found. Plug in switch & click Detect & Calibrate.")
        else:
            self._update_input_label()
            self._set_status("First run: click Detect & Calibrate Switch to bind your key.")

        self.engine.start()

    def _refresh_midi_ports(self) -> None:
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

    def _update_input_label(self) -> None:
        snap = self.engine.snapshot
        binding = self.cfg.active_binding
        if snap.input_connected:
            key_label = binding.source.key_label or f"key {legacy_channel_index_from_source(binding.source)}"
            self.input_info_label.configure(
                text=(
                    f"Input: {snap.input_backend} · {key_label} "
                    f"(range {binding.source.raw_min:.0f}–{binding.source.raw_max:.0f})"
                )
            )
        else:
            self.input_info_label.configure(text="Input: not calibrated / disconnected")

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
        if self._closing or self._in_tray:
            return

        snap = self.engine.snapshot
        binding = self.cfg.active_binding
        pct = int(round(snap.normalized_travel * 100))
        unit = snap.raw_unit or binding.source.raw_unit
        if unit == "um":
            self.travel_val_label.configure(text=f"{pct}% ({snap.raw_value:.0f} µm)")
        else:
            self.travel_val_label.configure(text=f"{pct}%")
        self.travel_bar.set(max(0.0, min(1.0, snap.normalized_travel)))

        gate_suffix = f"  ·  Gate CC#{binding.dsp.gate_cc}: {snap.gate_value}" if binding.dsp.gate_enabled else ""
        self.cc_title_label.configure(
            text=f"MIDI CC #{binding.midi.cc_number} (Ch {binding.midi.channel}){gate_suffix}"
        )
        self.cc_val_label.configure(text=str(snap.cc_value))
        self.cc_bar.set(max(0.0, min(1.0, snap.cc_value / 127.0)))

        self.after(33, self._poll_snapshot)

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
        self.after(33, self._poll_snapshot)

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
        self.cfg.save()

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
        self.cfg.save()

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

    def _on_calibrate(self) -> None:
        if self._busy:
            return
        self._busy = True
        self.calibrate_btn.configure(state="disabled", text="Press & release switch (4s)...")
        self.learn_btn.configure(state="disabled")
        self._set_status("Calibrating: press your Hall Effect switch all the way down and release...")

        def _worker() -> None:
            ok, msg = self.engine.detect_and_calibrate(duration_sec=4.0)
            if ok:
                self.cfg.save()
            self.after(0, lambda: self._on_calibrate_done(ok, msg))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_calibrate_done(self, ok: bool, msg: str) -> None:
        self._busy = False
        self.calibrate_btn.configure(state="normal", text="Detect & Calibrate Switch")
        self.learn_btn.configure(state="normal")
        self._update_input_label()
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
        self.learn_btn.configure(state="disabled", text="Sending Sweep...")
        self._set_status(
            f"Sending MIDI Learn Sweep on Ch {binding.midi.channel} CC #{binding.midi.cc_number} (0 → 127 → 0)..."
        )

        def _worker() -> None:
            self.engine.trigger_learn_sweep()
            self.after(0, self._on_learn_done)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_learn_done(self) -> None:
        self._busy = False
        self.learn_btn.configure(state="normal", text="Send MIDI Learn Sweep")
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

        AppConfig.delete()
        self.cfg.reset_to_defaults()
        self.engine.dsp.cfg = self.cfg.active_binding.dsp
        self.engine.dsp.reset()
        self.preset_var.set("Custom")
        ctk.set_appearance_mode(self.cfg.ui.theme)
        self._sync_ui_from_config()
        self._refresh_midi_ports()
        self._update_input_label()
        self._set_status("Settings reset to defaults. Click Detect & Calibrate Switch.")

    def _on_close(self) -> None:
        if self._closing:
            return
        self._closing = True
        self._tray.stop()
        self.cfg.save()
        self.engine.stop()
        self.destroy()


def run_gui(reset_config: bool = False) -> None:
    app = He2MidiApp(reset_config=reset_config)
    app.mainloop()
