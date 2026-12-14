"""Configuration management and built-in presets for he2midi."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


def get_config_path() -> Path:
    """Return config.json path (portable next to executable if present, else %APPDATA%)."""
    portable_path = Path("config.json")
    if portable_path.exists():
        return portable_path
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "he2midi" / "config.json"
    return Path.home() / ".he2midi" / "config.json"


@dataclass
class InputConfig:
    backend: str = "auto"  # "auto", "sayo_hid", "gamepad"
    device_id: str = ""
    channel_index: int = 0
    raw_min: float = 0.0
    raw_max: float = 1.0


@dataclass
class DspConfig:
    deadzone_start: float = 0.05  # 5% top deadzone
    deadzone_end: float = 0.05    # 5% bottom deadzone
    curve: str = "linear"         # "linear", "exp", "log", "s_curve"
    curve_strength: float = 2.0
    smoothing_ms: float = 8.0     # EMA smoothing time constant
    release_damping_ms: float = 0.0  # Optional slew rate on release
    invert: bool = False
    cc_min: int = 0
    cc_max: int = 127
    mode: str = "continuous"      # "continuous", "latch"
    gate_enabled: bool = False
    gate_cc: int = 12
    gate_threshold: float = 0.05
    gate_holdoff_ms: float = 250.0


@dataclass
class MidiConfig:
    port_name: str = ""           # Empty = auto-pick loopMIDI
    channel: int = 1              # 1-16
    cc_number: int = 11           # 11 = Expression


@dataclass
class UiConfig:
    theme: str = "system"         # "system", "dark", "light"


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


@dataclass
class AppConfig:
    config_version: int = 2
    input: InputConfig = field(default_factory=InputConfig)
    dsp: DspConfig = field(default_factory=DspConfig)
    midi: MidiConfig = field(default_factory=MidiConfig)
    ui: UiConfig = field(default_factory=UiConfig)

    def save(self, path: Path | None = None) -> Path:
        target = path or get_config_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("w", encoding="utf-8") as f:
            json.dump(asdict(self), f, indent=2)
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
        """Reset all input, DSP, MIDI, and UI settings in-place to factory defaults."""
        self.input = InputConfig()
        self.dsp = DspConfig()
        self.midi = MidiConfig()
        self.ui = UiConfig()

    def apply_preset(self, preset_name: str) -> bool:
        """Apply a named built-in preset to DSP and MIDI settings."""
        preset = PRESETS.get(preset_name)
        if not preset:
            return False
        if "cc_number" in preset:
            self.midi.cc_number = int(preset["cc_number"])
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
                setattr(self.dsp, key, preset[key])
        return True

    @classmethod
    def load(cls, path: Path | None = None) -> tuple["AppConfig", bool]:
        """Load config from disk. Returns (config, existed_on_disk)."""
        target = path or get_config_path()
        if not target.exists():
            return cls(), False
        try:
            with target.open("r", encoding="utf-8") as f:
                data: dict[str, Any] = json.load(f)
            if data.get("config_version", 1) < 2:
                return cls(), False
            return (
                cls(
                    config_version=data.get("config_version", 2),
                    input=InputConfig(**data.get("input", {})),
                    dsp=DspConfig(**data.get("dsp", {})),
                    midi=MidiConfig(**data.get("midi", {})),
                    ui=UiConfig(**data.get("ui", {})),
                ),
                True,
            )
        except Exception:
            return cls(), False
