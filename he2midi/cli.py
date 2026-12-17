"""Super-light interactive CLI for he2midi (cross-platform terminal HUD)."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
import shutil
import sys
import time
from typing import Iterator

from . import __version__
from .core.config import AppConfig, get_config_path, legacy_channel_index_from_source
from .core.engine import EngineSnapshot, MidiEngine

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
    if sys.platform != "win32":
        return
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except Exception:
        pass


@contextmanager
def _cbreak_terminal() -> Iterator[None]:
    """Put POSIX stdin into cbreak mode for non-blocking single-key reads; no-op on Windows."""
    if sys.platform == "win32" or not sys.stdin.isatty():
        yield
        return
    import termios
    import tty

    fd = sys.stdin.fileno()
    old_settings = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd)
        yield
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)


def _poll_key() -> str | None:
    """Non-blocking single keypress read (msvcrt on Windows, select+stdin on POSIX)."""
    if sys.platform == "win32":
        import msvcrt

        if not msvcrt.kbhit():
            return None
        ch = msvcrt.getwch()
        # Consume second byte of special/arrow/function keys so they don't trigger hotkeys
        if ch in ("\x00", "\xe0"):
            if msvcrt.kbhit():
                msvcrt.getwch()
            return None
        return ch.lower()

    if not sys.stdin.isatty():
        return None
    import select

    ready, _, _ = select.select([sys.stdin], [], [], 0.0)
    if not ready:
        return None
    ch = sys.stdin.read(1)
    if ch == "\x1b":
        # Drain any trailing escape sequence bytes
        while select.select([sys.stdin], [], [], 0.0)[0]:
            sys.stdin.read(1)
        return None
    return ch.lower() if ch else None


def _read_key_blocking() -> str:
    """Blocking single keypress read (msvcrt on Windows, stdin.read(1) on POSIX)."""
    if sys.platform == "win32":
        import msvcrt

        ch = msvcrt.getwch()
        if ch in ("\x00", "\xe0"):
            if msvcrt.kbhit():
                msvcrt.getwch()
            return ""
        return ch.lower()

    ch = sys.stdin.read(1)
    return ch.lower() if ch else ""


def _print_banner() -> None:
    print("=" * 64)
    print(f"  he2midi v{__version__}  |  Hall Effect Switch -> MIDI CC (0-127)")
    print("=" * 64)


def _setup_midi(engine: MidiEngine) -> bool:
    if engine.connect_midi():
        print(f"[MIDI] Connected to: {engine.snapshot.midi_port_name}")
        return True

    ports = engine.midi.list_ports()
    if engine.midi.supports_virtual_port:
        print("\n[MIDI] Could not open virtual MIDI port or find an output port.")
    else:
        print("\n[MIDI] No loopMIDI / he2midi virtual port found.")
    print("Available MIDI Output ports:")
    for port in ports:
        print(f"  [{port.port_id}] {port.name}")
    if not engine.midi.supports_virtual_port:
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


def _format_raw_readout(raw_value: float, raw_unit: str) -> str:
    if raw_unit == "um":
        return f" ({raw_value:4.0f}um)"
    return ""


def _format_meter_line(snap: EngineSnapshot, cfg: AppConfig, max_width: int) -> str:
    """Build the live travel/CC meter line sized strictly to fit within max_width."""
    binding = cfg.active_binding
    pct = int(round(snap.normalized_travel * 100))
    gate_str = f" | Gate:{snap.gate_value:3d}" if binding.dsp.gate_enabled else ""
    inv_str = " INV" if binding.dsp.invert else ""
    raw_str = _format_raw_readout(snap.raw_value, snap.raw_unit or binding.source.raw_unit)
    key_tag = binding.source.key_label or f"key{legacy_channel_index_from_source(binding.source)}"

    prefix = (
        f"[{snap.input_backend or 'none'}:{key_tag}] "
        f"Travel:{pct:3d}%{raw_str} | "
        f"CC#{binding.midi.cc_number:02d}(Ch{binding.midi.channel}): {snap.cc_value:3d} "
    )
    suffix = f" ({binding.dsp.curve}{inv_str}{gate_str})"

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
            f"Trv:{pct:3d}% | CC#{binding.midi.cc_number:02d}(Ch{binding.midi.channel}):"
            f"{snap.cc_value:3d} ({binding.dsp.curve}{inv_str}{gate_str})"
        )
        line = compact

    return line[:max_width]


def _render_hud(meter_line: str, status_line: str, max_width: int, initialized: bool) -> None:
    """Render a persistent 2-line HUD in-place (Line 1: meter, Line 2: status/toast)."""
    safe_status = status_line[:max_width]
    if initialized:
        sys.stdout.write(f"\r\x1b[1A\x1b[2K{meter_line}\n\x1b[2K{safe_status}")
    else:
        sys.stdout.write(f"\x1b[2K{meter_line}\n\x1b[2K{safe_status}")
    sys.stdout.flush()


def _prompt_on_status_line(prompt: str) -> str:
    """Show an inline input prompt on Line 2 without disturbing Line 1."""
    sys.stdout.write(f"\r\x1b[2K\x1b[?25h{prompt}")
    sys.stdout.flush()
    if sys.platform != "win32" and sys.stdin.isatty():
        import termios

        fd = sys.stdin.fileno()
        cbreak_attrs = termios.tcgetattr(fd)
        cooked = list(cbreak_attrs)
        cooked[3] = cooked[3] | termios.ICANON | termios.ECHO
        termios.tcsetattr(fd, termios.TCSADRAIN, cooked)
        try:
            val = input().strip()
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, cbreak_attrs)
            sys.stdout.write("\x1b[1A\r\x1b[2K\x1b[?25l")
            sys.stdout.flush()
        return val

    try:
        val = input().strip()
    finally:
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

    binding = cfg.active_binding
    if not existed or binding.source.raw_max <= binding.source.raw_min:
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
        with _cbreak_terminal():
            while True:
                cols = shutil.get_terminal_size(fallback=(100, 24)).columns
                max_width = max(20, cols - 1)

                now = time.perf_counter()
                if status_msg and status_until > 0 and now > status_until:
                    status_msg = ""

                meter = _format_meter_line(engine.snapshot, cfg, max_width)
                _render_hud(meter, status_msg, max_width, hud_initialized)
                hud_initialized = True

                binding = cfg.active_binding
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
                        idx = (CURVES.index(binding.dsp.curve) + 1) % len(CURVES) if binding.dsp.curve in CURVES else 0
                        binding.dsp.curve = CURVES[idx]
                        cfg.save()
                        set_status(f"[DSP] Curve -> {binding.dsp.curve}")
                    elif ch == "i":
                        binding.dsp.invert = not binding.dsp.invert
                        cfg.save()
                        set_status(f"[DSP] Invert -> {'ON' if binding.dsp.invert else 'OFF'}")
                    elif ch == "s":
                        smooth_idx = (smooth_idx + 1) % len(SMOOTH_PRESETS)
                        label, sm_ms, rel_ms = SMOOTH_PRESETS[smooth_idx]
                        binding.dsp.smoothing_ms = sm_ms
                        binding.dsp.release_damping_ms = rel_ms
                        cfg.save()
                        set_status(f"[DSP] Smoothing -> {label}")
                    elif ch == "g":
                        binding.dsp.gate_enabled = not binding.dsp.gate_enabled
                        cfg.save()
                        set_status(
                            f"[DSP] Auto-Gate CC#{binding.dsp.gate_cc} -> {'ON' if binding.dsp.gate_enabled else 'OFF'}"
                        )
                    elif ch == "n":
                        try:
                            new_ch = _prompt_on_status_line(f"MIDI Channel (1-16) [{binding.midi.channel}]: ")
                            if new_ch:
                                binding.midi.channel = max(1, min(16, int(new_ch)))
                            new_cc = _prompt_on_status_line(f"MIDI CC Number (0-127) [{binding.midi.cc_number}]: ")
                            if new_cc:
                                binding.midi.cc_number = max(0, min(127, int(new_cc)))
                            cfg.save()
                            set_status(f"[MIDI] Updated -> Ch {binding.midi.channel}, CC #{binding.midi.cc_number}")
                        except ValueError:
                            set_status("[!] Invalid number, keeping previous values.")
                    elif ch == "x":
                        set_status(
                            "[CONFIG] Reset all settings to defaults & recalibrate? Press [Y] to confirm...",
                            ttl=0,
                        )
                        _render_hud(meter, status_msg, max_width, hud_initialized)
                        confirm = _read_key_blocking()
                        if confirm == "y":
                            AppConfig.delete()
                            cfg.reset_to_defaults()
                            engine.dsp.cfg = cfg.active_binding.dsp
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
