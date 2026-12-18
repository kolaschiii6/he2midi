"""Unified Tier 1 Direct HID backend and per-device push/polled I/O session."""

from __future__ import annotations

from dataclasses import replace
import errno
import os
import sys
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


def _linux_usb_dev_path(path_str: str) -> str | None:
    """Convert a hidapi libusb path ('bus:addr:if') to '/dev/bus/usb/<bus>/<addr>'."""
    parts = path_str.split(":")
    if len(parts) != 3:
        return None
    try:
        bus = int(parts[0], 16)
        addr = int(parts[1], 16)
        int(parts[2], 16)
    except ValueError:
        return None
    return f"/dev/bus/usb/{bus:03d}/{addr:03d}"


def _is_hid_permission_error(path_bytes: bytes, exc: BaseException, platform: str) -> bool:
    """Classify HID open failures caused by missing OS permissions rather than WebHID locks."""
    if isinstance(exc, PermissionError):
        return True
    err_no = getattr(exc, "errno", None)
    if err_no in (errno.EACCES, errno.EPERM):
        return True

    msg = str(exc).lower()
    if platform.startswith("linux"):
        if any(
            tok in msg
            for tok in (
                "permission",
                "access denied",
                "libusb_error_access",
                "not permitted",
                "eacces",
                "eperm",
            )
        ):
            return True
        path_str = path_bytes.decode("utf-8", errors="ignore")
        if path_str and os.path.exists(path_str) and not os.access(path_str, os.R_OK | os.W_OK):
            return True
        usb_path = _linux_usb_dev_path(path_str)
        if usb_path and os.path.exists(usb_path) and not os.access(usb_path, os.R_OK | os.W_OK):
            return True
        return False

    if platform == "darwin":
        return any(
            tok in msg
            for tok in (
                "not permitted",
                "permission",
                "privilege",
                "input monitoring",
                "e00002e2",
                "access denied",
            )
        )

    return False


def _permission_denied_message(product_name: str, platform: str) -> str:
    if platform.startswith("linux"):
        return (
            f"Permission denied opening {product_name}. "
            "Add a udev rule granting read/write access to /dev/hidraw* and reconnect."
        )
    if platform == "darwin":
        return (
            f"Permission denied opening {product_name}. "
            "Enable Input Monitoring permission in System Settings -> Privacy & Security "
            "(or close any WebHID browser tab) and reconnect."
        )
    return (
        f"Permission denied opening {product_name}. "
        "Check udev rules (Linux) or Input Monitoring permissions (macOS)."
    )


