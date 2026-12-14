"""Super-light interactive CLI for he2midi (Windows PowerShell / Terminal)."""

from __future__ import annotations

import argparse
import ctypes
import msvcrt
import shutil
import sys
import time

from .core.config import AppConfig, get_config_path
from .core.engine import EngineSnapshot, MidiEngine
from .core.midi_winmm import list_output_ports

CURVES = ["linear", "exp", "log", "s_curve"]
SMOOTH_PRESETS = [
    ("Fast (2ms)", 2.0, 0.0),
    ("Balanced (8ms)", 8.0, 0.0),
    ("Smooth (18ms)", 18.0, 0.0),
    ("Damped Release", 8.0, 180.0),
]

_STATUS_TTL_SEC = 4.0


def _enable_ansi_vt() -> None:
    """Enable Win32 Virtual Terminal Processing so ANSI cursor/clear codes work in PowerShell."""
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except Exception:
        pass


def _print_banner() -> None:
    print("=" * 64)
    print("  he2midi v0.1.0  |  Hall Effect Switch -> MIDI CC (0-127)")
    print("=" * 64)


def _setup_midi(engine: MidiEngine) -> bool:
    if engine.connect_midi():
        print(f"[MIDI] Connected to: {engine.snapshot.midi_port_name}")
        return True

    ports = list_output_ports()
    print("\n[MIDI] No loopMIDI / he2midi virtual port found.")
    print("Available Windows MIDI Output ports:")
    for idx, name in ports:
        print(f"  [{idx}] {name}")
    print("\nTip: Open loopMIDI and click '+' to create a port, then restart.")
    return False


def _run_calibration_wizard(engine: MidiEngine) -> bool:
    print("\n[CALIBRATION] Press your Hall Effect switch ALL THE WAY DOWN and release")
    print("              within the next 4 seconds...")
    ok, msg = engine.detect_and_calibrate(duration_sec=4.0)
    print(f"[CALIBRATION] {msg}")
    if ok:
        engine.config.save()
    return ok


def _format_meter_line(snap: EngineSnapshot, cfg: AppConfig, max_width: int) -> str:
    """Build the live travel/CC meter line sized strictly to fit within max_width."""
    pct = int(round(snap.normalized_travel * 100))
    gate_str = f" | Gate:{snap.gate_value:3d}" if cfg.dsp.gate_enabled else ""
    inv_str = " INV" if cfg.dsp.invert else ""

    prefix = (
        f"[{snap.input_backend or 'none'}:key{cfg.input.channel_index}] "
        f"Travel:{pct:3d}% ({snap.raw_value:4.0f}um) | "
        f"CC#{cfg.midi.cc_number:02d}(Ch{cfg.midi.channel}): {snap.cc_value:3d} "
    )
    suffix = f" ({cfg.dsp.curve}{inv_str}{gate_str})"

    # Reserve 2 chars for '[' and ']' around the bar
    avail_bar = max_width - len(prefix) - len(suffix) - 2
    if avail_bar >= 6:
        bar_len = min(24, avail_bar)
        filled = int(round((snap.cc_value / 127.0) * bar_len))
        bar = "#" * filled + "-" * (bar_len - filled)
        line = f"{prefix}[{bar}]{suffix}"
    else:
        # Compact layout for narrow terminal windows
        compact = (
            f"Trv:{pct:3d}% | CC#{cfg.midi.cc_number:02d}(Ch{cfg.midi.channel}):"
            f"{snap.cc_value:3d} ({cfg.dsp.curve}{inv_str}{gate_str})"
        )
        line = compact

    return line[:max_width]


def _poll_key() -> str | None:
    """Non-blocking single keypress read via Win32 msvcrt."""
    if not msvcrt.kbhit():
        return None
    ch = msvcrt.getwch()
    # Consume second byte of special/arrow/function keys so they don't trigger hotkeys
    if ch in ("\x00", "\xe0"):
        if msvcrt.kbhit():
            msvcrt.getwch()
        return None
    return ch.lower()


def _render_hud(meter_line: str, status_line: str, max_width: int, initialized: bool) -> None:
    """Render a persistent 2-line HUD in-place (Line 1: meter, Line 2: status/toast)."""
    safe_status = status_line[:max_width]
    if initialized:
        # Move up from Line 2 to Line 1, clear Line 1, write meter, move to Line 2, clear & write status
        sys.stdout.write(f"\r\x1b[1A\x1b[2K{meter_line}\n\x1b[2K{safe_status}")
    else:
        sys.stdout.write(f"\x1b[2K{meter_line}\n\x1b[2K{safe_status}")
    sys.stdout.flush()


def _prompt_on_status_line(prompt: str) -> str:
    """Show an inline input prompt on Line 2 without disturbing Line 1."""
    sys.stdout.write(f"\r\x1b[2K\x1b[?25h{prompt}")
    sys.stdout.flush()
    try:
        val = input().strip()
    finally:
        # input() emitted a newline; move back up onto Line 2 and hide cursor again
        sys.stdout.write("\x1b[1A\r\x1b[2K\x1b[?25l")
        sys.stdout.flush()
    return val


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="he2midi",
        description="Convert Hall Effect switch travel to 0-127 MIDI CC.",
    )
    parser.add_argument(
        "--reset-config",
        action="store_true",
        help="Delete saved config.json and start fresh with default settings.",
    )
    return parser.parse_args(argv)


