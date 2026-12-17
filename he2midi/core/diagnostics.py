"""Headless formatting helpers, diagnostic banners, system diagnostics, and privacy-sanitized HID capture."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import platform as py_platform
import sys
import time
from typing import Any, Callable, Literal, Sequence

from .. import __version__
from .config import AppConfig, DeviceBindingRef, get_config_path
from .inputs.base import (
    DeviceStatus,
    InputDeviceDescriptor,
    TransportMode,
)
from .inputs.hardware_db import KEYCHRON_CUSTOM_FW_URL, lookup_hardware
from .inputs.hid_protocols import HID_PROTOCOL_ADAPTERS
from .inputs.hid_transport import HidApiTransport, HidDeviceInfo, HidTransport
from .inputs.keycodes import format_key_label
from .inputs.manager import DeviceManager
from .midi.base import MidiOutputBackend

BannerSeverity = Literal["info", "warning", "error"]

_PROTOCOL_DISPLAY_NAMES: dict[str, str] = {
    "wooting_v2": "Wooting v2",
    "wooting_v1": "Wooting v1",
    "sayo_v2": "Sayo v2",
    "drunkdeer": "DrunkDeer",
    "nuphy": "NuPhy",
    "keychron": "Keychron",
    "madlions": "Madlions",
    "razer_hid": "Razer HID",
    "wooting_sdk": "Wooting SDK",
    "xinput": "XInput",
    "dinput": "DirectInput",
    "evdev": "evdev",
    "diagnostic": "Diagnostic",
}

_BACKEND_TIER_FALLBACK: dict[str, int] = {
    "hid": 1,
    "wooting_sdk": 2,
    "gamepad_win": 3,
    "gamepad_evdev": 3,
}


@dataclass(frozen=True)
class DiagnosticBanner:
    """Actionable diagnostic banner rendered by GUI or printed by CLI."""

    severity: BannerSeverity
    status: DeviceStatus
    title: str
    message: str
    action_label: str = ""
    action_url: str = ""
    can_reconnect: bool = False


def infer_backend_tier(backend: str, explicit_tier: int = 0) -> int:
    if explicit_tier > 0:
        return explicit_tier
    return _BACKEND_TIER_FALLBACK.get(backend, 0)


def protocol_display_name(protocol_id: str, backend: str = "") -> str:
    if protocol_id and protocol_id in _PROTOCOL_DISPLAY_NAMES:
        return _PROTOCOL_DISPLAY_NAMES[protocol_id]
    if protocol_id:
        return protocol_id.replace("_", " ").title()
    if backend == "hid":
        return "Direct HID"
    if backend == "wooting_sdk":
        return "Wooting SDK"
    if backend in ("gamepad_win", "gamepad_evdev"):
        return "Gamepad"
    return "Input"


def format_tier_badge(
    backend: str,
    protocol_id: str,
    *,
    tier: int = 0,
    transport_mode: TransportMode | str | None = None,
    ascii_only: bool = False,
) -> str:
    """Format a concise protocol/tier badge such as 'Tier 1 · Wooting v2 (Push)'."""
    resolved_tier = infer_backend_tier(backend, explicit_tier=tier)
    proto_label = protocol_display_name(protocol_id, backend)
    parts: list[str] = []
    if resolved_tier > 0:
        parts.append(f"Tier {resolved_tier}")
    if proto_label:
        parts.append(proto_label)

    sep = " | " if ascii_only else " · "
    badge = sep.join(parts) if parts else "Disconnected"
    mode_str = transport_mode.value if isinstance(transport_mode, TransportMode) else str(transport_mode or "")
    if mode_str in ("push", "polled"):
        badge = f"{badge} ({mode_str.capitalize()})"
    return badge


def format_travel_readout(
    normalized_travel: float,
    raw_value: float,
    raw_unit: str,
    *,
    ascii_only: bool = False,
    fixed_width: bool = False,
) -> str:
    """Unit-aware travel readout: shows '%' always and 'µm' only when raw_unit == 'um'."""
    clamped = max(0.0, min(1.0, float(normalized_travel)))
    pct = int(round(clamped * 100))
    if raw_unit == "um":
        unit_text = "um" if ascii_only else "µm"
        if fixed_width:
            return f"{pct:3d}% ({raw_value:4.0f} {unit_text})"
        return f"{pct}% ({raw_value:.0f} {unit_text})"
    if fixed_width:
        return f"{pct:3d}%"
    return f"{pct}%"


def format_device_key_summary(
    *,
    connected: bool,
    device_name: str,
    key_label: str,
    source: DeviceBindingRef | None = None,
    status: DeviceStatus = DeviceStatus.DISCONNECTED,
) -> str:
    """Format the primary device + key headline, e.g. 'Wooting 60HE · Left Ctrl'."""
    resolved_key = key_label or (
        (source.key_label or format_key_label(source.key_id)) if source is not None else ""
    )
    resolved_dev = device_name or (source.device_name if source is not None else "")

    if connected:
        if resolved_dev and resolved_key:
            base = f"{resolved_dev} · {resolved_key}"
        elif resolved_dev:
            base = f"{resolved_dev} · No key bound"
        elif resolved_key:
            base = resolved_key
        else:
            base = "Connected · No key bound"

        if source is not None and source.use_custom_range and source.raw_max > source.raw_min:
            if source.raw_unit == "um":
                return f"{base} (cal {source.raw_min:.0f}–{source.raw_max:.0f} µm)"
            return f"{base} (cal {source.raw_min:.2f}–{source.raw_max:.2f})"
        return base

    if status == DeviceStatus.BUSY_IN_USE:
        return f"{resolved_dev or 'Input device'} · Busy (in use)"
    if status == DeviceStatus.NEEDS_VENDOR_SOFTWARE:
        return f"{resolved_dev or 'Razer keyboard'} · Waiting for Synapse"
    if status == DeviceStatus.UNSUPPORTED_HARDWARE:
        return f"{resolved_dev or 'Input device'} · Unsupported hardware"
    if status == DeviceStatus.PERMISSION_DENIED:
        return f"{resolved_dev or 'Input device'} · Permission denied"
    if resolved_dev and resolved_key:
        return f"{resolved_dev} · {resolved_key} (disconnected)"
    if resolved_key:
        return f"{resolved_key} (disconnected)"
    return "No input bound / disconnected"


def build_diagnostic_banner(
    status: DeviceStatus,
    message: str,
    *,
    device_name: str = "",
    vendor_id: int = 0,
    product_id: int = 0,
    platform: str | None = None,
) -> DiagnosticBanner | None:
    """Build an actionable DiagnosticBanner for non-ready device states."""
    if status in (DeviceStatus.READY, DeviceStatus.DISCONNECTED):
        return None

    hw = lookup_hardware(vendor_id, product_id, platform=platform) if vendor_id else None
    clean_msg = (message or "").strip()
    if not clean_msg and hw is not None:
        clean_msg = hw.status_message

    if status == DeviceStatus.BUSY_IN_USE:
        return DiagnosticBanner(
            severity="warning",
            status=status,
            title="Device Busy",
            message=clean_msg
            or (
                f"{device_name or 'Device'} is busy in another app or WebHID tab. "
                "Close the keyboard configurator tab and click Reconnect."
            ),
            action_label="Reconnect",
            can_reconnect=True,
        )

    if status == DeviceStatus.NEEDS_VENDOR_SOFTWARE:
        return DiagnosticBanner(
            severity="warning",
            status=status,
            title="Vendor Software Required",
            message=clean_msg
            or (
                f"{device_name or 'Razer keyboard'} detected — install and start Razer Synapse "
                "on Windows to enable analog output, then click Reconnect."
            ),
            action_label="Reconnect",
            can_reconnect=True,
        )

    if status == DeviceStatus.POLLING_STOCK_WARNING:
        help_url = hw.help_url if (hw is not None and hw.help_url) else KEYCHRON_CUSTOM_FW_URL
        return DiagnosticBanner(
            severity="info",
            status=status,
            title="Stock Polled Firmware",
            message=clean_msg
            or (
                f"{device_name or 'Keyboard'} is running stock polled firmware. "
                "For lowest latency, consider AnalogSense custom QMK push firmware."
            ),
            action_label="Custom Firmware",
            action_url=help_url,
            can_reconnect=False,
        )

    if status == DeviceStatus.PERMISSION_DENIED:
        return DiagnosticBanner(
            severity="error",
            status=status,
            title="Permission Denied",
            message=clean_msg
            or "HID access denied. Check Linux udev rules or macOS Input Monitoring permissions.",
            action_label="Reconnect",
            can_reconnect=True,
        )

    if status == DeviceStatus.UNSUPPORTED_HARDWARE:
        return DiagnosticBanner(
            severity="error",
            status=status,
            title="Unsupported Hardware",
            message=clean_msg
            or f"{device_name or 'This keyboard'} does not expose raw per-key analog travel over HID.",
            action_label="",
            can_reconnect=False,
        )

    if status == DeviceStatus.ERROR:
        return DiagnosticBanner(
            severity="error",
            status=status,
            title="Device Error",
            message=clean_msg or f"Error communicating with {device_name or 'input device'}.",
            action_label="Reconnect",
            can_reconnect=True,
        )

    return None


_DIAGNOSTIC_PRIORITY: dict[DeviceStatus, int] = {
    DeviceStatus.BUSY_IN_USE: 1,
    DeviceStatus.NEEDS_VENDOR_SOFTWARE: 2,
    DeviceStatus.PERMISSION_DENIED: 3,
    DeviceStatus.ERROR: 4,
    DeviceStatus.POLLING_STOCK_WARNING: 5,
    DeviceStatus.UNSUPPORTED_HARDWARE: 6,
}


def select_primary_diagnostic(
    descriptors: Sequence[InputDeviceDescriptor],
    statuses: dict[str, tuple[DeviceStatus, str]],
    *,
    active_device_id: str = "",
    active_connected: bool = False,
    platform: str | None = None,
) -> DiagnosticBanner | None:
    """Pick the highest-priority actionable banner across active and discovered devices."""
    desc_by_id = {d.device_id: d for d in descriptors}

    # 1. Active bound device always takes precedence if it has a caveat/problem
    if active_device_id:
        st, msg = statuses.get(active_device_id, (DeviceStatus.DISCONNECTED, ""))
        desc = desc_by_id.get(active_device_id)
        if st == DeviceStatus.DISCONNECTED and desc is not None and desc.status != DeviceStatus.READY:
            st, msg = desc.status, desc.status_message
        banner = build_diagnostic_banner(
            st,
            msg,
            device_name=desc.product_name if desc else "",
            vendor_id=desc.vendor_id if desc else 0,
            product_id=desc.product_id if desc else 0,
            platform=platform,
        )
        if banner is not None:
            return banner

    # 2. Otherwise inspect all discovered devices for actionable warnings/caveats
    candidates: list[tuple[int, DiagnosticBanner]] = []
    seen_ids: set[str] = set()

    for desc in descriptors:
        seen_ids.add(desc.device_id)
        st, msg = statuses.get(desc.device_id, (desc.status, desc.status_message))
        # Don't spam an unrelated unsupported board banner if the user already has a healthy active HE device
        if active_connected and st == DeviceStatus.UNSUPPORTED_HARDWARE:
            continue
        banner = build_diagnostic_banner(
            st,
            msg or desc.status_message,
            device_name=desc.product_name,
            vendor_id=desc.vendor_id,
            product_id=desc.product_id,
            platform=platform,
        )
        if banner is not None:
            candidates.append((_DIAGNOSTIC_PRIORITY.get(st, 99), banner))

    for did, (st, msg) in statuses.items():
        if did in seen_ids:
            continue
        if active_connected and st == DeviceStatus.UNSUPPORTED_HARDWARE:
            continue
        banner = build_diagnostic_banner(st, msg, platform=platform)
        if banner is not None:
            candidates.append((_DIAGNOSTIC_PRIORITY.get(st, 99), banner))

    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def collect_devices_report(
    device_manager: DeviceManager,
    *,
    platform: str | None = None,
) -> list[dict[str, Any]]:
    """Discover all input devices across tiers and return structured serializable entries."""
    descriptors = device_manager.discover_all()
    statuses = device_manager.get_all_statuses()
    entries: list[dict[str, Any]] = []

    for desc in descriptors:
        st, msg = statuses.get(desc.device_id, (desc.status, desc.status_message))
        hw = lookup_hardware(desc.vendor_id, desc.product_id, platform=platform) if desc.vendor_id else None
        entries.append(
            {
                "backend": desc.backend,
                "tier": infer_backend_tier(desc.backend),
                "protocol_id": desc.protocol_id,
                "protocol_label": protocol_display_name(desc.protocol_id, desc.backend),
                "device_id": desc.device_id,
                "vendor_id": desc.vendor_id,
                "vendor_id_hex": f"0x{desc.vendor_id:04x}" if desc.vendor_id else "",
                "product_id": desc.product_id,
                "product_id_hex": f"0x{desc.product_id:04x}" if desc.product_id else "",
                "vendor_name": desc.vendor_name,
                "product_name": desc.product_name,
                "transport_mode": desc.transport_mode.value,
                "status": st.value,
                "status_message": msg or desc.status_message,
                "is_precalibrated": desc.is_precalibrated,
                "raw_unit": desc.raw_unit,
                "key_count_hint": desc.key_count_hint,
                "support_level": hw.support_level if hw is not None else "",
                "help_url": hw.help_url if hw is not None else "",
            }
        )
    return entries


def collect_diagnostics_report(
    device_manager: DeviceManager,
    midi: MidiOutputBackend,
    *,
    hid_transport: HidTransport | None = None,
    config_path: Path | None = None,
    platform: str | None = None,
) -> dict[str, Any]:
    """Collect a complete system & hardware diagnostic report for `he2midi-cli diagnose`."""
    plat = platform if platform is not None else sys.platform
    cfg_path = config_path if config_path is not None else get_config_path()
    cfg, cfg_existed = AppConfig.load(cfg_path)

    midi_ports: list[dict[str, Any]] = []
    midi_error = ""
    try:
        for port in midi.list_ports():
            midi_ports.append(
                {
                    "port_id": port.port_id,
                    "name": port.name,
                    "is_virtual": port.is_virtual,
                }
            )
    except Exception as exc:
        midi_error = str(exc)

    has_virtual_midi = midi.supports_virtual_port or any(
        "loopmidi" in p["name"].lower() or "he2midi" in p["name"].lower() for p in midi_ports
    )

    devices = collect_devices_report(device_manager, platform=plat)

    sdk_backend = device_manager.get_backend("wooting_sdk")
    if sdk_backend is None:
        wooting_sdk_info: dict[str, Any] = {
            "enabled": False,
            "probed": False,
            "available": False,
            "initialised": False,
            "library_path": "",
            "error": "",
        }
    else:
        status_fn = getattr(sdk_backend, "status_summary", None)
        summary = status_fn() if callable(status_fn) else {}
        wooting_sdk_info = {
            "enabled": True,
            "probed": bool(summary.get("probed", False)),
            "available": bool(summary.get("available", False)),
            "initialised": bool(summary.get("initialised", False)),
            "library_path": str(summary.get("library_path", "")),
            "error": str(summary.get("error", "")),
        }

    transport = hid_transport if hid_transport is not None else HidApiTransport()
    hidapi_ok = True
    hidapi_error = ""
    raw_hid_count = 0
    vendor_hid_interfaces: list[dict[str, Any]] = []
    try:
        raw_hid = transport.enumerate()
        raw_hid_count = len(raw_hid)
        for info in raw_hid:
            if info.usage_page >= 0xFF00:
                vendor_hid_interfaces.append(
                    {
                        "vendor_id": f"0x{info.vendor_id:04x}",
                        "product_id": f"0x{info.product_id:04x}",
                        "usage_page": f"0x{info.usage_page:04x}",
                        "usage": f"0x{info.usage:04x}",
                        "interface_number": info.interface_number,
                        "manufacturer": info.manufacturer_string,
                        "product": info.product_string,
                    }
                )
    except Exception as exc:
        hidapi_ok = False
        hidapi_error = str(exc)

    warnings: list[str] = []
    if not hidapi_ok:
        warnings.append(f"hidapi failed to enumerate HID devices: {hidapi_error}")
    if not has_virtual_midi:
        warnings.append(
            "No loopMIDI / virtual MIDI port found. Install and open loopMIDI on Windows to route MIDI CC to your DAW."
        )
    if not devices:
        warnings.append("No supported Hall Effect keyboard, keypad, or Gamepad input devices detected.")
    for dev in devices:
        if dev["status"] != DeviceStatus.READY.value and dev["status_message"]:
            warnings.append(f"{dev['product_name']} [{dev['status']}]: {dev['status_message']}")

    return {
        "version": __version__,
        "platform": plat,
        "os_release": py_platform.platform(),
        "python_version": py_platform.python_version(),
        "registered_hid_protocols": [a.protocol_id for a in HID_PROTOCOL_ADAPTERS],
        "config": {
            "path": str(cfg_path),
            "exists": cfg_existed,
            "version": cfg.config_version,
            "active_binding_id": cfg.active_binding_id,
            "bound_key": cfg.active_binding.source.key_label or format_key_label(cfg.active_binding.source.key_id),
            "bound_device": cfg.active_binding.source.device_name,
        },
        "midi": {
            "supports_virtual_port": midi.supports_virtual_port,
            "has_virtual_or_loopmidi": has_virtual_midi,
            "ports": midi_ports,
            "error": midi_error,
        },
        "hid": {
            "ok": hidapi_ok,
            "error": hidapi_error,
            "total_interfaces": raw_hid_count,
            "vendor_interfaces": vendor_hid_interfaces,
        },
        "wooting_sdk": wooting_sdk_info,
        "devices": devices,
        "warnings": warnings,
    }


def parse_usb_hex_id(raw: str) -> int:
    """Parse a USB VID/PID/UsagePage hex identifier such as '0x31e3', '31e3', or '8089'."""
    text = raw.strip().lower()
    if not text:
        raise ValueError("Empty USB hex identifier")
    val = int(text, 16)
    if val < 0 or val > 0xFFFF:
        raise ValueError(f"USB hex identifier out of 16-bit range: {raw!r}")
    return val


def _select_capture_interface(
    candidates: Sequence[HidDeviceInfo],
    *,
    usage_page: int | None = None,
    interface_number: int | None = None,
) -> HidDeviceInfo | None:
    """Pick the best HID interface to capture from filtered enumeration results."""
    pool = list(candidates)
    if usage_page is not None:
        pool = [d for d in pool if d.usage_page == usage_page]
    if interface_number is not None:
        pool = [d for d in pool if d.interface_number == interface_number]
    if not pool:
        return None

    # 1. Prefer an interface matched by any registered analog protocol adapter
    for info in pool:
        for adapter in HID_PROTOCOL_ADAPTERS:
            if adapter.match(info) is not None:
                return info

    # 2. Otherwise prefer a vendor-defined HID usage page (>= 0xFF00)
    for info in pool:
        if info.usage_page >= 0xFF00:
            return info

    # 3. Fallback to first matching interface
    return pool[0]


def sanitize_hid_device_record(info: HidDeviceInfo, synthetic_path: str = "capture://hid0") -> dict[str, Any]:
    """Build a privacy-sanitized JSONL 'device' metadata record (strips OS path and serial number)."""
    return {
        "type": "device",
        "path": synthetic_path,
        "vendor_id": int(info.vendor_id),
        "product_id": int(info.product_id),
        "usage_page": int(info.usage_page),
        "usage": int(info.usage),
        "interface_number": int(info.interface_number),
        "manufacturer": info.manufacturer_string,
        "product": info.product_string,
        "serial": "REDACTED" if info.serial_number.strip() else "",
    }


@dataclass(frozen=True)
class CaptureResult:
    out_path: Path
    device_record: dict[str, Any]
    packet_count: int
    duration_sec: float


def capture_hid_jsonl(
    *,
    vendor_id: int,
    out_path: Path,
    product_id: int = 0,
    usage_page: int | None = None,
    interface_number: int | None = None,
    duration_sec: float = 5.0,
    max_packets: int = 5000,
    report_size: int = 64,
    transport: HidTransport | None = None,
    clock: Callable[[], float] = time.perf_counter,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> CaptureResult:
    """Capture raw read-only HID input reports into a privacy-sanitized JSONL fixture file."""
    hid_transport = transport if transport is not None else HidApiTransport()
    candidates = hid_transport.enumerate(vendor_id=vendor_id, product_id=product_id)
    target = _select_capture_interface(
        candidates,
        usage_page=usage_page,
        interface_number=interface_number,
    )
    if target is None:
        detail = f"VID 0x{vendor_id:04x}"
        if product_id:
            detail += f" PID 0x{product_id:04x}"
        if usage_page is not None:
            detail += f" UsagePage 0x{usage_page:04x}"
        if interface_number is not None:
            detail += f" Interface {interface_number}"
        raise RuntimeError(f"No matching HID interface found for {detail}.")

    device_record = sanitize_hid_device_record(target)
    records: list[dict[str, Any]] = [device_record]

    handle = hid_transport.open_path(target.path)
    packet_count = 0
    start_ts = clock()
    deadline = start_ts + max(0.05, float(duration_sec))
    try:
        try:
            handle.set_nonblocking(True)
        except Exception:
            pass

        while clock() < deadline and packet_count < max_packets:
            raw = handle.read(report_size, timeout_ms=5)
            if raw:
                t_ms = round(max(0.0, (clock() - start_ts) * 1000.0), 3)
                records.append(
                    {
                        "type": "rx",
                        "t_ms": t_ms,
                        "packets": [bytes(raw).hex()],
                    }
                )
                packet_count += 1
            else:
                sleep_fn(0.002)
    finally:
        try:
            handle.close()
        except Exception:
            pass

    elapsed = max(0.0, clock() - start_ts)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8") as fh:
        for rec in records:
            fh.write(json.dumps(rec, separators=(",", ":")) + "\n")

    return CaptureResult(
        out_path=out_path,
        device_record=device_record,
        packet_count=packet_count,
        duration_sec=elapsed,
    )
