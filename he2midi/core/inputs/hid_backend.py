"""Unified Tier 1 Direct HID backend and per-device push/polled I/O session."""

from __future__ import annotations

from dataclasses import replace
import threading
import time
from typing import Callable, Sequence

from .base import (
    AnalogInputBackend,
    AnalogSample,
    DeviceBackendError,
    DeviceBusyError,
    DeviceSession,
    DeviceStatus,
    InputDeviceDescriptor,
    SampleCallback,
    StatusCallback,
    TransportMode,
)
from .hardware_db import build_diagnostic_descriptor
from .hid_protocols import HID_PROTOCOL_ADAPTERS, HidProtocolAdapter
from .hid_transport import HidApiTransport, HidHandle, HidTransport


class HidDeviceSession(DeviceSession):
    """Runs isolated push-drain or bounded-poll I/O for a single Direct HID device."""

    def __init__(
        self,
        descriptor: InputDeviceDescriptor,
        adapter: HidProtocolAdapter,
        transport: HidTransport,
        clock: Callable[[], float] = time.perf_counter,
        read_timeout_ms: int = 5,
    ) -> None:
        self._descriptor = descriptor
        self._adapter = adapter
        self._transport = transport
        self._clock = clock
        self._read_timeout_ms = read_timeout_ms

        self._handle: HidHandle | None = None
        self._on_samples: SampleCallback | None = None
        self._on_status: StatusCallback | None = None
        self._watched_keys: set[str] | None = None
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self._status: DeviceStatus = descriptor.status
        self._status_message: str = descriptor.status_message
        self._consecutive_misses: int = 0

    @property
    def descriptor(self) -> InputDeviceDescriptor:
        return self._descriptor

    @property
    def status(self) -> DeviceStatus:
        return self._status

    @property
    def is_running(self) -> bool:
        return self._handle is not None and not self._stop_event.is_set()

    def set_watched_keys(self, key_ids: set[str] | None) -> None:
        with self._lock:
            self._watched_keys = set(key_ids) if key_ids is not None else None

    def open_handle(self, on_samples: SampleCallback, on_status: StatusCallback) -> None:
        """Open hardware handle without spawning a background thread (useful for deterministic tests)."""
        self._on_samples = on_samples
        self._on_status = on_status
        self._stop_event.clear()
        self._consecutive_misses = 0

        path = self._descriptor.os_path
        path_bytes = path if isinstance(path, bytes) else str(path).encode("utf-8")
        try:
            handle = self._transport.open_path(path_bytes)
        except PermissionError as exc:
            msg = (
                f"Permission denied opening {self._descriptor.product_name}. "
                "Check udev rules (Linux) or Input Monitoring permissions (macOS)."
            )
            self._set_status(DeviceStatus.PERMISSION_DENIED, msg)
            raise DeviceBackendError(msg, status=DeviceStatus.PERMISSION_DENIED) from exc
        except OSError as exc:
            msg = self._adapter.busy_message
            self._set_status(DeviceStatus.BUSY_IN_USE, msg)
            raise DeviceBusyError(msg) from exc

        try:
            self._adapter.initialize(handle)
        except OSError as exc:
            try:
                handle.close()
            except Exception:
                pass
            msg = self._adapter.busy_message
            self._set_status(DeviceStatus.BUSY_IN_USE, msg)
            raise DeviceBusyError(msg) from exc

        self._handle = handle
        self._set_status(self._descriptor.status, self._descriptor.status_message)

    def start(self, on_samples: SampleCallback, on_status: StatusCallback) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self.open_handle(on_samples, on_status)
        self._thread = threading.Thread(
            target=self._run_worker,
            name=f"he2midi-hid-{self._descriptor.protocol_id}",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        self._thread = None
        self._close_handle()

    def _close_handle(self) -> None:
        handle = self._handle
        self._handle = None
        if handle is not None:
            try:
                handle.close()
            except Exception:
                pass

    def _set_status(self, status: DeviceStatus, message: str) -> None:
        changed = status != self._status or message != self._status_message
        self._status = status
        self._status_message = message
        if changed and self._on_status is not None:
            self._on_status(self._descriptor.device_id, status, message)

    def step_once(self, now: float | None = None) -> list[AnalogSample]:
        """Execute a single deterministic I/O cycle (push-drain or bounded poll)."""
        handle = self._handle
        if handle is None or self._stop_event.is_set():
            return []

        ts = self._clock() if now is None else float(now)
        try:
            if self._adapter.transport_mode == TransportMode.PUSH:
                return self._step_push(handle, ts)
            return self._step_polled(handle, ts)
        except OSError:
            self._close_handle()
            self._stop_event.set()
            self._set_status(
                DeviceStatus.DISCONNECTED,
                f"{self._descriptor.product_name} disconnected.",
            )
            return []

    def _step_push(self, handle: HidHandle, ts: float) -> list[AnalogSample]:
        first = handle.read(64, timeout_ms=self._read_timeout_ms)
        if not first:
            return []

        latest_by_key: dict[str, AnalogSample] = {}
        report: list[int] | bytes = first
        for _ in range(64):
            parsed = self._adapter.parse_input_report(
                bytes(report),
                device_id=self._descriptor.device_id,
                timestamp=ts,
            )
            for sample in parsed:
                latest_by_key[sample.key_id] = sample
            report = handle.read(64, timeout_ms=0)
            if not report:
                break

        samples = list(latest_by_key.values())
        if samples and self._on_samples is not None:
            self._on_samples(samples)
        return samples

    def _step_polled(self, handle: HidHandle, ts: float) -> list[AnalogSample]:
        with self._lock:
            watched = set(self._watched_keys) if self._watched_keys is not None else None

        # Empty watched set means no bindings are listening to this device right now
        if watched is not None and len(watched) == 0:
            return []

        samples = self._adapter.poll_once(
            handle=handle,
            device_id=self._descriptor.device_id,
            watched_keys=watched,
            timestamp=ts,
        )
        if samples:
            self._consecutive_misses = 0
            if self._status == DeviceStatus.BUSY_IN_USE:
                self._set_status(self._descriptor.status, self._descriptor.status_message)
            if self._on_samples is not None:
                self._on_samples(samples)
            return samples

        self._consecutive_misses += 1
        if (
            self._consecutive_misses >= self._adapter.consecutive_miss_limit
            and self._status != DeviceStatus.BUSY_IN_USE
        ):
            self._set_status(DeviceStatus.BUSY_IN_USE, self._adapter.busy_message)
        return []

    def _run_worker(self) -> None:
        poll_hz = max(30, min(2000, int(self._adapter.default_poll_hz)))
        poll_dt = 1.0 / poll_hz

        while not self._stop_event.is_set() and self._handle is not None:
            t0 = self._clock()
            self.step_once(t0)
            if self._adapter.transport_mode == TransportMode.POLLED and not self._stop_event.is_set():
                elapsed = self._clock() - t0
                sleep_for = poll_dt - elapsed
                if sleep_for > 0:
                    self._stop_event.wait(sleep_for)


class HidBackend(AnalogInputBackend):
    """Tier 1 Direct HID backend managing all statically registered vendor adapters."""

    name = "hid"
    tier = 1

    def __init__(
        self,
        transport: HidTransport | None = None,
        adapters: Sequence[HidProtocolAdapter] | None = None,
        clock: Callable[[], float] = time.perf_counter,
        platform: str | None = None,
    ) -> None:
        self._transport: HidTransport = transport if transport is not None else HidApiTransport()
        self._adapters: tuple[HidProtocolAdapter, ...] = (
            tuple(adapters) if adapters is not None else HID_PROTOCOL_ADAPTERS
        )
        self._adapter_by_id: dict[str, HidProtocolAdapter] = {
            a.protocol_id: a for a in self._adapters
        }
        self._clock = clock
        self._platform = platform

    def discover(self) -> list[InputDeviceDescriptor]:
        try:
            devices = self._transport.enumerate()
        except Exception:
            return []

        matched: list[InputDeviceDescriptor] = []
        matched_vid_pid: set[tuple[int, int]] = set()
        seen_ids: dict[str, int] = {}

        for info in devices:
            for adapter in self._adapters:
                desc = adapter.match(info)
                if desc is not None:
                    # Disambiguate multiple identical devices lacking unique serial numbers
                    count = seen_ids.get(desc.device_id, 0) + 1
                    seen_ids[desc.device_id] = count
                    if count > 1:
                        desc = replace(
                            desc,
                            device_id=f"{desc.device_id}#{count}",
                            product_name=f"{desc.product_name} #{count}",
                        )
                    matched.append(desc)
                    matched_vid_pid.add((info.vendor_id, info.product_id))
                    break

        # Emit deduplicated diagnostic descriptors for known unsupported / needs-vendor-sw boards
        seen_diag: set[tuple[int, int, str]] = set()
        for info in devices:
            if (info.vendor_id, info.product_id) in matched_vid_pid:
                continue
            diag = build_diagnostic_descriptor(info, platform=self._platform)
            if diag is None:
                continue
            dedup_key = (info.vendor_id, info.product_id, info.serial_number.strip())
            if dedup_key in seen_diag:
                continue
            seen_diag.add(dedup_key)
            matched.append(diag)

        return matched

    def create_session(self, descriptor: InputDeviceDescriptor) -> HidDeviceSession:
        adapter = self._adapter_by_id.get(descriptor.protocol_id)
        if adapter is None:
            raise DeviceBackendError(
                f"No HID protocol adapter registered for protocol {descriptor.protocol_id!r}.",
                status=DeviceStatus.UNSUPPORTED_HARDWARE,
            )
        return HidDeviceSession(
            descriptor=descriptor,
            adapter=adapter,
            transport=self._transport,
            clock=self._clock,
        )
