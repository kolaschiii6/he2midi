"""Super-light interactive CLI and diagnostics toolkit for he2midi (cross-platform terminal HUD)."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import ctypes
import json
from pathlib import Path
import shutil
import sys
import time
from typing import Iterator, TextIO

from . import __version__
from .core.config import AppConfig, get_config_path
from .core.diagnostics import (
    capture_hid_jsonl,
    collect_devices_report,
    collect_diagnostics_report,
    format_tier_badge,
    format_travel_readout,
    parse_usb_hex_id,
)
from .core.engine import SMART_BIND_AUTO_LOCK_DELTA, EngineSnapshot, MidiEngine
from .core.inputs.hid_transport import HidTransport
from .core.inputs.keycodes import format_key_label
from .core.inputs.manager import DeviceManager, create_default_device_manager
from .core.midi import MidiOutputBackend, create_midi_backend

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


def _run_bind_wizard(engine: MidiEngine) -> bool:
    print("\n[BIND] Press any Hall Effect key or analog axis firmly to bind (locks automatically)...")
    ok, msg = engine.bind_key(duration_sec=10.0, auto_lock_delta=SMART_BIND_AUTO_LOCK_DELTA)
    print(f"[BIND] {msg}")
    if ok:
        engine.config.save()
    return ok


def _run_calibration_wizard(engine: MidiEngine) -> bool:
    print("\n[CALIBRATION] Press your Hall Effect switch ALL THE WAY DOWN and release")
    print("              within the next 4 seconds...")
    ok, msg = engine.calibrate_range(duration_sec=4.0)
    print(f"[CALIBRATION] {msg}")
    if ok:
        engine.config.save()
    return ok


def _format_bar(fraction: float, bar_len: int) -> str:
    clamped = max(0.0, min(1.0, float(fraction)))
    filled = int(round(clamped * bar_len))
    return "#" * filled + "-" * (bar_len - filled)


def _format_meter_lines(snap: EngineSnapshot, cfg: AppConfig, max_width: int) -> list[str]:
    """Build the 3-line live HUD (header + real Travel bar + curved MIDI CC bar), strictly <= max_width."""
    binding = cfg.active_binding
    mode_str = " | Latch" if binding.dsp.mode == "latch" else ""
    inv_str = " INV" if binding.dsp.invert else ""
    gate_str = f" | Gate CC#{binding.dsp.gate_cc}:{snap.gate_value:3d}" if binding.dsp.gate_enabled else ""
    unit = snap.raw_unit or binding.source.raw_unit
    travel_val = format_travel_readout(
        snap.normalized_travel,
        snap.raw_value,
        unit,
        ascii_only=True,
        fixed_width=True,
    )
    cc_val = f"{snap.cc_value:3d}"

    key_tag = (
        snap.key_label
        or binding.source.key_label
        or format_key_label(binding.source.key_id)
        or "unbound"
    )
    dev_tag = snap.device_name or snap.input_backend or "none"

    header = f"[{dev_tag} | {key_tag}] ({binding.dsp.curve}{mode_str}{inv_str}{gate_str})"

    travel_label = "Travel"
    cc_label = f"MIDI CC #{binding.midi.cc_number} (Ch {binding.midi.channel})"
    label_w = max(len(travel_label), len(cc_label))

    # Reserve constant width for right-hand readout so changing um / % digits never shift the bars
    val_w = 14 if unit == "um" else 4
    avail_bar = max_width - label_w - 4 - val_w  # 4 chars for " [" and "] "

    if avail_bar < 6:
        travel_label = "Trv"
        cc_label = f"CC#{binding.midi.cc_number:02d}(Ch{binding.midi.channel})"
        label_w = max(len(travel_label), len(cc_label))
        avail_bar = max_width - label_w - 4 - val_w

    if avail_bar >= 6:
        bar_len = min(30, avail_bar)
        travel_bar = _format_bar(snap.normalized_travel, bar_len)
        cc_bar = _format_bar(snap.cc_value / 127.0, bar_len)
        line_travel = f"{travel_label:<{label_w}} [{travel_bar}] {travel_val}"
        line_cc = f"{cc_label:<{label_w}} [{cc_bar}] {cc_val}"
    else:
        line_travel = f"{travel_label:<{label_w}} {travel_val}"
        line_cc = f"{cc_label:<{label_w}} {cc_val}"

    return [header[:max_width], line_travel[:max_width], line_cc[:max_width]]


def _render_hud(meter_lines: list[str], status_line: str, max_width: int, initialized: bool) -> None:
    """Render a persistent multi-line HUD in-place (meter lines + bottom status/toast line)."""
    safe_status = status_line[:max_width]
    body = "\n".join(f"\x1b[2K{line[:max_width]}" for line in meter_lines)
    if initialized:
        up = len(meter_lines)
        sys.stdout.write(f"\r\x1b[{up}A{body}\n\x1b[2K{safe_status}")
    else:
        sys.stdout.write(f"{body}\n\x1b[2K{safe_status}")
    sys.stdout.flush()


def _prompt_on_status_line(prompt: str) -> str:
    """Show an inline input prompt on the bottom status line without disturbing the meter lines above."""
    sys.stdout.write(f"\r\x1b[2K\x1b[?25h{prompt}")
    sys.stdout.flush()
    posix_restore: tuple[int, list] | None = None
    if sys.platform != "win32" and sys.stdin.isatty():
        import termios

        fd = sys.stdin.fileno()
        cbreak_attrs = termios.tcgetattr(fd)
        cooked = list(cbreak_attrs)
        cooked[3] = cooked[3] | termios.ICANON | termios.ECHO
        termios.tcsetattr(fd, termios.TCSADRAIN, cooked)
        posix_restore = (fd, cbreak_attrs)

    try:
        return input().strip()
    finally:
        if posix_restore is not None:
            import termios

            termios.tcsetattr(posix_restore[0], termios.TCSADRAIN, posix_restore[1])
        sys.stdout.write("\x1b[1A\r\x1b[2K\x1b[?25l")
        sys.stdout.flush()


def _resolve_manager(
    device_manager: DeviceManager | None,
    *,
    no_wooting_sdk: bool = False,
) -> DeviceManager:
    if device_manager is not None:
        return device_manager
    cfg, _ = AppConfig.load()
    if no_wooting_sdk:
        cfg.backends.enable_wooting_sdk = False
    return create_default_device_manager(cfg.backends)


# ------------------------------------------------------------------ Subcommands
def run_devices_command(
    *,
    as_json: bool = False,
    no_wooting_sdk: bool = False,
    device_manager: DeviceManager | None = None,
    stream: TextIO | None = None,
) -> int:
    out = stream if stream is not None else sys.stdout
    manager = _resolve_manager(device_manager, no_wooting_sdk=no_wooting_sdk)
    entries = collect_devices_report(manager)

    if as_json:
        out.write(json.dumps(entries, indent=2) + "\n")
        return 0

    out.write(f"he2midi v{__version__} - Discovered Input Devices ({len(entries)})\n")
    if not entries:
        out.write("  No supported Hall Effect keyboard, keypad, or Gamepad devices found.\n")
        return 0

    for idx, dev in enumerate(entries, start=1):
        vid_pid = f"{dev['vendor_id_hex']}:{dev['product_id_hex']}" if dev["vendor_id"] else "OS-API"
        badge = format_tier_badge(
            dev["backend"],
            dev["protocol_id"],
            tier=dev["tier"],
            transport_mode=dev["transport_mode"],
            ascii_only=True,
        )
        out.write(f"  [{idx}] {dev['product_name']}  ({vid_pid})\n")
        out.write(f"      Badge: {badge}  |  Status: {dev['status']}  |  ID: {dev['device_id']}\n")
        if dev["status_message"]:
            out.write(f"      Note:  {dev['status_message']}\n")
        if dev["help_url"]:
            out.write(f"      Help:  {dev['help_url']}\n")
    return 0


def run_diagnose_command(
    *,
    as_json: bool = False,
    no_wooting_sdk: bool = False,
    device_manager: DeviceManager | None = None,
    midi: MidiOutputBackend | None = None,
    hid_transport: HidTransport | None = None,
    stream: TextIO | None = None,
) -> int:
    out = stream if stream is not None else sys.stdout
    manager = _resolve_manager(device_manager, no_wooting_sdk=no_wooting_sdk)
    midi_backend = midi if midi is not None else create_midi_backend()
    report = collect_diagnostics_report(manager, midi_backend, hid_transport=hid_transport)

    if as_json:
        out.write(json.dumps(report, indent=2) + "\n")
        return 0

    out.write(f"he2midi v{report['version']} Diagnostics ({report['platform']})\n")
    out.write("=" * 64 + "\n")
    out.write(f"OS / Python : {report['os_release']} | Python {report['python_version']}\n")
    out.write(
        f"Config      : {report['config']['path']} "
        f"({'exists' if report['config']['exists'] else 'default'}, v{report['config']['version']})\n"
    )
    if report["config"]["bound_key"]:
        out.write(
            f"Active Bind : {report['config']['bound_device'] or 'Auto'} | {report['config']['bound_key']}\n"
        )
    out.write(f"HID Protocols: {', '.join(report['registered_hid_protocols'])}\n")

    hid_info = report["hid"]
    hid_status = "OK" if hid_info["ok"] else f"ERROR ({hid_info['error']})"
    out.write(
        f"HIDAPI      : {hid_status} "
        f"({hid_info['total_interfaces']} total, {len(hid_info['vendor_interfaces'])} vendor 0xFF00+ interfaces)\n"
    )

    sdk_info = report.get("wooting_sdk") or {}
    if not sdk_info.get("enabled", False):
        out.write("Wooting SDK : disabled (--no-wooting-sdk or config)\n")
    elif sdk_info.get("available"):
        out.write(f"Wooting SDK : active ({sdk_info.get('library_path') or 'host library'})\n")
    else:
        reason = sdk_info.get("error") or "not installed (optional Tier 2)"
        out.write(f"Wooting SDK : unavailable ({reason})\n")

    midi_info = report["midi"]
    out.write(
        f"MIDI Output : {len(midi_info['ports'])} port(s) "
        f"(virtual port {'supported' if midi_info['supports_virtual_port'] else 'needs loopMIDI'})\n"
    )
    for port in midi_info["ports"]:
        out.write(f"  - [{port['port_id']}] {port['name']}\n")

    out.write(f"\nInput Devices ({len(report['devices'])}):\n")
    if not report["devices"]:
        out.write("  (none detected)\n")
    for dev in report["devices"]:
        vid_pid = f"{dev['vendor_id_hex']}:{dev['product_id_hex']}" if dev["vendor_id"] else "OS-API"
        out.write(
            f"  - {dev['product_name']} [{dev['protocol_label']}, Tier {dev['tier']}, "
            f"{dev['transport_mode']}, {vid_pid}] -> {dev['status']}\n"
        )
        if dev["status_message"]:
            out.write(f"      {dev['status_message']}\n")

    if hid_info["vendor_interfaces"]:
        out.write(f"\nVendor-Defined HID Interfaces ({len(hid_info['vendor_interfaces'])}):\n")
        for iface in hid_info["vendor_interfaces"]:
            out.write(
                f"  - VID={iface['vendor_id']} PID={iface['product_id']} "
                f"UP={iface['usage_page']} Usage={iface['usage']} IF={iface['interface_number']} "
                f"{iface['manufacturer']} {iface['product']}\n"
            )

    if report["warnings"]:
        out.write("\nWarnings:\n")
        for warn in report["warnings"]:
            out.write(f"  [!] {warn}\n")
    else:
        out.write("\nAll checks passed.\n")

    return 0


def run_capture_command(
    *,
    vid: int,
    out_path: Path,
    pid: int = 0,
    usage_page: int | None = None,
    interface_number: int | None = None,
    duration_sec: float = 5.0,
    max_packets: int = 5000,
    transport: HidTransport | None = None,
    stream: TextIO | None = None,
) -> int:
    out = stream if stream is not None else sys.stdout
    out.write(
        f"[CAPTURE] Recording read-only HID packets for VID=0x{vid:04x}"
        + (f" PID=0x{pid:04x}" if pid else "")
        + f" for {duration_sec:.1f}s -> {out_path}\n"
    )
    out.write("[CAPTURE] Press and release keys on your device now (serial numbers & OS paths are redacted)...\n")
    out.flush()

    try:
        result = capture_hid_jsonl(
            vendor_id=vid,
            product_id=pid,
            usage_page=usage_page,
            interface_number=interface_number,
            duration_sec=duration_sec,
            max_packets=max_packets,
            out_path=out_path,
            transport=transport,
        )
    except Exception as exc:
        out.write(f"[CAPTURE] Error: {exc}\n")
        return 1

    dev = result.device_record
    out.write(
        f"[CAPTURE] Done: {result.packet_count} packet(s) captured in {result.duration_sec:.2f}s "
        f"from {dev['product'] or 'HID device'} "
        f"(VID=0x{dev['vendor_id']:04x} PID=0x{dev['product_id']:04x} "
        f"UP=0x{dev['usage_page']:04x} IF={dev['interface_number']})\n"
    )
    if result.packet_count == 0:
        out.write(
            "[CAPTURE] Note: 0 packets recorded. Read-only capture only sees unsolicited push reports "
            "(e.g. Wooting, NuPhy, Razer); polled boards (Keychron, DrunkDeer, Madlions, SayoDevice) "
            "only respond to host queries.\n"
        )
    out.write(f"[CAPTURE] Saved sanitized JSONL fixture to: {result.out_path}\n")
    return 0


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="he2midi-cli",
        description="Convert Hall Effect switch travel to 0-127 MIDI CC, or inspect/capture HID devices.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"he2midi {__version__}",
    )
    parser.add_argument(
        "--reset-config",
        action="store_true",
        help="Delete saved config.json and start fresh with default settings.",
    )
    parser.add_argument(
        "--no-wooting-sdk",
        action="store_true",
        dest="no_wooting_sdk",
        help="Disable optional Tier 2 host Wooting Analog SDK probing.",
    )

    subparsers = parser.add_subparsers(dest="command")

    for cmd, help_text in (
        ("devices", "List all discovered Hall Effect keyboards, keypads, and Gamepad inputs."),
        ("diagnose", "Run full hardware, HID, MIDI, and config diagnostics."),
    ):
        sub = subparsers.add_parser(cmd, help=help_text)
        sub.add_argument(
            "--json",
            action="store_true",
            dest="as_json",
            help="Output as machine-readable JSON.",
        )
        sub.add_argument(
            "--no-wooting-sdk",
            action="store_true",
            dest="sub_no_wooting_sdk",
            help="Disable optional Tier 2 host Wooting Analog SDK probing.",
        )

    p_capture = subparsers.add_parser(
        "capture",
        help="Record privacy-sanitized raw HID packets into a JSONL fixture for troubleshooting.",
    )
    p_capture.add_argument(
        "--vid",
        required=True,
        type=parse_usb_hex_id,
        help="USB Vendor ID in hex (e.g. 0x31e3 or 31e3).",
    )
    p_capture.add_argument(
        "--pid",
        default=0,
        type=parse_usb_hex_id,
        help="Optional USB Product ID in hex (e.g. 0x1312).",
    )
    p_capture.add_argument(
        "--usage-page",
        default=None,
        type=parse_usb_hex_id,
        help="Optional HID Usage Page in hex (e.g. 0xff53).",
    )
    p_capture.add_argument(
        "--interface",
        default=None,
        type=int,
        dest="interface_number",
        help="Optional USB HID interface number.",
    )
    p_capture.add_argument(
        "--duration",
        default=5.0,
        type=float,
        help="Capture duration in seconds (default: 5.0).",
    )
    p_capture.add_argument(
        "--max-packets",
        default=5000,
        type=int,
        help="Maximum packets to record (default: 5000).",
    )
    p_capture.add_argument(
        "--out",
        default="capture.jsonl",
        type=Path,
        help="Output JSONL file path (default: capture.jsonl).",
    )

    return parser.parse_args(argv)


def run_cli(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    no_wooting_sdk = bool(getattr(args, "no_wooting_sdk", False) or getattr(args, "sub_no_wooting_sdk", False))

    if args.command == "devices":
        return run_devices_command(as_json=args.as_json, no_wooting_sdk=no_wooting_sdk)
    if args.command == "diagnose":
        return run_diagnose_command(as_json=args.as_json, no_wooting_sdk=no_wooting_sdk)
    if args.command == "capture":
        return run_capture_command(
            vid=args.vid,
            pid=args.pid,
            usage_page=args.usage_page,
            interface_number=args.interface_number,
            duration_sec=args.duration,
            max_packets=args.max_packets,
            out_path=args.out,
        )

    _enable_ansi_vt()
    _print_banner()

    if args.reset_config:
        removed = AppConfig.delete()
        if removed:
            print(f"[CONFIG] Reset: deleted {get_config_path()}")
        else:
            print("[CONFIG] Reset: no existing config found, starting with defaults.")

    cfg, existed = AppConfig.load()
    if no_wooting_sdk:
        cfg.backends.enable_wooting_sdk = False
    engine = MidiEngine(cfg)

    _setup_midi(engine)

    binding = cfg.active_binding
    connected = engine.connect_input()
    banner = engine.get_diagnostic_banner()
    if banner is not None:
        print(f"[INPUT] {banner.title}: {banner.message}")
        if banner.action_url:
            print(f"        More info: {banner.action_url}")

    if not existed or not binding.source.key_id:
        _run_bind_wizard(engine)
    elif not connected:
        print(f"[INPUT] Warning: {engine.snapshot.status_message}")

    engine.start()

    print("\nControls: [B] Bind Key    | [C] Calibrate Range | [L] Learn Sweep | [R] Curve | [I] Invert")
    print("          [S] Smoothing   | [G] Gate CC         | [N] Ch/CC       | [X] Reset | [Q] Save & Quit\n")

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

                meter_lines = _format_meter_lines(engine.snapshot, cfg, max_width)
                _render_hud(meter_lines, status_msg, max_width, hud_initialized)
                hud_initialized = True

                binding = cfg.active_binding
                ch = _poll_key()
                if ch:
                    if ch == "q":
                        break
                    elif ch == "b":
                        set_status("[BIND] Press any Hall Effect key firmly (locks automatically)...", ttl=0)
                        _render_hud(meter_lines, status_msg, max_width, hud_initialized)
                        ok, msg = engine.bind_key(duration_sec=10.0, auto_lock_delta=SMART_BIND_AUTO_LOCK_DELTA)
                        if ok:
                            cfg.save()
                        set_status(f"[BIND] {msg}", ttl=6.0)
                    elif ch == "l":
                        set_status("[MIDI] Sending Learn Sweep (0 -> 127 -> 0)...", ttl=0)
                        _render_hud(meter_lines, status_msg, max_width, hud_initialized)
                        engine.trigger_learn_sweep()
                        set_status("[MIDI] Learn Sweep sent (0 -> 127 -> 0).")
                    elif ch == "c":
                        set_status("[CALIBRATION] Press switch ALL THE WAY DOWN & release (4s)...", ttl=0)
                        _render_hud(meter_lines, status_msg, max_width, hud_initialized)
                        ok, msg = engine.calibrate_range(duration_sec=4.0)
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
                            "[CONFIG] Reset all settings to defaults & re-bind? Press [Y] to confirm...",
                            ttl=0,
                        )
                        _render_hud(meter_lines, status_msg, max_width, hud_initialized)
                        confirm = _read_key_blocking()
                        if confirm == "y":
                            AppConfig.delete()
                            engine.release_active_midi()
                            cfg.reset_to_defaults()
                            engine.reset_state_after_config_reset()
                            engine.connect_midi()
                            smooth_idx = 1
                            set_status("[CONFIG] Reset! Press any Hall Effect key firmly to bind...", ttl=0)
                            _render_hud(
                                _format_meter_lines(engine.snapshot, cfg, max_width),
                                status_msg,
                                max_width,
                                hud_initialized,
                            )
                            ok, msg = engine.bind_key(duration_sec=10.0, auto_lock_delta=SMART_BIND_AUTO_LOCK_DELTA)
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
        saved = True
        try:
            engine.stop()
        finally:
            try:
                cfg.save()
            except OSError as exc:
                saved = False
                print(f"[WARN] Failed to save config: {exc}", file=sys.stderr)
        print("Saved config and exited cleanly." if saved else "Exited cleanly (config save failed).")
    return 0
