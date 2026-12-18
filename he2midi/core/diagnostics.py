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


_BACKEND_DISPLAY_NAMES: dict[str, str] = {
    "hid": "Direct HID",
    "wooting_sdk": "Wooting SDK",
    "gamepad_win": "Gamepad",
    "gamepad_evdev": "Gamepad",
}

_DISCONNECTED_STATUS_SUMMARY: dict[DeviceStatus, tuple[str, str]] = {
    DeviceStatus.BUSY_IN_USE: ("Input device", "Busy (in use)"),
    DeviceStatus.NEEDS_VENDOR_SOFTWARE: ("Razer keyboard", "Waiting for Synapse"),
    DeviceStatus.UNSUPPORTED_HARDWARE: ("Input device", "Unsupported hardware"),
    DeviceStatus.PERMISSION_DENIED: ("Input device", "Permission denied"),
}

# (severity, title, default_dev, default_message_template, action_label, can_reconnect)
_BANNER_SPECS: dict[DeviceStatus, tuple[BannerSeverity, str, str, str, str, bool]] = {
    DeviceStatus.BUSY_IN_USE: (
        "warning",
        "Device Busy",
        "Device",
        "{dev} is busy in another app or WebHID tab. Close the keyboard configurator tab and click Reconnect.",
        "Reconnect",
        True,
    ),
    DeviceStatus.NEEDS_VENDOR_SOFTWARE: (
        "warning",
        "Vendor Software Required",
        "Razer keyboard",
        "{dev} detected — install and start Razer Synapse on Windows to enable analog output, then click Reconnect.",
        "Reconnect",
        True,
    ),
    DeviceStatus.POLLING_STOCK_WARNING: (
        "info",
        "Stock Polled Firmware",
        "Keyboard",
        "{dev} is running stock polled firmware. For lowest latency, consider AnalogSense custom QMK push firmware.",
        "Custom Firmware",
        False,
    ),
    DeviceStatus.PERMISSION_DENIED: (
        "error",
        "Permission Denied",
        "Device",
        "HID access denied. Check Linux udev rules or macOS Input Monitoring permissions.",
        "Reconnect",
        True,
    ),
    DeviceStatus.UNSUPPORTED_HARDWARE: (
        "error",
        "Unsupported Hardware",
        "This keyboard",
        "{dev} does not expose raw per-key analog travel over HID.",
        "",
        False,
    ),
    DeviceStatus.ERROR: (
        "error",
        "Device Error",
        "input device",
        "Error communicating with {dev}.",
        "Reconnect",
        True,
    ),
}

