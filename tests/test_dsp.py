"""Unit tests for PedalDSP signal processing and AppConfig persistence."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from he2midi.core.config import PRESETS, AppConfig, DspConfig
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
        # Step up to 1.0 over 2ms: smoothed, should not jump straight to 127
        rise = dsp.process(1.0, dt=0.002, now=0.002)
        self.assertGreater(rise.cc_value, 0)
        self.assertLess(rise.cc_value, 127)

        # Converge near top, then test damped release
        t = 0.004
        for _ in range(100):
            dsp.process(1.0, dt=0.002, now=t)
            t += 0.002
        top = dsp.process(1.0, dt=0.002, now=t).cc_value
        self.assertEqual(top, 127)

        # Release to 0.0 for 2ms with 200ms release damping -> max drop ~1% (~1-2 CC)
        after_release = dsp.process(0.0, dt=0.002, now=t + 0.002).cc_value
        self.assertGreaterEqual(after_release, 124)

    def test_schmitt_hysteresis_suppresses_boundary_jitter(self) -> None:
        dsp = self._make_dsp()
        first = dsp.process(50.0 / 127.0, dt=0.002, now=0.0)
        self.assertEqual(first.cc_value, 50)
        self.assertTrue(first.cc_changed)

        # Small ±0.4 CC jitter should not trigger a new MIDI message
        jitter_up = dsp.process(50.4 / 127.0, dt=0.002, now=0.002)
        self.assertEqual(jitter_up.cc_value, 50)
        self.assertFalse(jitter_up.cc_changed)

        jitter_down = dsp.process(49.6 / 127.0, dt=0.002, now=0.004)
        self.assertEqual(jitter_down.cc_value, 50)
        self.assertFalse(jitter_down.cc_changed)

        # Crossing >= 0.55 CC threshold should update cleanly
        stepped = dsp.process(50.7 / 127.0, dt=0.002, now=0.006)
        self.assertEqual(stepped.cc_value, 51)
        self.assertTrue(stepped.cc_changed)

    def test_latch_mode_holds_value_after_release(self) -> None:
        dsp = self._make_dsp(mode="latch")
        dsp.process(0.0, dt=0.002, now=0.0)
        pressed = dsp.process(0.75, dt=0.002, now=0.002)
        self.assertEqual(pressed.cc_value, 95)

        released = dsp.process(0.0, dt=0.002, now=0.004)
        self.assertEqual(released.cc_value, 95)

    def test_auto_gate_engage_and_holdoff(self) -> None:
        dsp = self._make_dsp(gate_enabled=True, gate_threshold=0.10, gate_holdoff_ms=250.0)
        idle = dsp.process(0.0, dt=0.002, now=0.0)
        self.assertEqual(idle.gate_value, 0)
        self.assertFalse(idle.gate_changed)

        engaged = dsp.process(0.25, dt=0.002, now=0.10)
        self.assertEqual(engaged.gate_value, 127)
        self.assertTrue(engaged.gate_changed)

        # Drop below threshold, still within 250ms holdoff -> stays engaged
        holding = dsp.process(0.0, dt=0.002, now=0.25)
        self.assertEqual(holding.gate_value, 127)
        self.assertFalse(holding.gate_changed)

        # Past 250ms holdoff (0.10 + 0.26 = 0.36) -> disengages cleanly
        released = dsp.process(0.0, dt=0.002, now=0.36)
        self.assertEqual(released.gate_value, 0)
        self.assertTrue(released.gate_changed)


class TestAppConfig(unittest.TestCase):
    def test_save_load_preset_reset_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"

            cfg, existed = AppConfig.load(cfg_path)
            self.assertFalse(existed)
            self.assertEqual(cfg.ui.theme, "system")

            self.assertTrue(cfg.apply_preset("Wah + Auto-Gate (CC#11)"))
            cfg.ui.theme = "dark"
            cfg.midi.channel = 4
            cfg.save(cfg_path)

            loaded, existed2 = AppConfig.load(cfg_path)
            self.assertTrue(existed2)
            self.assertEqual(loaded.ui.theme, "dark")
            self.assertEqual(loaded.midi.channel, 4)
            self.assertEqual(loaded.dsp.curve, "exp")
            self.assertTrue(loaded.dsp.gate_enabled)

            loaded.reset_to_defaults()
            self.assertEqual(loaded.ui.theme, "system")
            self.assertEqual(loaded.midi.channel, 1)
            self.assertEqual(loaded.dsp.curve, "linear")
            self.assertFalse(loaded.dsp.gate_enabled)

            self.assertTrue(AppConfig.delete(cfg_path))
            self.assertFalse(cfg_path.exists())
            self.assertFalse(AppConfig.delete(cfg_path))

    def test_all_presets_valid(self) -> None:
        cfg = AppConfig()
        for name in PRESETS:
            self.assertTrue(cfg.apply_preset(name))


if __name__ == "__main__":
    unittest.main()
