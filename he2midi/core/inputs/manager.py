"""Multi-tier DeviceManager orchestrating isolated input sessions and a thread-safe sample store."""

from __future__ import annotations

import sys
import threading
import time
from typing import Callable, Sequence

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

    def discover_all(self) -> list[InputDeviceDescriptor]:
        """Enumerate devices across all enabled tiers in priority order (Tier 1 -> Tier 2 -> Tier 3)."""
        discovered: list[InputDeviceDescriptor] = []
        tier1_vid_pids: set[tuple[int, int]] = set()

        for backend in self._backends:
            try:
                entries = backend.discover()
            except Exception:
                continue

            for desc in entries:
                # Tier 2 (optional Wooting SDK) deduplication against Tier 1 Direct HID adapters
                if (
                    backend.tier == 1
                    and desc.protocol_id != "diagnostic"
                    and desc.vendor_id
                    and desc.product_id
                ):
                    tier1_vid_pids.add((desc.vendor_id, desc.product_id))
                elif (
                    backend.tier == 2
                    and desc.vendor_id
                    and desc.product_id
                    and (desc.vendor_id, desc.product_id) in tier1_vid_pids
                ):
                    continue

                discovered.append(desc)
                with self._lock:
                    self._descriptors[desc.device_id] = desc
                    if desc.device_id not in self._sessions:
                        self._statuses[desc.device_id] = (desc.status, desc.status_message)

        discovered_ids = {d.device_id for d in discovered}
        with self._lock:
            stale_ids = [
                did
                for did in self._descriptors
                if did not in discovered_ids and did not in self._sessions
            ]
            for did in stale_ids:
                self._descriptors.pop(did, None)
                self._statuses.pop(did, None)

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
                    or st in (DeviceStatus.BUSY_IN_USE, DeviceStatus.ERROR, DeviceStatus.DISCONNECTED)
                ):
                    to_close.append(self._sessions.pop(did))
        for session in to_close:
            try:
                session.stop()
            except Exception:
                pass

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
            self._descriptors[descriptor.device_id] = effective_desc
            self._sessions[descriptor.device_id] = session
            self._statuses[descriptor.device_id] = (effective_status, effective_msg)
        return session

    def open_all_ready(self, start_thread: bool = True) -> list[InputDeviceDescriptor]:
        """Discover and open all currently ready (or stock-polled) devices."""
        discovered = self.discover_all()
        opened: list[InputDeviceDescriptor] = []
        for desc in discovered:
            if desc.status in (DeviceStatus.READY, DeviceStatus.POLLING_STOCK_WARNING):
                session = self.open_device(desc, start_thread=start_thread)
                if session is not None:
                    opened.append(session.descriptor)
        return opened

    def close_device(self, device_id: str) -> None:
        with self._lock:
            session = self._sessions.pop(device_id, None)
        if session is not None:
            try:
                session.stop()
            except Exception:
                pass

    def close_all(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            try:
                session.stop()
            except Exception:
                pass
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
    ) -> AnalogSample | None:
        """Resolve latest sample for a binding, supporting migrated configs with empty device_id."""
        with self._lock:
            if device_id and key_id:
                exact = self._samples.get((device_id, key_id))
                if exact is not None:
                    return exact

            if not key_id:
                return None

            best: AnalogSample | None = None
            best_rank = 999
            for (did, kid), sample in self._samples.items():
                if kid != key_id:
                    continue
                desc = self._descriptors.get(did)
                if protocol_id and desc is not None and desc.protocol_id != protocol_id:
                    continue
                if backend and backend != "auto" and desc is not None and desc.backend != backend:
                    continue
                b_obj = self._backend_by_name.get(desc.backend) if desc else None
                rank = b_obj.tier if b_obj is not None else 50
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
