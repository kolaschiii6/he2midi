"""Mockable HID transport abstraction over cython-hidapi for production and deterministic tests."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Callable, Protocol


@dataclass(frozen=True)
class HidDeviceInfo:
    """Normalized HID device enumeration entry."""

    path: bytes
    vendor_id: int
    product_id: int
    usage_page: int
    usage: int
    interface_number: int
    manufacturer_string: str
    product_string: str
    serial_number: str


class HidHandle(Protocol):
    """Minimal HID device handle interface matching cython-hidapi."""

    def set_nonblocking(self, nonblocking: bool) -> None: ...
    def read(self, max_length: int, timeout_ms: int = 0) -> list[int]: ...
    def write(self, data: bytes | list[int]) -> int: ...
    def get_feature_report(self, report_id: int, max_length: int) -> list[int]: ...
    def send_feature_report(self, data: bytes | list[int]) -> int: ...
    def close(self) -> None: ...


class HidTransport(Protocol):
    """Production: HidApiTransport (cython-hidapi). Tests: FakeHidTransport."""

    def enumerate(self, vendor_id: int = 0, product_id: int = 0) -> list[HidDeviceInfo]: ...
    def open_path(self, path: bytes) -> HidHandle: ...


class HidApiTransport:
    """Production HID transport backed by cython-hidapi (`import hid`)."""

    def enumerate(self, vendor_id: int = 0, product_id: int = 0) -> list[HidDeviceInfo]:
        import hid

        raw_list = hid.enumerate(vendor_id, product_id)
        results: list[HidDeviceInfo] = []
        for entry in raw_list:
            raw_path = entry.get("path", b"")
            path_bytes = raw_path if isinstance(raw_path, bytes) else str(raw_path).encode("utf-8")
            results.append(
                HidDeviceInfo(
                    path=path_bytes,
                    vendor_id=int(entry.get("vendor_id", 0)),
                    product_id=int(entry.get("product_id", 0)),
                    usage_page=int(entry.get("usage_page", 0)),
                    usage=int(entry.get("usage", 0)),
                    interface_number=int(entry.get("interface_number", -1)),
                    manufacturer_string=str(entry.get("manufacturer_string") or ""),
                    product_string=str(entry.get("product_string") or ""),
                    serial_number=str(entry.get("serial_number") or ""),
                )
            )
        return results

    def open_path(self, path: bytes) -> HidHandle:
        import hid

        dev = hid.device()
        dev.open_path(path)
        return dev


class FakeHidHandle:
    """In-memory HidHandle double for unit tests and HID fixture replay."""

    def __init__(
        self,
        read_queue: list[bytes | list[int] | Exception] | None = None,
        on_write: Callable[[bytes], list[bytes | list[int]] | None] | None = None,
        feature_reports: dict[int, bytes | list[int]] | None = None,
    ) -> None:
        self._read_queue: deque[bytes | list[int] | Exception] = deque(read_queue or [])
        self._on_write = on_write
        self._feature_reports: dict[int, list[int]] = {
            rid: list(data) for rid, data in (feature_reports or {}).items()
        }
        self.written: list[bytes] = []
        self.sent_feature_reports: list[bytes] = []
        self.nonblocking: bool = False
        self.closed: bool = False

    def push_input_report(self, report: bytes | list[int] | Exception) -> None:
        self._read_queue.append(report)

    def set_nonblocking(self, nonblocking: bool) -> None:
        self.nonblocking = bool(nonblocking)

    def read(self, max_length: int, timeout_ms: int = 0) -> list[int]:
        if self.closed:
            raise OSError("HID handle is closed")
        if not self._read_queue:
            return []
        item = self._read_queue.popleft()
        if isinstance(item, Exception):
            raise item
        return list(item)[:max_length]

    def write(self, data: bytes | list[int]) -> int:
        if self.closed:
            raise OSError("HID handle is closed")
        raw = bytes(data)
        self.written.append(raw)
        if self._on_write is not None:
            replies = self._on_write(raw)
            if replies:
                for reply in replies:
                    self._read_queue.append(reply)
        return len(raw)

    def get_feature_report(self, report_id: int, max_length: int) -> list[int]:
        if self.closed:
            raise OSError("HID handle is closed")
        return list(self._feature_reports.get(report_id, []))[:max_length]

    def send_feature_report(self, data: bytes | list[int]) -> int:
        if self.closed:
            raise OSError("HID handle is closed")
        raw = bytes(data)
        self.sent_feature_reports.append(raw)
        return len(raw)

    def close(self) -> None:
        self.closed = True


class FakeHidTransport:
    """In-memory HidTransport double for hardware-free discovery and session tests."""

    def __init__(
        self,
        devices: list[HidDeviceInfo] | None = None,
        handles: dict[bytes, FakeHidHandle | Exception] | None = None,
    ) -> None:
        self.devices: list[HidDeviceInfo] = list(devices or [])
        self.handles: dict[bytes, FakeHidHandle | Exception] = dict(handles or {})

    def enumerate(self, vendor_id: int = 0, product_id: int = 0) -> list[HidDeviceInfo]:
        out: list[HidDeviceInfo] = []
        for dev in self.devices:
            if vendor_id and dev.vendor_id != vendor_id:
                continue
            if product_id and dev.product_id != product_id:
                continue
            out.append(dev)
        return out

    def open_path(self, path: bytes) -> HidHandle:
        entry = self.handles.get(path)
        if entry is None:
            raise OSError(f"FakeHidTransport: path not found {path!r}")
        if isinstance(entry, Exception):
            raise entry
        entry.closed = False
        return entry
