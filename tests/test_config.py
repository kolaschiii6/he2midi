"""Unit tests for AppConfig v3 persistence, tolerant loading, v1/v2 migration, and OS paths."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from he2midi.core.config import (
    PRESETS,
    AppConfig,
    get_config_path,
    legacy_channel_index_from_source,
)


class TestAppConfigV3(unittest.TestCase):
    def test_save_load_preset_reset_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"

            cfg, existed = AppConfig.load(cfg_path)
            self.assertFalse(existed)
            self.assertEqual(cfg.config_version, 3)
            self.assertEqual(cfg.ui.theme, "system")

            self.assertTrue(cfg.apply_preset("Wah + Auto-Gate (CC#11)"))
            cfg.ui.theme = "dark"
            cfg.active_binding.midi.channel = 4
            cfg.midi.port_name = "loopMIDI Port"
            cfg.save(cfg_path)

            loaded, existed2 = AppConfig.load(cfg_path)
            self.assertTrue(existed2)
            self.assertEqual(loaded.config_version, 3)
            self.assertEqual(loaded.ui.theme, "dark")
            self.assertEqual(loaded.midi.port_name, "loopMIDI Port")
            self.assertEqual(loaded.active_binding.midi.channel, 4)
            self.assertEqual(loaded.active_binding.dsp.curve, "exp")
            self.assertTrue(loaded.active_binding.dsp.gate_enabled)

            loaded.reset_to_defaults()
            self.assertEqual(loaded.ui.theme, "system")
            self.assertEqual(loaded.active_binding.midi.channel, 1)
            self.assertEqual(loaded.active_binding.dsp.curve, "linear")
            self.assertFalse(loaded.active_binding.dsp.gate_enabled)

            self.assertTrue(AppConfig.delete(cfg_path))
            self.assertFalse(cfg_path.exists())
            self.assertFalse(AppConfig.delete(cfg_path))

    def test_all_presets_valid(self) -> None:
        cfg = AppConfig()
        for name in PRESETS:
            self.assertTrue(cfg.apply_preset(name))

    def test_tolerant_loader_ignores_unknown_keys(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            payload = AppConfig().to_dict()
            payload["unknown_top_level"] = 123
            payload["ui"]["future_flag"] = True
            payload["bindings"][0]["dsp"]["future_knob"] = 42.5
            payload["bindings"][0]["dsp"]["curve"] = "log"
            cfg_path.write_text(json.dumps(payload), encoding="utf-8")

            loaded, existed = AppConfig.load(cfg_path)
            self.assertTrue(existed)
            self.assertEqual(loaded.active_binding.dsp.curve, "log")

    def test_migrate_v2_sayo_hid_creates_backup_on_save(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            v2_data = {
                "config_version": 2,
                "input": {
                    "backend": "sayo_hid",
                    "device_id": "sayo-1",
                    "channel_index": 2,
                    "raw_min": 15.0,
                    "raw_max": 3920.0,
                },
                "dsp": {
                    "curve": "exp",
                    "smoothing_ms": 12.0,
                    "gate_enabled": True,
                    "gate_cc": 15,
                },
                "midi": {
                    "port_name": "loopMIDI Port",
                    "channel": 3,
                    "cc_number": 7,
                },
                "ui": {"theme": "dark"},
            }
            cfg_path.write_text(json.dumps(v2_data, indent=2), encoding="utf-8")

            loaded, existed = AppConfig.load(cfg_path)
            self.assertTrue(existed)
            self.assertEqual(loaded.config_version, 3)
            self.assertEqual(loaded.midi.port_name, "loopMIDI Port")
            self.assertEqual(loaded.ui.theme, "dark")

            b = loaded.active_binding
            self.assertEqual(b.source.backend, "hid")
            self.assertEqual(b.source.protocol_id, "sayo_v2")
            self.assertEqual(b.source.key_id, "vendor:sayo:2")
            self.assertEqual(b.source.key_label, "Sayo Key 3")
            self.assertEqual(b.source.raw_unit, "um")
            self.assertEqual(b.source.raw_min, 15.0)
            self.assertEqual(b.source.raw_max, 3920.0)
            self.assertTrue(b.source.use_custom_range)
            self.assertEqual(legacy_channel_index_from_source(b.source), 2)
            self.assertEqual(b.midi.channel, 3)
            self.assertEqual(b.midi.cc_number, 7)
            self.assertEqual(b.dsp.curve, "exp")
            self.assertEqual(b.dsp.smoothing_ms, 12.0)
            self.assertTrue(b.dsp.gate_enabled)
            self.assertEqual(b.dsp.gate_cc, 15)

            # Saving writes config.v2.bak.json with original v2 JSON before upgrading config.json
            loaded.save(cfg_path)
            backup_path = cfg_path.with_name("config.v2.bak.json")
            self.assertTrue(backup_path.exists())
            backup_json = json.loads(backup_path.read_text(encoding="utf-8"))
            self.assertEqual(backup_json["config_version"], 2)

            upgraded_json = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertEqual(upgraded_json["config_version"], 3)

    def test_migrate_v2_gamepad_xinput_and_dinput(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_x = Path(tmp) / "xinput.json"
            cfg_x.write_text(
                json.dumps(
                    {
                        "config_version": 2,
                        "input": {"backend": "gamepad", "channel_index": 7, "raw_min": 0.0, "raw_max": 1.0},
                        "midi": {"channel": 2, "cc_number": 1},
                    }
                ),
                encoding="utf-8",
            )
            loaded_x, existed_x = AppConfig.load(cfg_x)
            self.assertTrue(existed_x)
            self.assertEqual(loaded_x.active_binding.source.backend, "gamepad_win")
            self.assertEqual(loaded_x.active_binding.source.key_id, "gamepad:xinput:1:rt")
            self.assertEqual(legacy_channel_index_from_source(loaded_x.active_binding.source), 7)

            cfg_d = Path(tmp) / "dinput.json"
            cfg_d.write_text(
                json.dumps(
                    {
                        "config_version": 1,
                        "input": {"backend": "gamepad", "channel_index": 108, "raw_min": 0.0, "raw_max": 1.0},
                    }
                ),
                encoding="utf-8",
            )
            loaded_d, existed_d = AppConfig.load(cfg_d)
            self.assertTrue(existed_d)
            self.assertEqual(loaded_d.active_binding.source.key_id, "gamepad:dinput:1:z")
            self.assertEqual(legacy_channel_index_from_source(loaded_d.active_binding.source), 108)

    def test_cross_platform_config_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            old_cwd = Path.cwd()
            try:
                os.chdir(tmp)
                with mock.patch("he2midi.core.config.sys.platform", "darwin"):
                    p = get_config_path()
                    self.assertIn("Application Support", str(p))
                    self.assertTrue(str(p).endswith(os.path.join("he2midi", "config.json")))

                with mock.patch("he2midi.core.config.sys.platform", "linux"):
                    with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(Path(tmp) / "xdg")}):
                        p = get_config_path()
                        self.assertEqual(p, Path(tmp) / "xdg" / "he2midi" / "config.json")
            finally:
                os.chdir(old_cwd)


if __name__ == "__main__":
    unittest.main()