_DIAGNOSTIC_PRIORITY: dict[DeviceStatus, int] = {
    DeviceStatus.BUSY_IN_USE: 1,
    DeviceStatus.NEEDS_VENDOR_SOFTWARE: 2,
    DeviceStatus.PERMISSION_DENIED: 3,
    DeviceStatus.ERROR: 4,
    DeviceStatus.POLLING_STOCK_WARNING: 5,
    DeviceStatus.UNSUPPORTED_HARDWARE: 6,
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
    return explicit_tier if explicit_tier > 0 else _BACKEND_TIER_FALLBACK.get(backend, 0)


def protocol_display_name(protocol_id: str, backend: str = "") -> str:
    if protocol_id:
        return _PROTOCOL_DISPLAY_NAMES.get(protocol_id) or protocol_id.replace("_", " ").title()
    return _BACKEND_DISPLAY_NAMES.get(backend, "Input")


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

    if status in _DISCONNECTED_STATUS_SUMMARY:
        default_dev, suffix = _DISCONNECTED_STATUS_SUMMARY[status]
        return f"{resolved_dev or default_dev} · {suffix}"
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
    spec = _BANNER_SPECS.get(status)
    if spec is None:
        return None

    severity, title, default_dev, msg_template, action_label, can_reconnect = spec
    hw = lookup_hardware(vendor_id, product_id, platform=platform) if vendor_id else None
    clean_msg = (message or "").strip() or (hw.status_message if hw is not None else "")
    action_url = (
        (hw.help_url if hw is not None and hw.help_url else KEYCHRON_CUSTOM_FW_URL)
        if status == DeviceStatus.POLLING_STOCK_WARNING
        else ""
    )
    return DiagnosticBanner(
        severity=severity,
        status=status,
        title=title,
        message=clean_msg or msg_template.format(dev=device_name or default_dev),
        action_label=action_label,
        action_url=action_url,
        can_reconnect=can_reconnect,
    )


def _descriptor_phys_key(desc: InputDeviceDescriptor | None) -> tuple[str, int, int, str] | None:
    if desc is None or desc.backend != "hid" or not desc.vendor_id or not desc.product_id:
        return None
    base_did = desc.device_id.partition("#")[0]
    parts = base_did.split(":", 3)
    tail = parts[3] if len(parts) == 4 else ""
    serial = "" if (tail.startswith("if") and tail[2:].lstrip("-").isdigit()) else tail
    return (desc.backend, desc.vendor_id, desc.product_id, serial)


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
    ready_phys_keys: set[tuple[str, int, int, str]] = set()
    for d in descriptors:
        eff_st = statuses.get(d.device_id, (d.status, ""))[0]
        if eff_st == DeviceStatus.READY:
            pkey = _descriptor_phys_key(d)
            if pkey is not None:
                ready_phys_keys.add(pkey)

    def _make_banner(st: DeviceStatus, msg: str, desc: InputDeviceDescriptor | None) -> DiagnosticBanner | None:
        return build_diagnostic_banner(
            st,
            msg or (desc.status_message if desc else ""),
            device_name=desc.product_name if desc else "",
            vendor_id=desc.vendor_id if desc else 0,
            product_id=desc.product_id if desc else 0,
            platform=platform,
        )

    # 1. Active bound device always takes precedence if it has a caveat/problem
    if active_device_id:
        st, msg = statuses.get(active_device_id, (DeviceStatus.DISCONNECTED, ""))
        desc = desc_by_id.get(active_device_id)
        if st == DeviceStatus.DISCONNECTED and desc is not None and desc.status != DeviceStatus.READY:
            st, msg = desc.status, desc.status_message
        banner = _make_banner(st, msg, desc)
        if banner is not None:
            return banner

    # 2. Inspect all discovered descriptors and any status-only entries uniformly
    all_ids = list(desc_by_id.keys()) + [did for did in statuses if did not in desc_by_id]
    candidates: list[tuple[int, DiagnosticBanner]] = []
    for did in all_ids:
        desc = desc_by_id.get(did)
        fallback = (desc.status, desc.status_message) if desc is not None else (DeviceStatus.DISCONNECTED, "")
        st, msg = statuses.get(did, fallback)
        # Don't spam an unrelated unsupported board banner if the user already has a healthy active HE device
        if active_connected and st == DeviceStatus.UNSUPPORTED_HARDWARE:
            continue
        # Suppress sibling BUSY/NEEDS_VENDOR_SOFTWARE diagnostics when a sibling collection is READY
        if (
            st in (DeviceStatus.BUSY_IN_USE, DeviceStatus.NEEDS_VENDOR_SOFTWARE)
            and (pkey := _descriptor_phys_key(desc)) is not None
            and pkey in ready_phys_keys
        ):
            continue
        banner = _make_banner(st, msg, desc)
        if banner is not None:
            candidates.append((_DIAGNOSTIC_PRIORITY.get(st, 99), banner))

    return min(candidates, key=lambda item: item[0])[1] if candidates else None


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
    status_fn = getattr(sdk_backend, "status_summary", None) if sdk_backend is not None else None
    summary = status_fn() if callable(status_fn) else {}
    wooting_sdk_info: dict[str, Any] = {
        "enabled": sdk_backend is not None,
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
