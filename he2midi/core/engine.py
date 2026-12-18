"""Multi-device, multi-binding Hall Effect -> DSP -> Cross-Platform MIDI CC Engine."""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
from dataclasses import dataclass, field
import sys
import threading
import time
from typing import Callable, Iterator

from .config import AppConfig, BindingConfig, DeviceBindingRef
from .diagnostics import DiagnosticBanner, infer_backend_tier, select_primary_diagnostic
from .dsp import PedalDSP
from .inputs.base import (
    AnalogSample,
    DeviceStatus,
    InputDeviceDescriptor,
    TransportMode,
)
from .inputs.keycodes import format_key_label
from .inputs.manager import DeviceManager, create_default_device_manager
from .midi import MidiOutputBackend, create_midi_backend

_RESUME_DT_THRESHOLD_SEC = 1.0
SMART_BIND_AUTO_LOCK_DELTA = 0.35
_HOTPLUG_POLL_INTERVAL_SEC = 2.0
_HOTPLUG_DEBOUNCE_SEC = 0.25


@contextmanager
def _windows_high_res_timer(period_ms: int = 1) -> Iterator[None]:
    """Scope Windows multimedia timer resolution to 1 ms inside the engine loop."""
    if sys.platform != "win32":
        yield
        return

    winmm = None
    enabled = False
    try:
        winmm = ctypes.WinDLL("winmm")
        if winmm.timeBeginPeriod(period_ms) == 0:
            enabled = True
    except Exception:
        winmm = None

    try:
        yield
    finally:
        if enabled and winmm is not None:
            try:
                winmm.timeEndPeriod(period_ms)
            except Exception:
                pass


@dataclass
class BindingSnapshot:
    binding_id: str
    device_id: str = ""
    key_id: str = ""
    key_label: str = ""
    raw_value: float = 0.0
    raw_unit: str = "norm"
    normalized_travel: float = 0.0
    cc_value: int = 0
    gate_value: int = 0
    connected: bool = False
    device_status: DeviceStatus = DeviceStatus.DISCONNECTED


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
    input_tier: int = 0
    transport_mode: str = ""
    device_id: str = ""
    device_name: str = ""
    protocol_id: str = ""
    vendor_id: int = 0
    product_id: int = 0
    key_label: str = ""
    device_status: DeviceStatus = DeviceStatus.DISCONNECTED
    status_message: str = "Initializing..."
    resume_recovery_count: int = 0
    binding_snapshots: dict[str, BindingSnapshot] = field(default_factory=dict)


@dataclass
class _KeyCaptureStats:
    device_id: str
    key_id: str
    raw_unit: str
    baseline_norm: float
    min_norm: float
    max_norm: float
    min_raw: float
    max_raw: float
    peak_delta: float = 0.0
    samples: int = 0


class _LearnCaptureState:
    """Thread-safe sample accumulator for lock-free LEARN_CAPTURE / Smart Bind."""

    def __init__(
        self,
        auto_lock_delta: float | None,
        descriptor_lookup: Callable[[str], InputDeviceDescriptor | None],
    ) -> None:
        self.auto_lock_delta = auto_lock_delta
        self._descriptor_lookup = descriptor_lookup
        self._lock = threading.Lock()
        self.stats: dict[tuple[str, str], _KeyCaptureStats] = {}
        self.locked_key: tuple[str, str] | None = None

    def record_samples(self, samples: list[AnalogSample]) -> None:
        with self._lock:
            for s in samples:
                key = (s.device_id, s.key_id)
                desc = self._descriptor_lookup(s.device_id)
                zero_rest_baseline = (
                    desc is not None
                    and desc.is_precalibrated
                    and desc.transport_mode != TransportMode.GAMEPAD
                )

                st = self.stats.get(key)
                if st is None:
                    # Precalibrated HE keyboards (push or sparse-polled) rest at 0.0 and may
                    # omit untouched keys; gamepads/sticks continuously emit resting centers (e.g. 0.5).
                    baseline = 0.0 if zero_rest_baseline else s.normalized
                    min_norm = 0.0 if zero_rest_baseline else s.normalized
                    min_raw = 0.0 if zero_rest_baseline else s.raw_value
                    st = _KeyCaptureStats(
                        device_id=s.device_id,
                        key_id=s.key_id,
                        raw_unit=s.raw_unit,
                        baseline_norm=baseline,
                        min_norm=min_norm,
                        max_norm=s.normalized,
                        min_raw=min_raw,
                        max_raw=s.raw_value,
                        peak_delta=abs(s.normalized - baseline),
                        samples=1,
                    )
                    self.stats[key] = st
                else:
                    if s.normalized < st.min_norm:
                        st.min_norm = s.normalized
                    if s.normalized > st.max_norm:
                        st.max_norm = s.normalized
                    if s.raw_value < st.min_raw:
                        st.min_raw = s.raw_value
                    if s.raw_value > st.max_raw:
                        st.max_raw = s.raw_value
                    st.samples += 1
                    st.peak_delta = max(
                        st.peak_delta,
                        st.max_norm - st.min_norm,
                        abs(s.normalized - st.baseline_norm),
                    )

                if (
                    self.auto_lock_delta is not None
                    and self.locked_key is None
                    and st.peak_delta >= self.auto_lock_delta
                ):
                    self.locked_key = key

    def best_candidate(self) -> _KeyCaptureStats | None:
        with self._lock:
            if self.locked_key is not None and self.locked_key in self.stats:
                return self.stats[self.locked_key]
            if not self.stats:
                return None

            def _score(st: _KeyCaptureStats) -> tuple[float, int]:
                desc = self._descriptor_lookup(st.device_id)
                # Prefer Tier 1 HID over Tier 3 Gamepad on near-equal deltas
                tier_bonus = 1 if (desc is not None and desc.backend == "hid") else 0
                return (st.peak_delta, tier_bonus)

            return max(self.stats.values(), key=_score)