class HidDeviceSession(DeviceSession):
    """Runs isolated push-drain or bounded-poll I/O for a single Direct HID device."""

    def __init__(
        self,
        descriptor: InputDeviceDescriptor,
        adapter: HidProtocolAdapter,
        transport: HidTransport,
        clock: Callable[[], float] = time.perf_counter,
        read_timeout_ms: int = 5,
        platform: str | None = None,
    ) -> None:
        self._descriptor = descriptor
        self._adapter = adapter
        self._transport = transport
        self._clock = clock
        self._read_timeout_ms = read_timeout_ms
        self._platform = platform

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
        self._consecutive_non_analog_reads: int = 0
        self._ever_received_samples: bool = False

    @property
    def descriptor(self) -> InputDeviceDescriptor:
        return self._descriptor

    @property
    def status(self) -> DeviceStatus:
        return self._status

    @property
    def status_message(self) -> str:
        return self._status_message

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
        self._consecutive_non_analog_reads = 0
        self._ever_received_samples = False

        path = self._descriptor.os_path
        path_bytes = path if isinstance(path, bytes) else str(path).encode("utf-8")
        plat = self._platform if self._platform is not None else sys.platform
        try:
            handle = self._transport.open_path(path_bytes)
        except OSError as exc:
            if _is_hid_permission_error(path_bytes, exc, plat):
                msg = _permission_denied_message(self._descriptor.product_name, plat)
                self._set_status(DeviceStatus.PERMISSION_DENIED, msg)
                raise DeviceBackendError(msg, status=DeviceStatus.PERMISSION_DENIED) from exc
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
        override = self._adapter.initial_status_override()
        if override is not None:
            new_status, new_msg = override
            self._descriptor = replace(
                self._descriptor,
                status=new_status,
                status_message=new_msg,
            )
            self._set_status(new_status, new_msg)
        else:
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

    def _handle_non_analog_push_read(self) -> None:
        limit = self._adapter.silent_read_limit
        if limit is None or self._ever_received_samples:
            return
        self._consecutive_non_analog_reads += 1
        if (
            self._consecutive_non_analog_reads >= limit
            and self._status != self._adapter.silent_status
        ):
            self._set_status(
                self._adapter.silent_status,
                self._adapter.silent_message or self._descriptor.status_message,
            )

    def _step_push(self, handle: HidHandle, ts: float) -> list[AnalogSample]:
        report_size = max(1, int(self._adapter.read_report_size))
        first = handle.read(report_size, timeout_ms=self._read_timeout_ms)
        if not first:
            # Push keyboards emit nothing while idle; empty reads must never trip vendor-SW warnings.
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
            report = handle.read(report_size, timeout_ms=0)
            if not report:
                break

        samples = list(latest_by_key.values())
        if samples:
            self._ever_received_samples = True
            self._consecutive_non_analog_reads = 0
            if self._status == self._adapter.silent_status and self._status != DeviceStatus.READY:
                self._descriptor = replace(
                    self._descriptor,
                    status=DeviceStatus.READY,
                    status_message="",
                )
                self._set_status(DeviceStatus.READY, "")
            if self._on_samples is not None:
                self._on_samples(samples)
        elif not self._ever_received_samples:
            self._handle_non_analog_push_read()
        return samples

    def _step_polled(self, handle: HidHandle, ts: float) -> list[AnalogSample]:
        with self._lock:
            watched = set(self._watched_keys) if self._watched_keys is not None else None

        # Empty watched set means no bindings are listening to this device right now
        if watched is not None and len(watched) == 0:
            return []

        result = self._adapter.poll_once(
            handle=handle,
            device_id=self._descriptor.device_id,
            watched_keys=watched,
            timestamp=ts,
        )
        if result.responded or result.samples:
            self._consecutive_misses = 0
            if result.responded and self._status != DeviceStatus.READY:
                override = self._adapter.initial_status_override()
                if override is not None:
                    new_status, new_msg = override
                    self._descriptor = replace(
                        self._descriptor,
                        status=new_status,
                        status_message=new_msg,
                    )
                    self._set_status(new_status, new_msg)
                elif self._status == DeviceStatus.BUSY_IN_USE:
                    self._set_status(self._descriptor.status, self._descriptor.status_message)
            elif self._status == DeviceStatus.BUSY_IN_USE:
                self._set_status(self._descriptor.status, self._descriptor.status_message)
            if result.samples and self._on_samples is not None:
                self._on_samples(result.samples)
            return result.samples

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

        plat = self._platform if self._platform is not None else sys.platform
        raw_matches: list[tuple[HidDeviceInfo, HidProtocolAdapter, InputDeviceDescriptor]] = []
        protocols_by_phys: dict[tuple[int, int, str], set[str]] = {}

        for info in devices:
            for adapter in self._adapters:
                if not adapter.supports_platform(plat):
                    continue
                desc = adapter.match(info)
                if desc is not None:
                    raw_matches.append((info, adapter, desc))
                    phys_key = (info.vendor_id, info.product_id, info.serial_number.strip())
                    protocols_by_phys.setdefault(phys_key, set()).add(adapter.protocol_id)
                    break

        matched: list[InputDeviceDescriptor] = []
        matched_vid_pid: set[tuple[int, int]] = set()
        seen_ids: dict[str, int] = {}

        for info, adapter, desc in raw_matches:
            phys_key = (info.vendor_id, info.product_id, info.serial_number.strip())
            if adapter.superseded_by and any(
                sup in protocols_by_phys.get(phys_key, ()) for sup in adapter.superseded_by
            ):
                continue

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

        # Emit deduplicated diagnostic descriptors for known unsupported / needs-vendor-sw boards
        seen_diag: set[tuple[int, int, str]] = set()
        for info in devices:
            if (info.vendor_id, info.product_id) in matched_vid_pid:
                continue
            diag = build_diagnostic_descriptor(info, platform=plat)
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
        session_adapter = adapter.create_session_adapter(descriptor)
        return HidDeviceSession(
            descriptor=descriptor,
            adapter=session_adapter,
            transport=self._transport,
            clock=self._clock,
            platform=self._platform,
        )
