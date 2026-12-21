"""Unit tests for PedalDSP signal processing pipeline."""

from __future__ import annotations

import unittest

from he2midi.core.config import DspConfig
from he2midi.core.dsp import PedalDSP


class TestPedalDSP(unittest.TestCase):
    def _make_dsp(self, **kwargs) -> PedalDSP:
        defaults = {
            "deadzone_start": 0.0,
            "deadzone_end": 0.0,
            "curve": "linear",
            "curve_strength": 2.0,
            "smoothing_ms": 0.0,
            "release_damping_ms": 0.0,
            "spike_filter": False,
            "max_midi_hz": 0.0,
            "invert": False,
            "cc_min": 0,
            "cc_max": 127,
            "mode": "continuous",
            "gate_enabled": False,
        }
        defaults.update(kwargs)
        return PedalDSP(DspConfig(**defaults))

    def test_linear_full_range(self) -> None:
        dsp = self._make_dsp()
        out0 = dsp.process(0.0, dt=0.002, now=0.0)
        self.assertEqual(out0.cc_value, 0)
        self.assertAlmostEqual(out0.normalized_travel, 0.0)
        self.assertTrue(out0.cc_changed)

        out_mid = dsp.process(0.5, dt=0.002, now=0.002)
        self.assertEqual(out_mid.cc_value, 64)
        self.assertAlmostEqual(out_mid.normalized_travel, 0.5)

        out1 = dsp.process(1.0, dt=0.002, now=0.004)
        self.assertEqual(out1.cc_value, 127)
        self.assertAlmostEqual(out1.normalized_travel, 1.0)

    def test_nan_sample_is_treated_as_released_not_full_travel(self) -> None:
        dsp = self._make_dsp()
        out = dsp.process(float("nan"), dt=0.002, now=0.0)
        self.assertEqual(out.cc_value, 0)
        self.assertAlmostEqual(out.normalized_travel, 0.0)

    def test_physical_travel_independent_of_curve_and_invert(self) -> None:
        """normalized_travel must always reflect linear physical travel, never the curve."""
        for curve in ("linear", "exp", "log", "s_curve"):
            for inv in (False, True):
                dsp = self._make_dsp(curve=curve, invert=inv)
                out = dsp.process(0.5, dt=0.002, now=0.0)
                self.assertAlmostEqual(out.normalized_travel, 0.5, places=6)

    def test_curve_shaping_ordering(self) -> None:
        lin = self._make_dsp(curve="linear").process(0.5, dt=0.002, now=0.0).cc_value
        exp = self._make_dsp(curve="exp", curve_strength=2.0).process(0.5, dt=0.002, now=0.0).cc_value
        log = self._make_dsp(curve="log", curve_strength=2.0).process(0.5, dt=0.002, now=0.0).cc_value
        s_low = self._make_dsp(curve="s_curve").process(0.25, dt=0.002, now=0.0).cc_value
        s_high = self._make_dsp(curve="s_curve").process(0.75, dt=0.002, now=0.0).cc_value

        self.assertEqual(lin, 64)
        self.assertEqual(exp, 32)
        self.assertEqual(log, 95)
        self.assertLess(exp, lin)
        self.assertGreater(log, lin)
        self.assertLess(s_low, 32)
        self.assertGreater(s_high, 95)

    def test_deadzones_clamp_edges(self) -> None:
        dsp = self._make_dsp(deadzone_start=0.10, deadzone_end=0.10)
        self.assertEqual(dsp.process(0.05, dt=0.002, now=0.0).cc_value, 0)
        self.assertEqual(dsp.process(0.10, dt=0.002, now=0.002).cc_value, 0)
        self.assertEqual(dsp.process(0.50, dt=0.002, now=0.004).cc_value, 64)
        self.assertEqual(dsp.process(0.90, dt=0.002, now=0.006).cc_value, 127)
        self.assertEqual(dsp.process(0.98, dt=0.002, now=0.008).cc_value, 127)

    def test_invert_and_cc_min_max_range(self) -> None:
        dsp = self._make_dsp(invert=True, cc_min=20, cc_max=100)
        self.assertEqual(dsp.process(0.0, dt=0.002, now=0.0).cc_value, 100)
        self.assertEqual(dsp.process(1.0, dt=0.002, now=0.002).cc_value, 20)
        self.assertEqual(dsp.process(0.5, dt=0.002, now=0.004).cc_value, 60)

    def test_ema_smoothing_and_release_damping(self) -> None:
        dsp = self._make_dsp(smoothing_ms=10.0, release_damping_ms=200.0)
        dsp.process(0.0, dt=0.002, now=0.0)
        rise = dsp.process(1.0, dt=0.002, now=0.002)
        self.assertGreater(rise.cc_value, 0)
        self.assertLess(rise.cc_value, 127)

        t = 0.004
        for _ in range(100):
            dsp.process(1.0, dt=0.002, now=t)
            t += 0.002
        top = dsp.process(1.0, dt=0.002, now=t).cc_value
        self.assertEqual(top, 127)

        after_release = dsp.process(0.0, dt=0.002, now=t + 0.002).cc_value
        self.assertGreaterEqual(after_release, 124)

    def test_schmitt_hysteresis_suppresses_boundary_jitter(self) -> None:
        dsp = self._make_dsp()
        first = dsp.process(50.0 / 127.0, dt=0.002, now=0.0)
        self.assertEqual(first.cc_value, 50)
        self.assertTrue(first.cc_changed)

        jitter_up = dsp.process(50.4 / 127.0, dt=0.002, now=0.002)
        self.assertEqual(jitter_up.cc_value, 50)
        self.assertFalse(jitter_up.cc_changed)

        jitter_down = dsp.process(49.6 / 127.0, dt=0.002, now=0.004)
        self.assertEqual(jitter_down.cc_value, 50)
        self.assertFalse(jitter_down.cc_changed)

        stepped = dsp.process(50.7 / 127.0, dt=0.002, now=0.006)
        self.assertEqual(stepped.cc_value, 51)
        self.assertTrue(stepped.cc_changed)

    def test_latch_mode_holds_peak_across_smooth_release(self) -> None:
        """Smooth release through 0.75 -> 0.50 -> 0.16 -> 0.14 -> 0.0 must hold peak 95."""
        dsp = self._make_dsp(mode="latch")
        dsp.process(0.0, dt=0.002, now=0.0)
        self.assertEqual(dsp.process(0.75, dt=0.002, now=0.002).cc_value, 95)
        self.assertEqual(dsp.process(0.50, dt=0.002, now=0.004).cc_value, 95)
        self.assertEqual(dsp.process(0.16, dt=0.002, now=0.006).cc_value, 95)
        self.assertEqual(dsp.process(0.14, dt=0.002, now=0.008).cc_value, 95)
        self.assertEqual(dsp.process(0.00, dt=0.002, now=0.010).cc_value, 95)

        # Next distinct press re-arms and latches new peak (0.40 -> CC 51)
        self.assertEqual(dsp.process(0.40, dt=0.002, now=0.012).cc_value, 51)
        self.assertEqual(dsp.process(0.20, dt=0.002, now=0.014).cc_value, 51)
        self.assertEqual(dsp.process(0.00, dt=0.002, now=0.016).cc_value, 51)

    def test_ema_endpoint_snap_prevents_tail_stall(self) -> None:
        """EMA + hysteresis should cleanly snap to exact 0 and 127 without hanging at 1 or 126."""
        dsp = self._make_dsp(smoothing_ms=10.0)
        dsp.process(1.0, dt=0.002, now=0.0)
        t = 0.002
        cc = 127
        # After 60 ms (6*tau) of releasing to 0.0, EMA is ~0.0025 (~0.32 CC) -> must snap to 0
        for _ in range(30):
            cc = dsp.process(0.0, dt=0.002, now=t).cc_value
            t += 0.002
        self.assertEqual(cc, 0)

        # Press to 1.0 for 60 ms -> must snap to exact 127
        for _ in range(30):
            cc = dsp.process(1.0, dt=0.002, now=t).cc_value
            t += 0.002
        self.assertEqual(cc, 127)

    def test_dt_clamped_on_sleep_resume_jump(self) -> None:
        """A multi-second dt pause must be clamped so release damping does not drop straight to 0."""
        dsp = self._make_dsp(release_damping_ms=1000.0)
        dsp.process(1.0, dt=0.002, now=0.0)
        # Simulate 10-second OS sleep: clamped to 0.25s => max drop 25% (~CC 95), not 0
        after_wake = dsp.process(0.0, dt=10.0, now=10.0)
        self.assertGreaterEqual(after_wake.cc_value, 90)
        self.assertLess(after_wake.cc_value, 127)

    def test_rate_limiter_throttles_intermediate_and_bypasses_endpoints(self) -> None:
        """max_midi_hz throttles mid-travel bursts while always allowing exact cc_min/cc_max."""
        dsp = self._make_dsp(max_midi_hz=250.0)  # 4 ms minimum interval
        out0 = dsp.process(0.2, dt=0.002, now=0.000)
        self.assertTrue(out0.cc_changed)
        self.assertEqual(out0.cc_value, 25)

        # 2 ms later: intermediate value should be throttled
        throttled = dsp.process(0.5, dt=0.002, now=0.002)
        self.assertFalse(throttled.cc_changed)
        self.assertEqual(throttled.cc_value, 25)

        # 4 ms after first send: intermediate value should now emit
        allowed = dsp.process(0.5, dt=0.002, now=0.004)
        self.assertTrue(allowed.cc_changed)
        self.assertEqual(allowed.cc_value, 64)

        # 1 ms later: exact endpoint (127) MUST bypass rate limiter
        top_bypass = dsp.process(1.0, dt=0.001, now=0.005)
        self.assertTrue(top_bypass.cc_changed)
        self.assertEqual(top_bypass.cc_value, 127)

        # 1 ms later: exact endpoint (0) MUST also bypass rate limiter
        bottom_bypass = dsp.process(0.0, dt=0.001, now=0.006)
        self.assertTrue(bottom_bypass.cc_changed)
        self.assertEqual(bottom_bypass.cc_value, 0)

    def test_median_spike_filter_rejects_single_sample_glitch(self) -> None:
        dsp = self._make_dsp(spike_filter=True)
        dsp.process(0.2, dt=0.002, now=0.000)
        dsp.process(0.2, dt=0.002, now=0.002)
        # Single-sample full-scale ADC glitch -> median([0.2, 0.2, 1.0]) == 0.2
        glitch = dsp.process(1.0, dt=0.002, now=0.004)
        self.assertEqual(glitch.cc_value, 25)
        # Next normal sample -> median([0.2, 1.0, 0.2]) == 0.2
        recovered = dsp.process(0.2, dt=0.002, now=0.006)
        self.assertEqual(recovered.cc_value, 25)

    def test_auto_gate_engage_and_holdoff(self) -> None:
        dsp = self._make_dsp(gate_enabled=True, gate_threshold=0.10, gate_holdoff_ms=250.0)
        idle = dsp.process(0.0, dt=0.002, now=0.0)
        self.assertEqual(idle.gate_value, 0)
        self.assertFalse(idle.gate_changed)

        engaged = dsp.process(0.25, dt=0.002, now=0.10)
        self.assertEqual(engaged.gate_value, 127)
        self.assertTrue(engaged.gate_changed)

        holding = dsp.process(0.0, dt=0.002, now=0.25)
        self.assertEqual(holding.gate_value, 127)
        self.assertFalse(holding.gate_changed)

        released = dsp.process(0.0, dt=0.002, now=0.36)
        self.assertEqual(released.gate_value, 0)
        self.assertTrue(released.gate_changed)


if __name__ == "__main__":
    unittest.main()