class MidiEngine:
    """Runs multi-device input -> per-binding DSP -> MIDI CC loop at configured tick rate."""

    def __init__(
        self,
        config: AppConfig,
        midi: MidiOutputBackend | None = None,
        device_manager: DeviceManager | None = None,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self.config = config
        self._clock = clock
        self.midi: MidiOutputBackend = midi if midi is not None else create_midi_backend()
        self.device_manager: DeviceManager = (
            device_manager
            if device_manager is not None
            else create_default_device_manager(config.backends, clock=clock)
        )

        self._dsp_map: dict[str, PedalDSP] = {}
        self._resolved_device_by_binding: dict[str, str] = {}
        self._state_lock = threading.Lock()
        self._pending_safe_release: set[str] = set()
        self._learn_capture: _LearnCaptureState | None = None

        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._stopped: bool = False
        self._learn_mute_until: float = 0.0
        self._last_tick_ts: float | None = None
        self._reconnect_requested: bool = False
        self._reconnect_earliest_ts: float = 0.0
        self._resume_requested: bool = False
        self._last_hotplug_check_ts: float = 0.0

        active = config.active_binding
        self._get_dsp(active)
        self.snapshot = EngineSnapshot(
            raw_unit=active.source.raw_unit,
            key_label=active.source.key_label or format_key_label(active.source.key_id),
        )

        self.device_manager.add_sample_listener(self._on_samples)
        self.device_manager.add_status_listener(self._on_device_status)

    @property
    def dsp(self) -> PedalDSP:
        """Return the PedalDSP for the currently active binding (back-compat convenience)."""
        return self._get_dsp(self.config.active_binding)

    def _get_dsp(self, binding: BindingConfig) -> PedalDSP:
        with self._state_lock:
            dsp = self._dsp_map.get(binding.id)
            if dsp is None:
                dsp = PedalDSP(binding.dsp)
                self._dsp_map[binding.id] = dsp
            else:
                dsp.cfg = binding.dsp
            return dsp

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

    def _copy_descriptor_metadata(self, desc: InputDeviceDescriptor) -> None:
        self.snapshot.input_backend = desc.protocol_id or desc.backend
        self.snapshot.input_tier = infer_backend_tier(
            desc.backend,
            explicit_tier=self.device_manager.get_backend_tier(desc.backend),
        )
        self.snapshot.transport_mode = desc.transport_mode.value
        self.snapshot.device_id = desc.device_id
        self.snapshot.device_name = desc.product_name
        self.snapshot.protocol_id = desc.protocol_id
        self.snapshot.vendor_id = desc.vendor_id
        self.snapshot.product_id = desc.product_id

    def _apply_descriptor_to_snapshot(
        self,
        desc: InputDeviceDescriptor,
        binding: BindingConfig,
        *,
        status_override: DeviceStatus | None = None,
        message_override: str | None = None,
    ) -> None:
        st = status_override if status_override is not None else desc.status
        msg = message_override if message_override is not None else desc.status_message
        self._copy_descriptor_metadata(desc)
        self.snapshot.input_connected = st in (DeviceStatus.READY, DeviceStatus.POLLING_STOCK_WARNING)
        self.snapshot.raw_unit = desc.raw_unit or binding.source.raw_unit
        self.snapshot.key_label = binding.source.key_label or format_key_label(binding.source.key_id)
        self.snapshot.device_status = st
        self.snapshot.status_message = msg or f"Connected: {desc.product_name}"

    def connect_input(self, start_threads: bool = True) -> bool:
        """Discover and open all ready input devices across tiers, syncing watched keys."""
        if self._stopped or self._stop_event.is_set():
            return False
        needs_tier2 = any(
            b.enabled and (b.source.backend == "wooting_sdk" or b.source.protocol_id == "wooting_sdk")
            for b in self.config.bindings
        )
        opened = self.device_manager.open_all_ready(start_thread=start_threads, probe_tier2=needs_tier2)
        self._sync_watched_keys()

        active_binding = self.config.active_binding
        matched_desc = self._find_descriptor_for_binding(active_binding, opened)

        if matched_desc is not None:
            self._resolved_device_by_binding[active_binding.id] = matched_desc.device_id
            st, msg = self.device_manager.get_device_status(matched_desc.device_id)
            self._apply_descriptor_to_snapshot(
                matched_desc,
                active_binding,
                status_override=st,
                message_override=msg or matched_desc.status_message,
            )
            return self.snapshot.input_connected

        # Surface the most informative diagnostic status if no ready device opened
        self.snapshot.input_connected = False
        statuses = self.device_manager.get_all_statuses()
        for did, (st, msg) in statuses.items():
            if st in (
                DeviceStatus.BUSY_IN_USE,
                DeviceStatus.NEEDS_VENDOR_SOFTWARE,
                DeviceStatus.PERMISSION_DENIED,
                DeviceStatus.UNSUPPORTED_HARDWARE,
            ):
                desc = self.device_manager.get_descriptor(did)
                self.snapshot.device_id = did
                self.snapshot.device_status = st
                self.snapshot.status_message = msg or st.value
                if desc is not None:
                    self._copy_descriptor_metadata(desc)
                return False

        self.snapshot.device_status = DeviceStatus.DISCONNECTED
        self.snapshot.status_message = "No supported Hall Effect or Gamepad input devices found."
        return False

    def reconnect_inputs(
        self,
        start_threads: bool = True,
        *,
        force_reset_unhealthy: bool = False,
    ) -> bool:
        """Re-scan and reconnect input devices cleanly (used by hotplug, resume, and Reconnect UI)."""
        if force_reset_unhealthy:
            self.device_manager.reset_unhealthy_sessions()
        return self.connect_input(start_threads=start_threads)

    def notify_device_change(self, debounce_sec: float = _HOTPLUG_DEBOUNCE_SEC) -> None:
        """Signal that OS USB/HID devices changed (safe to call from Win32 WndProc or GUI thread)."""
        with self._state_lock:
            self._reconnect_requested = True
            self._reconnect_earliest_ts = self._clock() + max(0.0, float(debounce_sec))

    def notify_power_resume(self) -> None:
        """Signal that the host resumed from sleep/standby (resets EMA and triggers handle probe/reconnect)."""
        with self._state_lock:
            self._resume_requested = True
            self._reconnect_requested = True
            self._reconnect_earliest_ts = self._clock()

    def process_pending_hotplug(
        self,
        now: float | None = None,
        *,
        start_threads: bool = True,
        allow_periodic: bool = False,
    ) -> bool:
        """Execute pending hotplug/resume recovery if due. Returns True if a reconnect attempt ran."""
        if self._learn_capture is not None:
            return False

        ts = self._clock() if now is None else float(now)
        do_resume = False
        do_reconnect = False

        with self._state_lock:
            if self._resume_requested:
                do_resume = True
                self._resume_requested = False
            if self._reconnect_requested and ts >= self._reconnect_earliest_ts:
                do_reconnect = True
                self._reconnect_requested = False

        if do_resume:
            self.snapshot.resume_recovery_count += 1
            with self._state_lock:
                dsps = list(self._dsp_map.values())
            for dsp in dsps:
                dsp.reset_smoothing()
            self._last_hotplug_check_ts = ts
            self.reconnect_inputs(start_threads=start_threads, force_reset_unhealthy=True)
            return True

        if do_reconnect:
            self._last_hotplug_check_ts = ts
            self.reconnect_inputs(start_threads=start_threads, force_reset_unhealthy=True)
            return True

        if (
            allow_periodic
            and not self.snapshot.input_connected
            and (ts - self._last_hotplug_check_ts) >= _HOTPLUG_POLL_INTERVAL_SEC
        ):
            self._last_hotplug_check_ts = ts
            self.reconnect_inputs(start_threads=start_threads, force_reset_unhealthy=False)
            return True

        return False

    def get_diagnostic_banner(self, platform: str | None = None) -> DiagnosticBanner | None:
        """Return the highest-priority actionable diagnostic banner for current devices."""
        active = self.config.active_binding
        active_did = (
            self.snapshot.device_id
            or active.source.device_id
            or self._resolved_device_by_binding.get(active.id, "")
        )
        return select_primary_diagnostic(
            self.device_manager.get_descriptors(),
            self.device_manager.get_all_statuses(),
            active_device_id=active_did,
            active_connected=self.snapshot.input_connected,
            platform=platform,
        )

    def release_active_midi(self) -> None:
        """Send CC min / Gate CC 0 for any active or latched bindings before resetting config."""
        if not self.midi.is_open:
            return
        for binding in list(self.config.bindings):
            if not binding.enabled:
                continue
            prev_snap = self.snapshot.binding_snapshots.get(binding.id)
            with self._state_lock:
                dsp = self._dsp_map.get(binding.id)
            cc_min = max(0, min(127, binding.dsp.cc_min))
            had_cc = (
                (prev_snap is not None and prev_snap.cc_value != cc_min)
                or (dsp is not None and dsp._last_cc_int >= 0 and dsp._last_cc_int != cc_min)
            )
            had_gate = (
                (prev_snap is not None and prev_snap.gate_value != 0)
                or (dsp is not None and dsp._gate_active)
            )
            if had_cc:
                self.midi.send_cc(binding.midi.channel, binding.midi.cc_number, cc_min)
            if binding.dsp.gate_enabled and had_gate:
                self.midi.send_cc(binding.midi.channel, binding.dsp.gate_cc, 0)

    def reset_state_after_config_reset(self) -> None:
        """Clear cached binding resolution, DSP state, and live meters after resetting config to defaults."""
        active = self.config.active_binding
        with self._state_lock:
            self._pending_safe_release.clear()
            self._resolved_device_by_binding.clear()
            self._dsp_map = {active.id: PedalDSP(active.dsp)}
        self.snapshot.raw_value = 0.0
        self.snapshot.raw_unit = active.source.raw_unit
        self.snapshot.normalized_travel = 0.0
        self.snapshot.cc_value = 0
        self.snapshot.gate_value = 0
        self.snapshot.key_label = ""
        self.snapshot.binding_snapshots.clear()
        self._sync_watched_keys()

    def _binding_vid_pid(self, src: DeviceBindingRef) -> tuple[int, int] | None:
        if src.vendor_id and src.product_id:
            return (int(src.vendor_id), int(src.product_id))
        if src.device_id:
            desc = self.device_manager.get_descriptor(src.device_id)
            if desc is not None and desc.vendor_id and desc.product_id:
                return (desc.vendor_id, desc.product_id)
            parts = src.device_id.partition("#")[0].split(":")
            if len(parts) >= 3 and parts[0] in ("hid", "wooting_sdk"):
                try:
                    vid, pid = int(parts[1], 16), int(parts[2], 16)
                    if vid and pid:
                        return (vid, pid)
                except ValueError:
                    pass
        return None

    def _find_descriptor_for_binding(
        self,
        binding: BindingConfig,
        candidates: list[InputDeviceDescriptor] | None = None,
    ) -> InputDeviceDescriptor | None:
        pool = candidates if candidates is not None else self.device_manager.get_active_descriptors()
        if not pool:
            return None

        statuses = self.device_manager.get_all_statuses()
        healthy_set = (DeviceStatus.READY, DeviceStatus.POLLING_STOCK_WARNING)
        ordered = sorted(
            pool,
            key=lambda d: 0
            if (statuses[d.device_id][0] if d.device_id in statuses else d.status) in healthy_set
            else 1,
        )

        src = binding.source
        exact_unhealthy: InputDeviceDescriptor | None = None
        if src.device_id:
            for d in ordered:
                if d.device_id == src.device_id:
                    st = statuses[d.device_id][0] if d.device_id in statuses else d.status
                    if st in healthy_set:
                        return d
                    exact_unhealthy = d
                    break

        vp = self._binding_vid_pid(src)
        if vp is not None:
            for d in ordered:
                st = statuses[d.device_id][0] if d.device_id in statuses else d.status
                if (
                    st in healthy_set
                    and self.device_manager.get_backend_tier(d.backend) == 2
                    and (d.vendor_id, d.product_id) == vp
                ):
                    return d

        if exact_unhealthy is not None:
            return exact_unhealthy

        if src.protocol_id:
            for d in ordered:
                if d.protocol_id == src.protocol_id:
                    return d

        if src.backend and src.backend != "auto":
            for d in ordered:
                if d.backend == src.backend:
                    return d

        return ordered[0]

    def _sync_watched_keys(self) -> None:
        """Compute minimal watched key sets per open device (or None while learning)."""
        if self._learn_capture is not None:
            self.device_manager.set_watched_keys(None)
            return

        active_descs = self.device_manager.get_active_descriptors()
        watched_by_device: dict[str, set[str] | None] = {d.device_id: set() for d in active_descs}
        statuses = self.device_manager.get_all_statuses()
        healthy_ids = {
            d.device_id
            for d in active_descs
            if statuses.get(d.device_id, (d.status, ""))[0]
            in (DeviceStatus.READY, DeviceStatus.POLLING_STOCK_WARNING)
        }

        for binding in self.config.bindings:
            if not binding.enabled:
                continue
            src = binding.source
            if not src.key_id:
                continue

            if src.device_id and src.device_id in watched_by_device:
                target_set = watched_by_device[src.device_id]
                if target_set is not None:
                    target_set.add(src.key_id)
                if src.device_id in healthy_ids:
                    continue

            # Tier 1 -> Tier 2 fallback: match healthy Tier 2 session with same (VID, PID)
            # when the binding's Tier 1 device_id is not open/healthy.
            vp = self._binding_vid_pid(src)
            matched_tier2_fallback = False
            if vp is not None:
                for desc in active_descs:
                    if (
                        desc.device_id in healthy_ids
                        and self.device_manager.get_backend_tier(desc.backend) == 2
                        and (desc.vendor_id, desc.product_id) == vp
                    ):
                        target_set = watched_by_device[desc.device_id]
                        if target_set is not None:
                            target_set.add(src.key_id)
                        matched_tier2_fallback = True

            if src.device_id and (src.device_id in watched_by_device or matched_tier2_fallback):
                continue

            # Fallback matching for bindings without an explicit device_id (e.g. migrated v2 configs)
            for desc in active_descs:
                if src.protocol_id and desc.protocol_id != src.protocol_id:
                    continue
                if src.backend and src.backend != "auto" and desc.backend != src.backend:
                    continue
                target_set = watched_by_device[desc.device_id]
                if target_set is not None:
                    target_set.add(src.key_id)

        self.device_manager.set_watched_keys(watched_by_device)

    # ------------------------------------------------------------ Lock-Free Learn Capture
    def begin_learn_capture(
        self,
        auto_lock_delta: float | None = None,
        start_threads: bool = True,
    ) -> bool:
        """Enter lock-free LEARN_CAPTURE mode without closing active sessions."""
        if self._stopped or self._stop_event.is_set():
            return False
        opened = self.device_manager.open_all_ready(start_thread=start_threads, probe_tier2=True)
        if not opened and not self.device_manager.get_active_descriptors():
            return False

        capture = _LearnCaptureState(
            auto_lock_delta=auto_lock_delta,
            descriptor_lookup=self.device_manager.get_descriptor,
        )

        self._learn_capture = capture
        self.device_manager.set_watched_keys(None)
        return True

    def is_learn_locked(self) -> bool:
        capture = self._learn_capture
        return capture is not None and capture.locked_key is not None

    def get_learn_preview(self) -> tuple[str, str, float] | None:
        """Return (device_name, key_label, peak_delta) for the strongest candidate during LEARN_CAPTURE."""
        capture = self._learn_capture
        if capture is None:
            return None
        best = capture.best_candidate()
        if best is None or best.peak_delta < 0.02:
            return None
        desc = self.device_manager.get_descriptor(best.device_id)
        dev_name = desc.product_name if desc is not None else ""
        return (dev_name, format_key_label(best.key_id), best.peak_delta)

    def cancel_learn_capture(self) -> None:
        self._learn_capture = None
        self._sync_watched_keys()

    def finish_learn_capture(
        self,
        min_delta: float = 0.05,
        target_binding: BindingConfig | None = None,
        *,
        force_custom_range: bool | None = None,
    ) -> tuple[bool, str]:
        """Finalize LEARN_CAPTURE, binding the strongest normalized switch movement."""
        capture = self._learn_capture
        self._learn_capture = None
        self._sync_watched_keys()

        if capture is None:
            return False, "Learn capture was not active."

        best = capture.best_candidate()
        if best is None or best.peak_delta < min_delta:
            return False, "No analog switch movement detected. Try pressing firmly and releasing."

        binding = target_binding if target_binding is not None else self.config.active_binding
        desc = self.device_manager.get_descriptor(best.device_id)
        label = format_key_label(best.key_id)

        binding.source.device_id = best.device_id
        binding.source.key_id = best.key_id
        binding.source.key_label = label
        binding.source.raw_unit = best.raw_unit
        binding.source.raw_min = best.min_raw
        binding.source.raw_max = best.max_raw

        if desc is not None:
            binding.source.backend = desc.backend
            binding.source.protocol_id = desc.protocol_id
            binding.source.vendor_id = desc.vendor_id or None
            binding.source.product_id = desc.product_id or None
            binding.source.device_name = desc.product_name
            default_custom = not desc.is_precalibrated
        else:
            default_custom = best.max_raw > best.min_raw

        if force_custom_range is None:
            binding.source.use_custom_range = default_custom
        else:
            binding.source.use_custom_range = bool(force_custom_range) and (best.max_raw > best.min_raw)

        self._resolved_device_by_binding[binding.id] = best.device_id
        self._get_dsp(binding).reset()
        self._sync_watched_keys()

        if binding.id == self.config.active_binding.id and desc is not None:
            st, st_msg = self.device_manager.get_device_status(desc.device_id)
            self._apply_descriptor_to_snapshot(
                desc,
                binding,
                status_override=st,
                message_override=st_msg or desc.status_message,
            )

        dev_prefix = f"{desc.product_name} · " if desc is not None else ""
        if binding.source.use_custom_range:
            if binding.source.raw_unit == "um":
                msg = f"Calibrated {dev_prefix}{label} ({best.min_raw:.0f} → {best.max_raw:.0f} µm)"
            else:
                msg = f"Calibrated {dev_prefix}{label} ({best.min_raw:.2f} → {best.max_raw:.2f})"
        elif binding.source.raw_unit == "um" and capture.auto_lock_delta is None:
            msg = f"Bound {dev_prefix}{label} ({best.min_raw:.0f} → {best.max_raw:.0f} µm)"
        else:
            msg = f"Bound {dev_prefix}{label}"
        return True, msg

    def _run_blocking_learn(
        self,
        *,
        duration_sec: float,
        auto_lock_delta: float | None,
        force_custom_range: bool | None,
    ) -> tuple[bool, str]:
        if not self.begin_learn_capture(auto_lock_delta=auto_lock_delta):
            return False, "No Hall Effect HID or Gamepad devices detected."

        deadline = self._clock() + max(0.05, float(duration_sec))
        while self._clock() < deadline:
            if self._stopped or self._stop_event.is_set():
                self.cancel_learn_capture()
                return False, "Engine stopped."
            if auto_lock_delta is not None and self.is_learn_locked():
                break
            time.sleep(0.005)

        if self._stopped or self._stop_event.is_set():
            self.cancel_learn_capture()
            return False, "Engine stopped."

        return self.finish_learn_capture(min_delta=0.05, force_custom_range=force_custom_range)

    def bind_key(
        self,
        duration_sec: float = 10.0,
        auto_lock_delta: float = SMART_BIND_AUTO_LOCK_DELTA,
    ) -> tuple[bool, str]:
        """Smart Bind: locks immediately as soon as any analog switch moves by >= auto_lock_delta."""
        return self._run_blocking_learn(
            duration_sec=duration_sec,
            auto_lock_delta=auto_lock_delta,
            force_custom_range=None,
        )

    def calibrate_range(self, duration_sec: float = 4.0) -> tuple[bool, str]:
        """Optional full-travel range calibration for raw/uncalibrated axes or custom travel spans."""
        return self._run_blocking_learn(
            duration_sec=duration_sec,
            auto_lock_delta=None,
            force_custom_range=True,
        )

    def detect_and_calibrate(
        self,
        duration_sec: float = 4.0,
        auto_lock_delta: float | None = None,
    ) -> tuple[bool, str]:
        """Monitor all active devices without racing _run_loop() and bind the moved switch."""
        return self._run_blocking_learn(
            duration_sec=duration_sec,
            auto_lock_delta=auto_lock_delta,
            force_custom_range=None,
        )

    def trigger_learn_sweep(self) -> None:
        """Temporarily mute live sensor output and send a clean 0->127->0 CC sweep."""
        self._learn_mute_until = self._clock() + 1.0
        midi_target = self.config.active_binding.midi
        self.midi.send_learn_sweep(midi_target.channel, midi_target.cc_number)

    # ------------------------------------------------------------ Callbacks & Lifecycle
    def _on_samples(self, samples: list[AnalogSample]) -> None:
        capture = self._learn_capture
        if capture is not None:
            capture.record_samples(samples)

    def _on_device_status(self, device_id: str, status: DeviceStatus, message: str) -> None:
        unhealthy = (
            DeviceStatus.DISCONNECTED,
            DeviceStatus.BUSY_IN_USE,
            DeviceStatus.ERROR,
            DeviceStatus.PERMISSION_DENIED,
        )
        if status in unhealthy:
            with self._state_lock:
                self._pending_safe_release.add(device_id)

        active = self.config.active_binding
        active_did = active.source.device_id or self._resolved_device_by_binding.get(active.id, "")
        if device_id == active_did or not active_did:
            self.snapshot.device_status = status
            if message:
                self.snapshot.status_message = message
            if status in unhealthy:
                self.snapshot.input_connected = False
            elif status in (DeviceStatus.READY, DeviceStatus.POLLING_STOCK_WARNING):
                self.snapshot.input_connected = True
        elif (
            not active.source.device_id
            and not self.snapshot.input_connected
            and status == DeviceStatus.READY
        ):
            desc = self.device_manager.get_descriptor(device_id)
            if desc is not None:
                self._resolved_device_by_binding[active.id] = device_id
                self._apply_descriptor_to_snapshot(
                    desc,
                    active,
                    status_override=status,
                    message_override=message or desc.status_message,
                )

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stopped = False
        self.device_manager._closed = False
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._run_loop, name="he2midi-engine", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stopped = True
        self._stop_event.set()
        self.device_manager._closed = True
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._thread = None
        self.device_manager.close_all()
        self.midi.close()

    # ------------------------------------------------------------ Deterministic Tick Loop
    def _flush_safe_releases(self, now: float) -> None:
        with self._state_lock:
            if not self._pending_safe_release:
                return
            released_ids = set(self._pending_safe_release)
            self._pending_safe_release.clear()

        active_id = self.config.active_binding.id
        for binding in self.config.bindings:
            if not binding.enabled:
                continue
            bound_did = binding.source.device_id or self._resolved_device_by_binding.get(binding.id, "")
            if bound_did not in released_ids:
                continue

            dsp = self._get_dsp(binding)
            prev_snap = self.snapshot.binding_snapshots.get(binding.id)
            had_gate = prev_snap is not None and prev_snap.gate_value != 0

            dsp.reset()
            out = dsp.process(0.0, dt=0.0, now=now)

            if self.midi.is_open:
                self.midi.send_cc(binding.midi.channel, binding.midi.cc_number, out.cc_value)
                if binding.dsp.gate_enabled and (had_gate or out.gate_changed):
                    self.midi.send_cc(binding.midi.channel, binding.dsp.gate_cc, 0)

            st, _ = self.device_manager.get_device_status(bound_did)
            bsnap = BindingSnapshot(
                binding_id=binding.id,
                device_id=bound_did,
                key_id=binding.source.key_id,
                key_label=binding.source.key_label or format_key_label(binding.source.key_id),
                raw_value=0.0,
                raw_unit=binding.source.raw_unit,
                normalized_travel=0.0,
                cc_value=out.cc_value,
                gate_value=0,
                connected=False,
                device_status=st,
            )
            self.snapshot.binding_snapshots[binding.id] = bsnap
            if binding.id == active_id:
                self.snapshot.raw_value = 0.0
                self.snapshot.normalized_travel = 0.0
                self.snapshot.cc_value = out.cc_value
                self.snapshot.gate_value = 0
                self.snapshot.input_connected = False
                self.snapshot.device_status = st

    def _sample_to_normalized(self, binding: BindingConfig, sample: AnalogSample) -> float:
        src = binding.source
        if src.use_custom_range and src.raw_max > src.raw_min:
            span = max(1e-6, src.raw_max - src.raw_min)
            return max(0.0, min(1.0, (sample.raw_value - src.raw_min) / span))
        return max(0.0, min(1.0, sample.normalized))

    def tick(self, now: float | None = None) -> None:
        """Advance engine DSP and MIDI output by one tick (callable directly in virtual-clock tests)."""
        ts = self._clock() if now is None else float(now)
        if self._last_tick_ts is None:
            dt = 0.0
        else:
            dt = max(0.0, ts - self._last_tick_ts)
        self._last_tick_ts = ts

        # Sleep / resume jump guard (R11): reset transient EMA state & clamp dt
        if dt > _RESUME_DT_THRESHOLD_SEC:
            self.snapshot.resume_recovery_count += 1
            with self._state_lock:
                dsps = list(self._dsp_map.values())
            for dsp in dsps:
                dsp.reset_smoothing()
            dt = 0.002

        # Always process disconnect / busy safe releases immediately
        self._flush_safe_releases(ts)

        # Skip live MIDI CC updates during learn sweep mute or LEARN_CAPTURE
        if ts < self._learn_mute_until or self._learn_capture is not None:
            return

        active_id = self.config.active_binding.id
        for binding in self.config.bindings:
            if not binding.enabled or not binding.source.key_id:
                continue

            sample = self.device_manager.resolve_sample(
                device_id=binding.source.device_id,
                key_id=binding.source.key_id,
                backend=binding.source.backend,
                protocol_id=binding.source.protocol_id,
                vendor_id=binding.source.vendor_id,
                product_id=binding.source.product_id,
            )
            if sample is None:
                continue

            self._resolved_device_by_binding[binding.id] = sample.device_id
            dev_status, _ = self.device_manager.get_device_status(sample.device_id)
            if dev_status in (
                DeviceStatus.DISCONNECTED,
                DeviceStatus.BUSY_IN_USE,
                DeviceStatus.ERROR,
                DeviceStatus.PERMISSION_DENIED,
            ):
                continue

            raw_norm = self._sample_to_normalized(binding, sample)
            dsp = self._get_dsp(binding)
            out = dsp.process(raw_norm, dt, ts)

            bsnap = BindingSnapshot(
                binding_id=binding.id,
                device_id=sample.device_id,
                key_id=sample.key_id,
                key_label=binding.source.key_label or format_key_label(sample.key_id),
                raw_value=sample.raw_value,
                raw_unit=sample.raw_unit or binding.source.raw_unit,
                normalized_travel=out.normalized_travel,
                cc_value=out.cc_value,
                gate_value=out.gate_value,
                connected=True,
                device_status=dev_status,
            )
            self.snapshot.binding_snapshots[binding.id] = bsnap

            if binding.id == active_id:
                desc = self.device_manager.get_descriptor(sample.device_id)
                self.snapshot.raw_value = sample.raw_value
                self.snapshot.raw_unit = bsnap.raw_unit
                self.snapshot.normalized_travel = out.normalized_travel
                self.snapshot.cc_value = out.cc_value
                self.snapshot.gate_value = out.gate_value
                self.snapshot.input_connected = True
                self.snapshot.device_id = sample.device_id
                self.snapshot.key_label = bsnap.key_label
                self.snapshot.device_status = dev_status
                if desc is not None:
                    self._copy_descriptor_metadata(desc)

            if self.midi.is_open:
                if out.cc_changed:
                    self.midi.send_cc(binding.midi.channel, binding.midi.cc_number, out.cc_value)
                if binding.dsp.gate_enabled and out.gate_changed:
                    self.midi.send_cc(binding.midi.channel, binding.dsp.gate_cc, out.gate_value)

    def _run_loop(self) -> None:
        tick_hz = max(50, min(2000, int(self.config.backends.engine_tick_hz)))
        target_dt = 1.0 / tick_hz
        self._last_tick_ts = self._clock()

        with _windows_high_res_timer(1):
            while not self._stop_event.is_set():
                now = self._clock()
                self.process_pending_hotplug(now, start_threads=True, allow_periodic=True)
                self.tick(now)

                elapsed = self._clock() - now
                sleep_for = target_dt - elapsed
                if sleep_for > 0:
                    self._stop_event.wait(sleep_for)
