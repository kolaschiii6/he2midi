"""HID transport abstraction over cython-hidapi for Tier 1 Direct HID backends."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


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
    """Abstract HID transport interface (production: HidApiTransport)."""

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
        try:
            dev.open_path(path)
        except OSError as exc:
            detail = ""
            try:
                err_fn = getattr(dev, "error", None)
                if callable(err_fn):
                    detail = str(err_fn() or "").strip()
            except Exception:
                detail = ""
            if detail and detail.lower() not in str(exc).lower():
                msg = f"{exc}: {detail}"
                if exc.errno is not None:
                    raise OSError(exc.errno, msg) from exc
                raise OSError(msg) from exc
            raise
        return dev
