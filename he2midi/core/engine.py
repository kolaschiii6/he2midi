"""Real-time 500 Hz Hall Effect -> DSP -> Cross-Platform MIDI CC Engine."""

from __future__ import annotations

from dataclasses import dataclass
import sys
import threading
import time

from .config import (
    AppConfig,
    _DINPUT_AXES,
    _XINPUT_AXES,
    legacy_channel_index_from_source,
)
from .dsp import PedalDSP
from .inputs.base import LegacyAnalogInputBackend
from .inputs.gamepad_win import GamepadWinBackend
from .inputs.sayo_hid import SayoHidBackend
from .midi import MidiOutputBackend, create_midi_backend


@dataclass
class EngineSnapshot:
    raw_value: float = 0.0
    raw_unit: str = "norm"
    normalized_travel: float = 0.0
    cc_value: int = 0
    gate_value: int = 0
    midi_connected: bool = False
    midi_port_name: str = ""
    input_connected: bool = False
    input_backend: str = ""
    status_message: str = "Initializing..."


class MidiEngine:
    """Runs the input -> DSP -> MIDI loop on a dedicated 500 Hz daemon thread."""

    def __init__(
        self,
        config: AppConfig,
        midi: MidiOutputBackend | None = None,
    ) -> None:
        self.config = config
        self.midi: MidiOutputBackend = midi if midi is not None else create_midi_backend()
        self.dsp = PedalDSP(config.active_binding.dsp)
        self._backend: LegacyAnalogInputBackend | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._learn_mute_until: float = 0.0
        self.snapshot = EngineSnapshot(raw_unit=config.active_binding.source.raw_unit)

    def connect_midi(self) -> bool:
        pref = self.config.midi.port_name
        try:
            if not pref and self.midi.supports_virtual_port:
                info = self.midi.open_virtual_port(self.config.midi.virtual_port_name or "he2midi")
                self.snapshot.midi_connected = True
                self.snapshot.midi_port_name = info.name
                return True

            match = self.midi.find_preferred_port(pref)
            if match is None:
                self.snapshot.midi_connected = False
                self.snapshot.midi_port_name = ""
                return False

            info = self.midi.open_port(match.port_id)
            self.config.midi.port_name = info.name
            self.snapshot.midi_connected = True
            self.snapshot.midi_port_name = info.name
            return True
        except Exception as exc:
            self.snapshot.midi_connected = False
            self.snapshot.midi_port_name = ""
            self.snapshot.status_message = str(exc)
            return False

    def _build_legacy_backend_order(self, pref: str) -> list[LegacyAnalogInputBackend]:
        candidates: list[LegacyAnalogInputBackend] = []
        if pref in ("gamepad", "gamepad_win"):
            if sys.platform == "win32":
                candidates.append(GamepadWinBackend())
            candidates.append(SayoHidBackend())
        else:
            candidates.append(SayoHidBackend())
            if sys.platform == "win32":
                candidates.append(GamepadWinBackend())
        return candidates

    def connect_input(self) -> bool:
        binding = self.config.active_binding
        ch_idx = legacy_channel_index_from_source(binding.source)
        order = self._build_legacy_backend_order(binding.source.backend)

        for backend in order:
            try:
                if backend.open():
                    if isinstance(backend, SayoHidBackend):
                        backend.set_active_key(ch_idx)
                    self._backend = backend
                    self.snapshot.input_connected = True
                    self.snapshot.input_backend = backend.name
                    self.snapshot.raw_unit = binding.source.raw_unit
                    return True
            except Exception as exc:
                self.snapshot.status_message = str(exc)

        self.snapshot.input_connected = False
        return False

    def detect_and_calibrate(self, duration_sec: float = 4.0) -> tuple[bool, str]:
        """Monitor all available backends and auto-bind + calibrate the most active switch."""
        if self._backend is not None:
            self._backend.close()
            self._backend = None

        backends: list[LegacyAnalogInputBackend] = []
        for b in self._build_legacy_backend_order("auto"):
            try:
                if b.open():
                    backends.append(b)
            except Exception:
                pass

        if not backends:
            return False, "No Hall Effect HID or Gamepad devices detected."

        baselines: dict[tuple[str, int], float] = {}
        mins: dict[tuple[str, int], float] = {}
        maxs: dict[tuple[str, int], float] = {}

        deadline = time.perf_counter() + duration_sec
        try:
            while time.perf_counter() < deadline:
                for b in backends:
                    for ch, val in b.read_channels().items():
                        key = (b.name, ch)
                        if key not in baselines:
                            baselines[key] = val
                            mins[key] = val
                            maxs[key] = val
                        else:
                            if val < mins[key]:
                                mins[key] = val
                            if val > maxs[key]:
                                maxs[key] = val
                time.sleep(0.005)
        finally:
            for b in backends:
                b.close()

        best_key: tuple[str, int] | None = None
        best_span = 0.0
        for key in baselines:
            span = maxs[key] - mins[key]
            if span > best_span:
                best_span = span
                best_key = key

        if best_key is None or best_span <= 0.02:
            self.connect_input()
            return False, "No analog switch movement detected. Try pressing firmly and releasing."

        b_name, ch_idx = best_key
        binding = self.config.active_binding
        if b_name == "sayo_hid":
            binding.source.backend = "hid"
            binding.source.protocol_id = "sayo_v2"
            binding.source.key_id = f"vendor:sayo:{ch_idx}"
            binding.source.key_label = f"Sayo Key {ch_idx + 1}"
            binding.source.raw_unit = "um"
        else:
            binding.source.backend = "gamepad_win"
            if ch_idx < 100:
                ctrl = ch_idx // 6
                axis = _XINPUT_AXES[ch_idx % 6]
                binding.source.protocol_id = "xinput"
                binding.source.key_id = f"gamepad:xinput:{ctrl}:{axis}"
                binding.source.key_label = f"XInput {ctrl + 1} · {axis.upper()}"
            else:
                offset = ch_idx - 100
                ctrl = offset // 6
                axis = _DINPUT_AXES[offset % 6]
                binding.source.protocol_id = "dinput"
                binding.source.key_id = f"gamepad:dinput:{ctrl}:{axis}"
                binding.source.key_label = f"Joystick {ctrl + 1} · {axis.upper()}"
            binding.source.raw_unit = "axis"

        binding.source.raw_min = mins[best_key]
        binding.source.raw_max = maxs[best_key]
        binding.source.use_custom_range = True

        self.dsp.cfg = binding.dsp
        self.dsp.reset()
        self.connect_input()
        return (
            True,
            f"Bound {binding.source.key_label or b_name} (range {mins[best_key]:.0f} -> {maxs[best_key]:.0f})",
        )

    def trigger_learn_sweep(self) -> None:
        """Temporarily mute live sensor output and send a clean 0->127->0 CC sweep."""
        self._learn_mute_until = time.perf_counter() + 1.0
        midi_target = self.config.active_binding.midi
        self.midi.send_learn_sweep(midi_target.channel, midi_target.cc_number)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=1.0)
        if self._backend is not None:
            self._backend.close()
        self.midi.close()

    def _run_loop(self) -> None:
        tick_hz = max(50, min(2000, int(self.config.backends.engine_tick_hz)))
        target_dt = 1.0 / tick_hz
        last_ts = time.perf_counter()

        while not self._stop_event.is_set():
            now = time.perf_counter()
            dt = now - last_ts
            last_ts = now

            if self._backend is not None and now >= self._learn_mute_until:
                binding = self.config.active_binding
                ch_idx = legacy_channel_index_from_source(binding.source)
                channels = self._backend.read_channels()
                raw = channels.get(ch_idx, binding.source.raw_min)
                span = max(1e-6, binding.source.raw_max - binding.source.raw_min)
                raw_norm = (raw - binding.source.raw_min) / span

                self.dsp.cfg = binding.dsp
                out = self.dsp.process(raw_norm, dt, now)
                self.snapshot.raw_value = raw
                self.snapshot.raw_unit = binding.source.raw_unit
                self.snapshot.normalized_travel = out.normalized_travel
                self.snapshot.cc_value = out.cc_value
                self.snapshot.gate_value = out.gate_value

                if self.midi.is_open:
                    if out.cc_changed:
                        self.midi.send_cc(
                            binding.midi.channel,
                            binding.midi.cc_number,
                            out.cc_value,
                        )
                    if binding.dsp.gate_enabled and out.gate_changed:
                        self.midi.send_cc(
                            binding.midi.channel,
                            binding.dsp.gate_cc,
                            out.gate_value,
                        )

            elapsed = time.perf_counter() - now
            sleep_for = target_dt - elapsed
            if sleep_for > 0:
                time.sleep(sleep_for)
