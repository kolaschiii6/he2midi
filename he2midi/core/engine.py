"""Real-time 500 Hz Hall Effect -> DSP -> Windows MIDI CC Engine."""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from .config import AppConfig
from .dsp import PedalDSP
from .inputs.base import AnalogInputBackend
from .inputs.gamepad_win import GamepadWinBackend
from .inputs.sayo_hid import SayoHidBackend
from .midi_winmm import WinMMMidiOut, find_preferred_port


@dataclass
class EngineSnapshot:
    raw_value: float = 0.0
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

    def __init__(self, config: AppConfig) -> None:
        self.config = config
        self.midi = WinMMMidiOut()
        self.dsp = PedalDSP(config.dsp)
        self._backend: AnalogInputBackend | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._learn_mute_until: float = 0.0
        self.snapshot = EngineSnapshot()

    def connect_midi(self) -> bool:
        match = find_preferred_port(self.config.midi.port_name)
        if match is None:
            self.snapshot.midi_connected = False
            self.snapshot.midi_port_name = ""
            return False
        port_id, port_name = match
        self.midi.open(port_id, port_name)
        self.config.midi.port_name = port_name
        self.snapshot.midi_connected = True
        self.snapshot.midi_port_name = port_name
        return True

    def connect_input(self) -> bool:
        pref = self.config.input.backend
        order: list[AnalogInputBackend]
        if pref == "sayo_hid":
            order = [SayoHidBackend(), GamepadWinBackend()]
        elif pref == "gamepad":
            order = [GamepadWinBackend(), SayoHidBackend()]
        else:
            order = [SayoHidBackend(), GamepadWinBackend()]

        for backend in order:
            try:
                if backend.open():
                    if isinstance(backend, SayoHidBackend):
                        backend.set_active_key(self.config.input.channel_index)
                    self._backend = backend
                    self.snapshot.input_connected = True
                    self.snapshot.input_backend = backend.name
                    return True
            except Exception as exc:
                self.snapshot.status_message = str(exc)

        self.snapshot.input_connected = False
        return False

    def detect_and_calibrate(self, duration_sec: float = 4.0) -> tuple[bool, str]:
        """Monitor all available backends and auto-bind + calibrate the most active switch."""
        # Close active backend first so detection has exclusive access to HID responses
        if self._backend is not None:
            self._backend.close()
            self._backend = None

        backends: list[AnalogInputBackend] = []
        for cls in (SayoHidBackend, GamepadWinBackend):
            b = cls()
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
        self.config.input.backend = b_name
        self.config.input.channel_index = ch_idx
        self.config.input.raw_min = mins[best_key]
        self.config.input.raw_max = maxs[best_key]
        self.dsp.reset()
        self.connect_input()
        return True, f"Bound {b_name} key {ch_idx} (range {mins[best_key]:.0f} -> {maxs[best_key]:.0f})"

    def trigger_learn_sweep(self) -> None:
        """Temporarily mute live sensor output and send a clean 0->127->0 CC sweep."""
        self._learn_mute_until = time.perf_counter() + 1.0
        self.midi.send_learn_sweep(self.config.midi.channel, self.config.midi.cc_number)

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
        target_dt = 0.002  # 500 Hz
        last_ts = time.perf_counter()

        while not self._stop_event.is_set():
            now = time.perf_counter()
            dt = now - last_ts
            last_ts = now

            if self._backend is not None and now >= self._learn_mute_until:
                channels = self._backend.read_channels()
                raw = channels.get(self.config.input.channel_index, self.config.input.raw_min)
                span = max(1e-6, self.config.input.raw_max - self.config.input.raw_min)
                raw_norm = (raw - self.config.input.raw_min) / span

                out = self.dsp.process(raw_norm, dt, now)
                self.snapshot.raw_value = raw
                self.snapshot.normalized_travel = out.normalized_travel
                self.snapshot.cc_value = out.cc_value
                self.snapshot.gate_value = out.gate_value

                if self.midi.is_open:
                    if out.cc_changed:
                        self.midi.send_cc(
                            self.config.midi.channel,
                            self.config.midi.cc_number,
                            out.cc_value,
                        )
                    if self.config.dsp.gate_enabled and out.gate_changed:
                        self.midi.send_cc(
                            self.config.midi.channel,
                            self.config.dsp.gate_cc,
                            out.gate_value,
                        )

            elapsed = time.perf_counter() - now
            sleep_for = target_dt - elapsed
            if sleep_for > 0:
                time.sleep(sleep_for)