def run_cli(argv: list[str] | None = None) -> None:
    args = _parse_args(argv)
    _enable_ansi_vt()
    _print_banner()

    if args.reset_config:
        removed = AppConfig.delete()
        if removed:
            print(f"[CONFIG] Reset: deleted {get_config_path()}")
        else:
            print("[CONFIG] Reset: no existing config found, starting with defaults.")

    cfg, existed = AppConfig.load()
    engine = MidiEngine(cfg)

    _setup_midi(engine)

    if not existed or cfg.input.raw_max <= cfg.input.raw_min:
        _run_calibration_wizard(engine)
    else:
        if not engine.connect_input():
            print(f"[INPUT] Warning: {engine.snapshot.status_message}")
            _run_calibration_wizard(engine)

    engine.start()

    print("\nControls: [L] Learn Sweep | [C] Recalibrate | [R] Curve  | [I] Invert | [S] Smoothing")
    print("          [G] Gate CC     | [N] Ch/CC       | [X] Reset  | [Q] Save & Quit\n")

    smooth_idx = 1
    status_msg = ""
    status_until = 0.0
    hud_initialized = False

    def set_status(msg: str, ttl: float = _STATUS_TTL_SEC) -> None:
        nonlocal status_msg, status_until
        status_msg = msg
        status_until = time.perf_counter() + ttl if ttl > 0 else 0.0

    # Hide blinking cursor during live HUD
    sys.stdout.write("\x1b[?25l")
    sys.stdout.flush()

    try:
        while True:
            cols = shutil.get_terminal_size(fallback=(100, 24)).columns
            max_width = max(20, cols - 1)

            now = time.perf_counter()
            if status_msg and status_until > 0 and now > status_until:
                status_msg = ""

            meter = _format_meter_line(engine.snapshot, cfg, max_width)
            _render_hud(meter, status_msg, max_width, hud_initialized)
            hud_initialized = True

            ch = _poll_key()
            if ch:
                if ch == "q":
                    break
                elif ch == "l":
                    set_status("[MIDI] Sending Learn Sweep (0 -> 127 -> 0)...", ttl=0)
                    _render_hud(meter, status_msg, max_width, hud_initialized)
                    engine.trigger_learn_sweep()
                    set_status("[MIDI] Learn Sweep sent (0 -> 127 -> 0).")
                elif ch == "c":
                    set_status("[CALIBRATION] Press switch ALL THE WAY DOWN & release (4s)...", ttl=0)
                    _render_hud(meter, status_msg, max_width, hud_initialized)
                    ok, msg = engine.detect_and_calibrate(duration_sec=4.0)
                    if ok:
                        cfg.save()
                    set_status(f"[CALIBRATION] {msg}", ttl=6.0)
                elif ch == "r":
                    idx = (CURVES.index(cfg.dsp.curve) + 1) % len(CURVES) if cfg.dsp.curve in CURVES else 0
                    cfg.dsp.curve = CURVES[idx]
                    cfg.save()
                    set_status(f"[DSP] Curve -> {cfg.dsp.curve}")
                elif ch == "i":
                    cfg.dsp.invert = not cfg.dsp.invert
                    cfg.save()
                    set_status(f"[DSP] Invert -> {'ON' if cfg.dsp.invert else 'OFF'}")
                elif ch == "s":
                    smooth_idx = (smooth_idx + 1) % len(SMOOTH_PRESETS)
                    label, sm_ms, rel_ms = SMOOTH_PRESETS[smooth_idx]
                    cfg.dsp.smoothing_ms = sm_ms
                    cfg.dsp.release_damping_ms = rel_ms
                    cfg.save()
                    set_status(f"[DSP] Smoothing -> {label}")
                elif ch == "g":
                    cfg.dsp.gate_enabled = not cfg.dsp.gate_enabled
                    cfg.save()
                    set_status(f"[DSP] Auto-Gate CC#{cfg.dsp.gate_cc} -> {'ON' if cfg.dsp.gate_enabled else 'OFF'}")
                elif ch == "n":
                    try:
                        new_ch = _prompt_on_status_line(f"MIDI Channel (1-16) [{cfg.midi.channel}]: ")
                        if new_ch:
                            cfg.midi.channel = max(1, min(16, int(new_ch)))
                        new_cc = _prompt_on_status_line(f"MIDI CC Number (0-127) [{cfg.midi.cc_number}]: ")
                        if new_cc:
                            cfg.midi.cc_number = max(0, min(127, int(new_cc)))
                        cfg.save()
                        set_status(f"[MIDI] Updated -> Ch {cfg.midi.channel}, CC #{cfg.midi.cc_number}")
                    except ValueError:
                        set_status("[!] Invalid number, keeping previous values.")
                elif ch == "x":
                    set_status("[CONFIG] Reset all settings to defaults & recalibrate? Press [Y] to confirm...", ttl=0)
                    _render_hud(meter, status_msg, max_width, hud_initialized)
                    confirm = msvcrt.getwch().lower()
                    if confirm == "y":
                        AppConfig.delete()
                        cfg.reset_to_defaults()
                        engine.dsp.cfg = cfg.dsp
                        engine.dsp.reset()
                        engine.connect_midi()
                        smooth_idx = 1
                        set_status("[CONFIG] Reset! Press switch ALL THE WAY DOWN & release (4s)...", ttl=0)
                        _render_hud(
                            _format_meter_line(engine.snapshot, cfg, max_width),
                            status_msg,
                            max_width,
                            hud_initialized,
                        )
                        ok, msg = engine.detect_and_calibrate(duration_sec=4.0)
                        if ok:
                            cfg.save()
                        set_status(f"[CONFIG] Reset complete. {msg}", ttl=6.0)
                    else:
                        set_status("[CONFIG] Reset cancelled.")

            time.sleep(0.033)  # ~30 FPS terminal refresh
    except KeyboardInterrupt:
        pass
    finally:
        sys.stdout.write("\x1b[?25h\n")
        sys.stdout.flush()
        cfg.save()
        engine.stop()
        print("Saved config and exited cleanly.")
