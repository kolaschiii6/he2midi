"""Pedal DSP pipeline: spike filter, deadzones, curves, smoothing, hysteresis, rate limit & gate CC."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math

from .config import DspConfig

_DT_MIN = 0.0002  # 5000 Hz ceiling
_DT_MAX = 0.25    # 250 ms clamp to protect against sleep/resume jumps
_ENDPOINT_SNAP_EPS = 0.75


@dataclass
class DspOutput:
    normalized_travel: float  # 0.0 - 1.0 linear physical switch travel (pre-curve)
    cc_value: int             # 0 - 127 (post-deadzone, curve, invert, smoothing)
    cc_changed: bool
    gate_value: int           # 0 or 127
    gate_changed: bool


def clamp_unit(value: float) -> float:
    """Clamp to 0.0-1.0. NaN (a corrupt sample) maps to 0.0, never to full travel."""
    if math.isnan(value):
        return 0.0
    return max(0.0, min(1.0, value))


class PedalDSP:
    """Transforms raw analog travel into smooth, jitter-free 0-127 MIDI CC."""

    def __init__(self, cfg: DspConfig) -> None:
        self.cfg = cfg
        self._spike_buf: deque[float] = deque(maxlen=3)
        self._ema_val: float = 0.0
        self._initialized: bool = False
        self._last_cc_float: float = 0.0
        self._last_cc_int: int = -1
        self._last_sent_cc_ts: float | None = None
        self._gate_active: bool = False
        self._last_above_gate_ts: float = 0.0
        self._latch_value: float = 0.0
        self._latch_armed: bool = True
        self._latch_pressing: bool = False

    def reset(self) -> None:
        self._spike_buf.clear()
        self._initialized = False
        self._last_cc_int = -1
        self._last_sent_cc_ts = None
        self._gate_active = False
        self._last_above_gate_ts = 0.0
        self._latch_pressing = False
        self._latch_armed = True

    def reset_smoothing(self) -> None:
        """Reset transient EMA/spike-filter state on sleep/resume without dropping CC tracking."""
        self._spike_buf.clear()
        self._initialized = False

    def process(self, raw_norm: float, dt: float, now: float) -> DspOutput:
        """Process a normalized 0.0-1.0 input sample and return MIDI CC + optional Gate CC."""
        physical_travel = clamp_unit(float(raw_norm))

        # Clamp dt to protect EMA & release damping against sleep/resume spikes
        dt_eff = max(_DT_MIN, min(_DT_MAX, float(dt))) if dt > 0.0 else 0.0

        # 0. Optional 3-sample median spike filter for noisy polled sensors
        if self.cfg.spike_filter:
            self._spike_buf.append(physical_travel)
            if len(self._spike_buf) == 3:
                a, b, c = self._spike_buf[0], self._spike_buf[1], self._spike_buf[2]
                # Fast branchless-style 3-element median
                if a > b:
                    a, b = b, a
                if b > c:
                    b, c = c, b
                if a > b:
                    a, b = b, a
                x = b
            else:
                x = physical_travel
        else:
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
            if self.cfg.smoothing_ms > 0.1 and dt_eff > 0.0:
                alpha = 1.0 - math.exp(-dt_eff / (self.cfg.smoothing_ms / 1000.0))
                smoothed = self._ema_val + alpha * (x - self._ema_val)
            else:
                smoothed = x

            if self.cfg.release_damping_ms > 0.1 and smoothed < self._ema_val and dt_eff > 0.0:
                max_drop = dt_eff / (self.cfg.release_damping_ms / 1000.0)
                smoothed = max(smoothed, self._ema_val - max_drop)

            self._ema_val = smoothed

        y = self._ema_val

        # 3. Latch / Hold mode (peak-hold per press stroke; re-arms after release <= 0.05)
        if self.cfg.mode == "latch":
            if y > 0.15:
                if self._latch_armed and not self._latch_pressing:
                    self._latch_pressing = True
                    self._latch_value = y
                elif self._latch_pressing and y > self._latch_value:
                    self._latch_value = y
            else:
                if self._latch_pressing:
                    self._latch_pressing = False
                    self._latch_armed = False
                if y <= 0.05:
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

        # 6. Endpoint Snap + Schmitt Hysteresis (±0.55 CC step)
        # Prevent EMA asymptotic tail + hysteresis from stalling at CC 1 or 126
        endpoint_target: int | None = None
        if self.cfg.mode != "latch":
            if x == 0.0:
                endpoint_target = cc_max if self.cfg.invert else cc_min
            elif x == 1.0:
                endpoint_target = cc_min if self.cfg.invert else cc_max

        if self._last_cc_int < 0:
            cc_int = int(round(cc_float))
            cc_changed = True
        elif (
            endpoint_target is not None
            and self._last_cc_int != endpoint_target
            and abs(cc_float - endpoint_target) < _ENDPOINT_SNAP_EPS
        ):
            cc_int = endpoint_target
            cc_changed = True
            self._ema_val = x
        elif abs(cc_float - self._last_cc_int) >= 0.55:
            cc_int = int(round(cc_float))
            cc_changed = cc_int != self._last_cc_int
        else:
            cc_int = self._last_cc_int
            cc_changed = False

        # 7. Per-binding MIDI CC rate limiter (exact cc_min / cc_max endpoints always bypass)
        if cc_changed:
            is_endpoint = cc_int == cc_min or cc_int == cc_max
            max_hz = float(self.cfg.max_midi_hz)
            if (
                self._last_cc_int >= 0
                and not is_endpoint
                and max_hz > 0.0
                and self._last_sent_cc_ts is not None
            ):
                min_interval = 1.0 / max_hz
                if (now - self._last_sent_cc_ts) + 1e-9 < min_interval:
                    cc_changed = False
                    cc_int = self._last_cc_int

            if cc_changed:
                self._last_cc_int = cc_int
                self._last_sent_cc_ts = now

        self._last_cc_float = cc_float

        # 8. Secondary Auto-Gate CC (e.g., Auto-Engage Wah)
        gate_changed = False
        if self.cfg.gate_enabled:
            if self._ema_val >= self.cfg.gate_threshold:
                self._last_above_gate_ts = now
                if not self._gate_active:
                    self._gate_active = True
                    gate_changed = True
            elif self._gate_active:
                elapsed_ms = max(0.0, (now - self._last_above_gate_ts) * 1000.0)
                if elapsed_ms >= self.cfg.gate_holdoff_ms:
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
