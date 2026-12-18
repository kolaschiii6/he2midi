"""Multi-tier DeviceManager orchestrating isolated input sessions and a thread-safe sample store."""

from __future__ import annotations

import sys
import threading
import time
from typing import Callable, Iterable, Sequence

from ..config import BackendConfig
from .base import (
    AnalogInputBackend,
    AnalogSample,
    DeviceBackendError,
    DeviceSession,
    DeviceStatus,
    InputDeviceDescriptor,
    SampleCallback,
    StatusCallback,
)
from .gamepad_win import GamepadWinBackend
from .hid_backend import HidBackend
from .wooting_sdk import WootingSdkBackend


_HEALTHY_STATUSES = (DeviceStatus.READY, DeviceStatus.POLLING_STOCK_WARNING)
_OPENABLE_STATUSES = (
    DeviceStatus.READY,
    DeviceStatus.POLLING_STOCK_WARNING,
    DeviceStatus.NEEDS_VENDOR_SOFTWARE,
)


def _stop_sessions_quietly(sessions: Iterable[DeviceSession]) -> None:
    for session in sessions:
        try:
            session.stop()
        except Exception:
            pass


def _discover_safe(backend: AnalogInputBackend) -> list[InputDeviceDescriptor]:
    try:
        return backend.discover()
    except Exception:
        return []


def _is_tier2_suppressed(
    backend: AnalogInputBackend,
    desc: InputDeviceDescriptor,
    healthy_tier1_vid_pids: set[tuple[int, int]],
) -> bool:
    return (
        backend.tier == 2
        and bool(desc.vendor_id)
        and bool(desc.product_id)
        and (desc.vendor_id, desc.product_id) in healthy_tier1_vid_pids
    )


def _parse_device_vid_pid(device_id: str) -> tuple[int, int] | None:
    parts = device_id.partition("#")[0].split(":")
    if len(parts) >= 3 and parts[0] in ("hid", "wooting_sdk"):
        try:
            vid = int(parts[1], 16)
            pid = int(parts[2], 16)
            if vid and pid:
                return (vid, pid)
        except ValueError:
            return None
    return None


