"""Pedal DSP pipeline: calibration, deadzones, curves, smoothing, hysteresis, and gate CC."""

from __future__ import annotations

import math
from dataclasses import dataclass

from .config import DspConfig


@dataclass
class DspOutput:
    normalized_travel: float  # 0.0 - 1.0 linear physical switch travel (pre-curve)
    cc_value: int             # 0 - 127 (post-deadzone, curve, invert, smoothing)
    cc_changed: bool
    gate_value: int           # 0 or 127
    gate_changed: bool


class PedalDSP:
    """Transforms raw analog travel into smooth, jitter-free 0-127 MIDI CC."""

    def __init__(self, cfg: DspConfig) -> None:
        self.cfg = cfg
        self._ema_val: float = 0.0
        self._initialized: bool = False
        self._last_cc_float: float = 0.0
        self._last_cc_int: int = -1
        self._gate_active: bool = False
        self._last_above_gate_ts: float = 0.0
        self._latch_value: float = 0.0
        self._latch_armed: bool = True

    def reset(self) -> None:
        self._initialized = False
        self._last_cc_int = -1

    def process(self, raw_norm: float, dt: float, now: float) -> DspOutput:
        """Process a normalized 0.0-1.0 input sample and return MIDI CC + optional Gate CC."""
        physical_travel = max(0.0, min(1.0, raw_norm))
        x = physical_travel

        # 1. Top & Bottom Deadzones
        dz_start = max(0.0, min(0.45, self.cfg.deadzone_start))
        dz_end = max(0.0, min(0.45, self.cfg.deadzone_end))
        span = max(0.01, 1.0 - dz_start - dz_end)
        x = max(0.0, min(1.0, (x - dz_start) / span))

        # 2. EMA Smoothing + Optional Release Damping
        if not self._initialized:
            self._ema_val = x
            self._initialized = True
        else:
            if self.cfg.smoothing_ms > 0.1 and dt > 0:
                alpha = 1.0 - math.exp(-dt / (self.cfg.smoothing_ms / 1000.0))
                smoothed = self._ema_val + alpha * (x - self._ema_val)
            else:
                smoothed = x

            if self.cfg.release_damping_ms > 0.1 and smoothed < self._ema_val and dt > 0:
                max_drop = dt / (self.cfg.release_damping_ms / 1000.0)
                smoothed = max(smoothed, self._ema_val - max_drop)

            self._ema_val = smoothed

        y = self._ema_val

        # 3. Latch / Hold mode (optional)
        if self.cfg.mode == "latch":
            if y > 0.15 and self._latch_armed:
                self._latch_value = y
            elif y <= 0.05:
                self._latch_armed = True
            y = self._latch_value

        # 4. Response Curve
        y = self._apply_curve(y, self.cfg.curve, self.cfg.curve_strength)

        # 5. Invert & Min/Max Range
        if self.cfg.invert:
            y = 1.0 - y

        cc_min = max(0, min(127, self.cfg.cc_min))
        cc_max = max(0, min(127, self.cfg.cc_max))
        cc_float = cc_min + y * (cc_max - cc_min)

        # 6. Schmitt Hysteresis (±0.45 CC step) to eliminate boundary flicker
        if self._last_cc_int < 0:
            cc_int = int(round(cc_float))
            cc_changed = True
        else:
            if abs(cc_float - self._last_cc_int) >= 0.55:
                cc_int = int(round(cc_float))
                cc_changed = cc_int != self._last_cc_int
            else:
                cc_int = self._last_cc_int
                cc_changed = False

        self._last_cc_int = cc_int
        self._last_cc_float = cc_float

        # 7. Secondary Auto-Gate CC (e.g., Auto-Engage Wah)
        gate_changed = False
        if self.cfg.gate_enabled:
            if self._ema_val >= self.cfg.gate_threshold:
                self._last_above_gate_ts = now
                if not self._gate_active:
                    self._gate_active = True
                    gate_changed = True
            elif self._gate_active:
                if (now - self._last_above_gate_ts) * 1000.0 >= self.cfg.gate_holdoff_ms:
                    self._gate_active = False
                    gate_changed = True
        gate_val = 127 if self._gate_active else 0

        return DspOutput(
            normalized_travel=physical_travel,
            cc_value=cc_int,
            cc_changed=cc_changed,
            gate_value=gate_val,
            gate_changed=gate_changed,
        )

    @staticmethod
    def _apply_curve(x: float, curve: str, strength: float) -> float:
        x = max(0.0, min(1.0, x))
        s = max(1.0, min(5.0, strength))
        if curve == "exp":
            return x ** s
        if curve == "log":
            return 1.0 - ((1.0 - x) ** s)
        if curve == "s_curve":
            # Smoothstep / logistic-like S-curve
            return x * x * (3.0 - 2.0 * x)
        return x
