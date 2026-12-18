"""Configuration management, v1/v2 -> v3 migration, and built-in presets for he2midi."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from typing import Any, TypeVar

T = TypeVar("T")

_XINPUT_AXES = ("lt", "rt", "lx", "ly", "rx", "ry")
_DINPUT_AXES = ("x", "y", "z", "r", "u", "v")


def _from_dict(cls: type[T], raw: dict[str, Any] | None) -> T:
    """Tolerant dataclass loader: ignores unknown keys instead of crashing AppConfig.load()."""
    if not isinstance(raw, dict):
        return cls()
    valid = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in raw.items() if k in valid})


def _get_legacy_posix_config_path() -> Path:
    return Path.home() / ".he2midi" / "config.json"


def get_config_path() -> Path:
    """Return cross-platform config.json path.

    Priority:
      1. Portable config.json next to frozen executable (or CWD when running from source).
      2. Windows: %APPDATA%/he2midi/config.json
      3. macOS: ~/Library/Application Support/he2midi/config.json
      4. Linux/POSIX: ${XDG_CONFIG_HOME:-~/.config}/he2midi/config.json
    """
    if getattr(sys, "frozen", False):
        exe_portable = Path(sys.executable).resolve().parent / "config.json"
        if exe_portable.exists():
            return exe_portable
    else:
        cwd_portable = Path("config.json")
        if cwd_portable.exists():
            return cwd_portable

    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "he2midi" / "config.json"
        return Path.home() / ".he2midi" / "config.json"

    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "he2midi" / "config.json"

    xdg_home = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg_home) if xdg_home else (Path.home() / ".config")
    return base / "he2midi" / "config.json"


@dataclass
class DeviceBindingRef:
    backend: str = "auto"           # "auto", "hid", "wooting_sdk", "gamepad_win", "gamepad_evdev"
    protocol_id: str = ""           # e.g. "wooting_v2", "sayo_v2", "drunkdeer", "xinput"
    device_id: str = ""             # Stable device key, e.g. "hid:31e3:1312:SN001"
    vendor_id: int | None = None
    product_id: int | None = None
    device_name: str = ""           # Display fallback when device is unplugged
    key_id: str = ""                # Canonical KeyId string, e.g. "hid:07:e0", "vendor:sayo:0"
    key_label: str = ""             # Human-readable label, e.g. "Left Ctrl", "Sayo Key 1"
    raw_min: float = 0.0            # Used for custom calibration / non-precalibrated axes
    raw_max: float = 1.0
    raw_unit: str = "norm"          # "norm" | "um" | "u8" | "u10" | "axis"
    use_custom_range: bool = False  # False for precalibrated HE keyboards; True after manual range cal


@dataclass
class DspConfig:
    deadzone_start: float = 0.05     # 5% top deadzone
    deadzone_end: float = 0.05       # 5% bottom deadzone
    curve: str = "linear"            # "linear", "exp", "log", "s_curve"
    curve_strength: float = 2.0
    smoothing_ms: float = 8.0        # EMA smoothing time constant
    release_damping_ms: float = 0.0  # Optional slew rate on release
    spike_filter: bool = False       # Optional 3-sample median filter for noisy polled boards
    max_midi_hz: float = 250.0       # Rate limiter (exact cc_min/cc_max endpoints always bypass)
    invert: bool = False
    cc_min: int = 0
    cc_max: int = 127
    mode: str = "continuous"         # "continuous", "latch"
    gate_enabled: bool = False
    gate_cc: int = 12
    gate_threshold: float = 0.05
    gate_holdoff_ms: float = 250.0


@dataclass
class MidiTargetConfig:
    channel: int = 1                 # 1-16
    cc_number: int = 11              # 0-127


@dataclass
class BindingConfig:
    id: str = "primary"
    name: str = "Expression"
    enabled: bool = True
    source: DeviceBindingRef = field(default_factory=DeviceBindingRef)
    dsp: DspConfig = field(default_factory=DspConfig)
    midi: MidiTargetConfig = field(default_factory=MidiTargetConfig)


@dataclass
class MidiOutputConfig:
    port_name: str = ""              # Empty = auto-pick loopMIDI (Win) or open virtual port (Linux/macOS)
    virtual_port_name: str = "he2midi"


@dataclass
class BackendConfig:
    enable_direct_hid: bool = True
    enable_wooting_sdk: bool = True  # Probed only if user already has SDK installed
    enable_gamepad_fallback: bool = True
    engine_tick_hz: int = 500


@dataclass
class UiConfig:
    theme: str = "system"            # "system", "dark", "light"


PRESETS: dict[str, dict[str, Any]] = {
    "Linear CC (CC#11)": {
        "cc_number": 11,
        "curve": "linear",
        "smoothing_ms": 6.0,
        "deadzone_start": 0.05,
        "deadzone_end": 0.05,
        "invert": False,
        "mode": "continuous",
        "gate_enabled": False,
    },
    "Expression (Exp, CC#11)": {
        "cc_number": 11,
        "curve": "exp",
        "smoothing_ms": 8.0,
        "deadzone_start": 0.05,
        "deadzone_end": 0.05,
        "invert": False,
        "mode": "continuous",
        "gate_enabled": False,
    },
    "Mod Wheel (CC#1)": {
        "cc_number": 1,
        "curve": "linear",
        "smoothing_ms": 8.0,
        "deadzone_start": 0.04,
        "deadzone_end": 0.04,
        "invert": False,
        "mode": "continuous",
        "gate_enabled": False,
    },
    "Volume Swell (Log, CC#7)": {
        "cc_number": 7,
        "curve": "log",
        "smoothing_ms": 14.0,
        "deadzone_start": 0.05,
        "deadzone_end": 0.05,
        "invert": False,
        "mode": "continuous",
        "gate_enabled": False,
    },
    "Wah + Auto-Gate (CC#11)": {
        "cc_number": 11,
        "curve": "exp",
        "smoothing_ms": 8.0,
        "deadzone_start": 0.05,
        "deadzone_end": 0.05,
        "invert": False,
        "mode": "continuous",
        "gate_enabled": True,
        "gate_cc": 12,
    },
}


def _map_legacy_input(raw_input: dict[str, Any] | None) -> DeviceBindingRef:
    """Convert v1/v2 InputConfig dict into a v3 DeviceBindingRef."""
    if not isinstance(raw_input, dict):
        return DeviceBindingRef()

    backend = str(raw_input.get("backend", "auto") or "auto")
    device_id = str(raw_input.get("device_id", "") or "")
    ch = int(raw_input.get("channel_index", 0) or 0)
    raw_min = float(raw_input.get("raw_min", 0.0))
    raw_max = float(raw_input.get("raw_max", 1.0))
    has_range = raw_max > raw_min

    if backend == "sayo_hid":
        return DeviceBindingRef(
            backend="hid",
            protocol_id="sayo_v2",
            device_id=device_id,
            key_id=f"vendor:sayo:{ch}",
            key_label=f"Sayo Key {ch + 1}",
            raw_min=raw_min,
            raw_max=raw_max,
            raw_unit="um",
            use_custom_range=has_range,
        )

    if backend == "gamepad":
        if ch < 100:
            ctrl = max(0, ch // 6)
            axis = _XINPUT_AXES[ch % 6]
            key_id = f"gamepad:xinput:{ctrl}:{axis}"
            key_label = f"XInput {ctrl + 1} · {axis.upper()}"
            protocol_id = "xinput"
        else:
            offset = ch - 100
            ctrl = max(0, offset // 6)
            axis = _DINPUT_AXES[offset % 6]
            key_id = f"gamepad:dinput:{ctrl}:{axis}"
            key_label = f"Joystick {ctrl + 1} · {axis.upper()}"
            protocol_id = "dinput"
        return DeviceBindingRef(
            backend="gamepad_win",
            protocol_id=protocol_id,
            device_id=device_id,
            key_id=key_id,
            key_label=key_label,
            raw_min=raw_min,
            raw_max=raw_max,
            raw_unit="axis",
            use_custom_range=has_range,
        )

    return DeviceBindingRef(
        backend="auto",
        device_id=device_id,
        key_id="",
        raw_min=raw_min,
        raw_max=raw_max,
        raw_unit="norm",
        use_custom_range=False,
    )


def _migrate_legacy_to_v3(data: dict[str, Any]) -> "AppConfig":
    """Losslessly migrate a v1 or v2 config dictionary to v3 AppConfig."""
    raw_midi = data.get("midi") if isinstance(data.get("midi"), dict) else {}
    raw_dsp = data.get("dsp") if isinstance(data.get("dsp"), dict) else {}
    raw_ui = data.get("ui") if isinstance(data.get("ui"), dict) else {}
    raw_input = data.get("input") if isinstance(data.get("input"), dict) else {}

    source = _map_legacy_input(raw_input)
    dsp = _from_dict(DspConfig, raw_dsp)
    midi_target = MidiTargetConfig(
        channel=max(1, min(16, int(raw_midi.get("channel", 1)))),
        cc_number=max(0, min(127, int(raw_midi.get("cc_number", 11)))),
    )
    midi_out = MidiOutputConfig(
        port_name=str(raw_midi.get("port_name", "") or ""),
    )
    ui = _from_dict(UiConfig, raw_ui)

    binding = BindingConfig(
        id="primary",
        name="Expression",
        enabled=True,
        source=source,
        dsp=dsp,
        midi=midi_target,
    )
    return AppConfig(
        config_version=3,
        midi=midi_out,
        backends=BackendConfig(),
        bindings=[binding],
        active_binding_id="primary",
        ui=ui,
    )


def _parse_binding(raw: Any) -> BindingConfig:
    if not isinstance(raw, dict):
        return BindingConfig()
    return BindingConfig(
        id=str(raw.get("id", "primary") or "primary"),
        name=str(raw.get("name", "Expression") or "Expression"),
        enabled=bool(raw.get("enabled", True)),
        source=_from_dict(DeviceBindingRef, raw.get("source")),
        dsp=_from_dict(DspConfig, raw.get("dsp")),
        midi=_from_dict(MidiTargetConfig, raw.get("midi")),
    )


@dataclass
class AppConfig:
    config_version: int = 3
    midi: MidiOutputConfig = field(default_factory=MidiOutputConfig)
    backends: BackendConfig = field(default_factory=BackendConfig)
    bindings: list[BindingConfig] = field(default_factory=lambda: [BindingConfig()])
    active_binding_id: str = "primary"
    ui: UiConfig = field(default_factory=UiConfig)

    # Non-serialized migration state (used to write .v{old}.bak.json on first save)
    _migrated_from_version: int | None = field(default=None, init=False, repr=False, compare=False)
    _legacy_raw_json: str | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def active_binding(self) -> BindingConfig:
        """Return the currently active key-to-CC binding (always at least one)."""
        if not self.bindings:
            self.bindings.append(BindingConfig())
        for b in self.bindings:
            if b.id == self.active_binding_id:
                return b
        self.active_binding_id = self.bindings[0].id
        return self.bindings[0]

    def to_dict(self) -> dict[str, Any]:
        """Serialize AppConfig cleanly without internal migration fields."""
        return {
            "config_version": self.config_version,
            "midi": asdict(self.midi),
            "backends": asdict(self.backends),
            "bindings": [asdict(b) for b in self.bindings],
            "active_binding_id": self.active_binding_id,
            "ui": asdict(self.ui),
        }

    def save(self, path: Path | None = None) -> Path:
        target = path or get_config_path()
        target.parent.mkdir(parents=True, exist_ok=True)

        # If loaded via legacy migration, preserve a backup of the original file once
        migrated_backup = (
            self._migrated_from_version is not None and self._legacy_raw_json is not None
        )
        if migrated_backup:
            backup = target.with_name(f"{target.stem}.v{self._migrated_from_version}.bak{target.suffix}")
            if not backup.exists():
                backup.write_text(self._legacy_raw_json or "", encoding="utf-8")

        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=target.parent,
                prefix=f".{target.name}.",
                suffix=".tmp",
                delete=False,
            ) as fh:
                tmp_path = Path(fh.name)
                json.dump(self.to_dict(), fh, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            for attempt in range(5):
                try:
                    os.replace(tmp_path, target)
                    break
                except OSError as exc:
                    if getattr(exc, "winerror", None) not in (5, 32) or attempt == 4:
                        raise
                    time.sleep(0.015)
            tmp_path = None
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

        if migrated_backup:
            self._migrated_from_version = None
            self._legacy_raw_json = None
        return target

    @classmethod
    def delete(cls, path: Path | None = None) -> bool:
        """Delete the config file from disk if it exists. Returns True if removed."""
        target = path or get_config_path()
        if target.exists():
            target.unlink()
            return True
        return False

    def reset_to_defaults(self) -> None:
        """Reset all bindings, DSP, MIDI, backend, and UI settings to factory defaults."""
        self.config_version = 3
        self.midi = MidiOutputConfig()
        self.backends = BackendConfig()
        self.bindings = [BindingConfig()]
        self.active_binding_id = "primary"
        self.ui = UiConfig()

    def apply_preset(self, preset_name: str) -> bool:
        """Apply a named built-in preset to the active binding's DSP and MIDI settings."""
        preset = PRESETS.get(preset_name)
        if not preset:
            return False
        binding = self.active_binding
        if "cc_number" in preset:
            binding.midi.cc_number = int(preset["cc_number"])
        for key in (
            "curve",
            "smoothing_ms",
            "deadzone_start",
            "deadzone_end",
            "invert",
            "mode",
            "gate_enabled",
            "gate_cc",
        ):
            if key in preset:
                setattr(binding.dsp, key, preset[key])
        return True

    @classmethod
    def load(cls, path: Path | None = None) -> tuple["AppConfig", bool]:
        """Load config from disk, migrating v1/v2 losslessly to v3. Returns (config, existed)."""
        target = path or get_config_path()
        if not target.exists():
            # On Linux/POSIX, fall back to reading legacy ~/.he2midi/config.json if present
            if path is None and sys.platform not in ("win32", "darwin"):
                legacy_posix = _get_legacy_posix_config_path()
                if legacy_posix.exists():
                    target = legacy_posix
                else:
                    return cls(), False
            else:
                return cls(), False

        try:
            raw_text = target.read_text(encoding="utf-8")
            data: Any = json.loads(raw_text)
            if not isinstance(data, dict):
                return cls(), False

            version = int(data.get("config_version", 1))
            if version < 3:
                migrated = _migrate_legacy_to_v3(data)
                migrated._migrated_from_version = version
                migrated._legacy_raw_json = raw_text
                return migrated, True

            raw_bindings = data.get("bindings")
            if isinstance(raw_bindings, list) and raw_bindings:
                bindings = [_parse_binding(item) for item in raw_bindings]
            else:
                bindings = [BindingConfig()]

            active_id = str(data.get("active_binding_id", bindings[0].id) or bindings[0].id)
            cfg = cls(
                config_version=3,
                midi=_from_dict(MidiOutputConfig, data.get("midi")),
                backends=_from_dict(BackendConfig, data.get("backends")),
                bindings=bindings,
                active_binding_id=active_id,
                ui=_from_dict(UiConfig, data.get("ui")),
            )
            return cfg, True
        except Exception:
            return cls(), False