class DeviceManager:
    """Discovers, prioritizes, and runs isolated DeviceSessions across all input tiers."""

    def __init__(
        self,
        backends: Sequence[AnalogInputBackend],
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._backends: list[AnalogInputBackend] = sorted(
            backends, key=lambda b: (b.tier, b.name)
        )
        self._backend_by_name: dict[str, AnalogInputBackend] = {
            b.name: b for b in self._backends
        }
        self._clock = clock

        self._lock = threading.Lock()
        self._closed: bool = False
        self._descriptors: dict[str, InputDeviceDescriptor] = {}
        self._sessions: dict[str, DeviceSession] = {}
        self._samples: dict[tuple[str, str], AnalogSample] = {}
        self._statuses: dict[str, tuple[DeviceStatus, str]] = {}

        self._sample_listeners: list[SampleCallback] = []
        self._status_listeners: list[StatusCallback] = []

    def add_sample_listener(self, callback: SampleCallback) -> None:
        with self._lock:
            if callback not in self._sample_listeners:
                self._sample_listeners.append(callback)

    def remove_sample_listener(self, callback: SampleCallback) -> None:
        with self._lock:
            if callback in self._sample_listeners:
                self._sample_listeners.remove(callback)

    def add_status_listener(self, callback: StatusCallback) -> None:
        with self._lock:
            if callback not in self._status_listeners:
                self._status_listeners.append(callback)

    def remove_status_listener(self, callback: StatusCallback) -> None:
        with self._lock:
            if callback in self._status_listeners:
                self._status_listeners.remove(callback)

    def _record_discovered_descriptor(self, desc: InputDeviceDescriptor) -> None:
        with self._lock:
            existing_sess = self._sessions.get(desc.device_id)
            if existing_sess is not None and getattr(existing_sess, "is_running", True):
                self._descriptors[desc.device_id] = existing_sess.descriptor
            else:
                self._descriptors[desc.device_id] = desc
                self._statuses[desc.device_id] = (desc.status, desc.status_message)

    def _close_suppressed_tier2_sessions(
        self,
        healthy_tier1_vid_pids: set[tuple[int, int]],
    ) -> None:
        if not healthy_tier1_vid_pids:
            return
        to_close: list[DeviceSession] = []
        with self._lock:
            candidate_ids = set(self._sessions.keys()) | set(self._descriptors.keys())
            for did in candidate_ids:
                sess = self._sessions.get(did)
                desc = self._descriptors.get(did) or (sess.descriptor if sess is not None else None)
                if desc is None:
                    continue
                backend = self._backend_by_name.get(desc.backend)
                if backend is not None and _is_tier2_suppressed(backend, desc, healthy_tier1_vid_pids):
                    popped = self._sessions.pop(did, None)
                    if popped is not None:
                        to_close.append(popped)
                    self._descriptors.pop(did, None)
                    self._statuses.pop(did, None)
                    for k in [k for k in self._samples if k[0] == did]:
                        self._samples.pop(k, None)
        _stop_sessions_quietly(to_close)

    def _prune_stale_descriptors(
        self,
        discovered_ids: set[str],
        queried_backends: set[str] | None = None,
    ) -> None:
        with self._lock:
            stale_ids = [
                did
                for did, desc in self._descriptors.items()
                if did not in discovered_ids
                and did not in self._sessions
                and (queried_backends is None or desc.backend in queried_backends)
            ]
            for did in stale_ids:
                self._descriptors.pop(did, None)
                self._statuses.pop(did, None)

    def discover_all(self) -> list[InputDeviceDescriptor]:
        """Enumerate devices across all enabled tiers in priority order (Tier 1 -> Tier 2 -> Tier 3)."""
        discovered: list[InputDeviceDescriptor] = []
        healthy_tier1_vid_pids: set[tuple[int, int]] = set()

        for backend in self._backends:
            for desc in _discover_safe(backend):
                # Tier 2 (optional Wooting SDK) deduplication against healthy Tier 1 Direct HID adapters
                if (
                    backend.tier == 1
                    and desc.protocol_id != "diagnostic"
                    and desc.vendor_id
                    and desc.product_id
                ):
                    with self._lock:
                        eff_status = (
                            self._statuses[desc.device_id][0]
                            if desc.device_id in self._sessions and desc.device_id in self._statuses
                            else desc.status
                        )
                    if eff_status in _HEALTHY_STATUSES:
                        healthy_tier1_vid_pids.add((desc.vendor_id, desc.product_id))
                elif _is_tier2_suppressed(backend, desc, healthy_tier1_vid_pids):
                    continue

                discovered.append(desc)
                self._record_discovered_descriptor(desc)

        self._close_suppressed_tier2_sessions(healthy_tier1_vid_pids)
        self._prune_stale_descriptors({d.device_id for d in discovered})
        return discovered

    def reset_unhealthy_sessions(self) -> None:
        """Close any sessions currently stuck in BUSY_IN_USE, ERROR, or DISCONNECTED so reconnect reopens cleanly."""
        to_close: list[DeviceSession] = []
        with self._lock:
            for did in list(self._sessions.keys()):
                st, _ = self._statuses.get(did, (DeviceStatus.READY, ""))
                sess = self._sessions[did]
                if (
                    not getattr(sess, "is_running", True)
                    or st
                    in (
                        DeviceStatus.BUSY_IN_USE,
                        DeviceStatus.ERROR,
                        DeviceStatus.DISCONNECTED,
                        DeviceStatus.PERMISSION_DENIED,
                    )
                ):
                    to_close.append(self._sessions.pop(did))
        _stop_sessions_quietly(to_close)

    def get_backend_tier(self, backend_name: str) -> int:
        backend = self._backend_by_name.get(backend_name)
        return backend.tier if backend is not None else 0

    def get_backend(self, backend_name: str) -> AnalogInputBackend | None:
        return self._backend_by_name.get(backend_name)

    def open_device(
        self,
        descriptor: InputDeviceDescriptor,
        start_thread: bool = True,
    ) -> DeviceSession | None:
        """Open and start a DeviceSession for the given descriptor."""
        with self._lock:
            if self._closed:
                return None
            existing = self._sessions.get(descriptor.device_id)
            if existing is not None:
                is_running = getattr(existing, "is_running", True)
                if is_running:
                    return existing
                self._sessions.pop(descriptor.device_id, None)

        backend = self._backend_by_name.get(descriptor.backend)
        if backend is None:
            self._handle_status(
                descriptor.device_id,
                DeviceStatus.ERROR,
                f"Unknown input backend {descriptor.backend!r}.",
            )
            return None

        try:
            session = backend.create_session(descriptor)
            if start_thread:
                session.start(self._handle_samples, self._handle_status)
            else:
                open_fn = getattr(session, "open_handle", None)
                if callable(open_fn):
                    open_fn(self._handle_samples, self._handle_status)
                else:
                    session.start(self._handle_samples, self._handle_status)
        except DeviceBackendError as exc:
            self._handle_status(descriptor.device_id, exc.status, str(exc))
            return None
        except Exception as exc:
            self._handle_status(descriptor.device_id, DeviceStatus.ERROR, str(exc))
            return None

        effective_desc = session.descriptor
        effective_status = getattr(session, "status", effective_desc.status)
        effective_msg = getattr(session, "status_message", effective_desc.status_message)
        with self._lock:
            if self._closed:
                should_stop = True
            else:
                should_stop = False
                self._descriptors[descriptor.device_id] = effective_desc
                self._sessions[descriptor.device_id] = session
                self._statuses[descriptor.device_id] = (effective_status, effective_msg)
        if should_stop:
            _stop_sessions_quietly((session,))
            return None
        return session

    def open_all_ready(
        self,
        start_thread: bool = True,
        *,
        probe_tier2: bool = False,
    ) -> list[InputDeviceDescriptor]:
        """Discover and open ready/openable devices tier by tier with lazy Tier 2 fallback.

        Tier 1 is discovered and opened first. Tier 2 (optional Wooting SDK) is skipped when
        Tier 1 already opened at least one healthy device with no failed/degraded Tier 1 devices,
        unless ``probe_tier2=True``. Non-diagnostic ``NEEDS_VENDOR_SOFTWARE`` descriptors (e.g.
        Razer when Synapse process detection returns a false negative) are still opened so real
        analog packets can auto-promote the session to ``READY``.
        """
        if self._closed:
            return []
        opened: list[InputDeviceDescriptor] = []
        discovered_ids: set[str] = set()
        queried_backends: set[str] = set()
        healthy_tier1_vid_pids: set[tuple[int, int]] = set()
        healthy_tier1_count = 0
        has_degraded_tier1 = False

        # Pass 1: Tier 1 Direct HID backends
        for backend in self._backends:
            if backend.tier != 1:
                continue
            queried_backends.add(backend.name)
            for desc in _discover_safe(backend):
                discovered_ids.add(desc.device_id)
                self._record_discovered_descriptor(desc)
                if desc.protocol_id == "diagnostic":
                    continue
                if desc.status in _OPENABLE_STATUSES:
                    session = self.open_device(desc, start_thread=start_thread)
                    eff_status = getattr(session, "status", session.descriptor.status) if session else None
                    if session is not None:
                        opened.append(session.descriptor)
                    if eff_status in _HEALTHY_STATUSES:
                        healthy_tier1_count += 1
                        if desc.vendor_id and desc.product_id:
                            healthy_tier1_vid_pids.add((desc.vendor_id, desc.product_id))
                    else:
                        has_degraded_tier1 = True
                elif desc.status not in _HEALTHY_STATUSES:
                    has_degraded_tier1 = True

        # Stop and remove any running Tier 2 sessions superseded by recovered Tier 1 devices
        self._close_suppressed_tier2_sessions(healthy_tier1_vid_pids)
        if self._closed:
            return opened

        # Pass 2: Tier 2 (optional SDK) & Tier 3+ (Gamepads)
        skip_tier2 = (not probe_tier2) and (healthy_tier1_count > 0) and (not has_degraded_tier1)
        for backend in self._backends:
            if backend.tier == 1 or (backend.tier == 2 and skip_tier2):
                continue
            queried_backends.add(backend.name)
            for desc in _discover_safe(backend):
                if _is_tier2_suppressed(backend, desc, healthy_tier1_vid_pids):
                    continue
                discovered_ids.add(desc.device_id)
                self._record_discovered_descriptor(desc)
                if desc.protocol_id != "diagnostic" and desc.status in _OPENABLE_STATUSES:
                    session = self.open_device(desc, start_thread=start_thread)
                    if session is not None:
                        opened.append(session.descriptor)

        self._prune_stale_descriptors(discovered_ids, queried_backends=queried_backends)
        return opened

    def close_device(self, device_id: str) -> None:
        with self._lock:
            session = self._sessions.pop(device_id, None)
        if session is not None:
            _stop_sessions_quietly((session,))

    def close_all(self) -> None:
        with self._lock:
            self._closed = True
            sessions = list(self._sessions.values())
            self._sessions.clear()
        _stop_sessions_quietly(sessions)
        for backend in self._backends:
            close_fn = getattr(backend, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass

    def set_watched_keys(self, watched_by_device: dict[str, set[str] | None] | None) -> None:
        """Apply per-device watched key sets (pass None to watch all keys on every open device)."""
        with self._lock:
            items = list(self._sessions.items())

        for device_id, session in items:
            if watched_by_device is None:
                session.set_watched_keys(None)
            elif device_id in watched_by_device:
                session.set_watched_keys(watched_by_device[device_id])
            else:
                session.set_watched_keys(set())

    def step_all_sessions(self, now: float | None = None) -> list[AnalogSample]:
        """Deterministically advance all open sessions by one I/O step (for virtual-clock tests)."""
        ts = self._clock() if now is None else float(now)
        with self._lock:
            sessions = list(self._sessions.values())
        collected: list[AnalogSample] = []
        for session in sessions:
            step_fn = getattr(session, "step_once", None)
            if callable(step_fn):
                samples = step_fn(ts)
                if samples:
                    collected.extend(samples)
        return collected

    def get_descriptor(self, device_id: str) -> InputDeviceDescriptor | None:
        with self._lock:
            return self._descriptors.get(device_id)

    def get_descriptors(self) -> list[InputDeviceDescriptor]:
        with self._lock:
            return list(self._descriptors.values())

    def get_active_descriptors(self) -> list[InputDeviceDescriptor]:
        with self._lock:
            return [
                self._descriptors[did]
                for did, sess in self._sessions.items()
                if did in self._descriptors and getattr(sess, "is_running", True)
            ]

    def get_device_status(self, device_id: str) -> tuple[DeviceStatus, str]:
        with self._lock:
            return self._statuses.get(device_id, (DeviceStatus.DISCONNECTED, ""))

    def get_all_statuses(self) -> dict[str, tuple[DeviceStatus, str]]:
        with self._lock:
            return dict(self._statuses)

    def get_sample(self, device_id: str, key_id: str) -> AnalogSample | None:
        with self._lock:
            return self._samples.get((device_id, key_id))

    def get_all_samples(self) -> dict[tuple[str, str], AnalogSample]:
        with self._lock:
            return dict(self._samples)

    def resolve_sample(
        self,
        device_id: str,
        key_id: str,
        backend: str = "",
        protocol_id: str = "",
        vendor_id: int | None = None,
        product_id: int | None = None,
    ) -> AnalogSample | None:
        """Resolve latest sample for a binding, supporting migrated configs and Tier 2 fallback."""
        with self._lock:
            tier1_healthy = False
            if device_id:
                sess = self._sessions.get(device_id)
                st = self._statuses.get(device_id, (DeviceStatus.READY, ""))[0]
                if sess is not None and getattr(sess, "is_running", True) and st in _HEALTHY_STATUSES:
                    tier1_healthy = True

            if device_id and key_id:
                exact = self._samples.get((device_id, key_id))
                if exact is not None:
                    st = self._statuses.get(device_id, (DeviceStatus.READY, ""))[0]
                    if st in _HEALTHY_STATUSES:
                        return exact

            if not key_id:
                return None

            target_vp: tuple[int, int] | None = None
            if vendor_id and product_id:
                target_vp = (int(vendor_id), int(product_id))
            elif device_id:
                bound_desc = self._descriptors.get(device_id)
                if bound_desc is not None and bound_desc.vendor_id and bound_desc.product_id:
                    target_vp = (bound_desc.vendor_id, bound_desc.product_id)
                else:
                    target_vp = _parse_device_vid_pid(device_id)

            best: AnalogSample | None = None
            best_rank = 999
            for (did, kid), sample in self._samples.items():
                if kid != key_id:
                    continue
                desc = self._descriptors.get(did)
                b_obj = self._backend_by_name.get(desc.backend) if desc else None
                rank = b_obj.tier if b_obj is not None else 50
                st = self._statuses.get(
                    did,
                    (desc.status if desc is not None else DeviceStatus.READY, ""),
                )[0]
                is_tier2_fallback = (
                    not tier1_healthy
                    and target_vp is not None
                    and rank == 2
                    and desc is not None
                    and (desc.vendor_id, desc.product_id) == target_vp
                    and st in _HEALTHY_STATUSES
                )
                if not is_tier2_fallback:
                    if protocol_id and desc is not None and desc.protocol_id != protocol_id:
                        continue
                    if backend and backend != "auto" and desc is not None and desc.backend != backend:
                        continue
                if rank < best_rank:
                    best_rank = rank
                    best = sample
            return best

    def _handle_samples(self, samples: list[AnalogSample]) -> None:
        if not samples:
            return
        with self._lock:
            for s in samples:
                self._samples[(s.device_id, s.key_id)] = s
            listeners = list(self._sample_listeners)
        for listener in listeners:
            try:
                listener(samples)
            except Exception:
                pass

    def _handle_status(self, device_id: str, status: DeviceStatus, message: str) -> None:
        with self._lock:
            self._statuses[device_id] = (status, message)
            sess = self._sessions.get(device_id)
            if sess is not None:
                self._descriptors[device_id] = sess.descriptor
            if status == DeviceStatus.DISCONNECTED:
                self._sessions.pop(device_id, None)
                # Remove stale samples from the disconnected device
                stale_keys = [k for k in self._samples if k[0] == device_id]
                for k in stale_keys:
                    self._samples.pop(k, None)
            listeners = list(self._status_listeners)
        for listener in listeners:
            try:
                listener(device_id, status, message)
            except Exception:
                pass


def create_default_device_manager(
    backends_cfg: BackendConfig | None = None,
    clock: Callable[[], float] = time.perf_counter,
) -> DeviceManager:
    """Create a production DeviceManager with platform-appropriate input tiers."""
    cfg = backends_cfg if backends_cfg is not None else BackendConfig()
    backends: list[AnalogInputBackend] = []
    if cfg.enable_direct_hid:
        backends.append(HidBackend(clock=clock))
    if cfg.enable_wooting_sdk:
        backends.append(WootingSdkBackend(clock=clock))
    if cfg.enable_gamepad_fallback and sys.platform == "win32":
        backends.append(GamepadWinBackend(clock=clock))
    return DeviceManager(backends=backends, clock=clock)
