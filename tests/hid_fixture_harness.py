"""Deterministic hardware-free test harness: VirtualClock, JSONL HID fixture replay, and FakeGamepadPoller."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from he2midi.core.inputs.hid_transport import HidDeviceInfo

try:
    from tests.fakes import FakeHidHandle
except ImportError:  # pragma: no cover
    from fakes import FakeHidHandle  # type: ignore[no-redef]


class VirtualClock:
    """Deterministic monotonic clock for zero-sleep, flake-free engine & DSP tests."""

    def __init__(self, start: float = 0.0) -> None:
        self._now = float(start)

    def __call__(self) -> float:
        return self._now

    def now(self) -> float:
        return self._now

    def advance(self, dt: float) -> float:
        self._now += float(dt)
        return self._now

    def set(self, value: float) -> float:
        self._now = float(value)
        return self._now


@dataclass(frozen=True)
class FixtureStep:
    t_ms: float
    kind: str  # "poll_reply", "rx", "error"
    packets: tuple[bytes, ...]
    error_message: str = ""


@dataclass(frozen=True)
class LoadedHidFixture:
    device_info: HidDeviceInfo
    steps: tuple[FixtureStep, ...]

    def build_handle(self) -> FakeHidHandle:
        """Create a FakeHidHandle wired to replay this fixture's steps deterministically."""
        poll_steps: deque[FixtureStep] = deque(
            s for s in self.steps if s.kind in ("poll_reply", "error")
        )
        push_steps: list[FixtureStep] = [s for s in self.steps if s.kind == "rx"]

        def _on_write(_pkt: bytes) -> list[bytes | list[int]] | None:
            if not poll_steps:
                return []
            step = poll_steps.popleft()
            if step.kind == "error":
                raise OSError(step.error_message or "Simulated HID disconnect")
            return list(step.packets)

        initial_queue: list[bytes | list[int] | Exception] = []
        for s in push_steps:
            initial_queue.extend(s.packets)

        return FakeHidHandle(read_queue=initial_queue, on_write=_on_write)

    def build_push_handle(self) -> FakeHidHandle:
        """Create an initially empty FakeHidHandle for step-by-step timestamped push replay."""
        return FakeHidHandle()

    @staticmethod
    def feed_step(handle: FakeHidHandle, step: FixtureStep) -> None:
        """Deliver one push fixture step's packets or error into a FakeHidHandle."""
        if step.kind == "error":
            handle.push_input_report(OSError(step.error_message or "Simulated HID disconnect"))
            return
        for pkt in step.packets:
            handle.push_input_report(pkt)


def load_hid_fixture(path: Path, scenario: str | None = None) -> LoadedHidFixture:
    """Load a JSONL HID capture fixture, optionally filtering to a named scenario."""
    device_info: HidDeviceInfo | None = None
    steps: list[FixtureStep] = []

    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        rec: dict[str, Any] = json.loads(line)
        rec_type = rec.get("type")

        if rec_type == "device":
            device_info = HidDeviceInfo(
                path=str(rec.get("path", "fake://hid0")).encode("utf-8"),
                vendor_id=int(rec["vendor_id"]),
                product_id=int(rec["product_id"]),
                usage_page=int(rec["usage_page"]),
                usage=int(rec.get("usage", 1)),
                interface_number=int(rec.get("interface_number", 0)),
                manufacturer_string=str(rec.get("manufacturer", "")),
                product_string=str(rec.get("product", "")),
                serial_number=str(rec.get("serial", "")),
            )
            continue

        if scenario is not None and rec.get("scenario") != scenario:
            continue

        if rec_type in ("poll_reply", "rx"):
            raw_packets = rec.get("packets", [])
            if "hex" in rec:
                raw_packets = [rec["hex"]]
            packets = tuple(bytes.fromhex(h) for h in raw_packets)
            steps.append(
                FixtureStep(
                    t_ms=float(rec.get("t_ms", 0.0)),
                    kind=str(rec_type),
                    packets=packets,
                )
            )
        elif rec_type == "error":
            steps.append(
                FixtureStep(
                    t_ms=float(rec.get("t_ms", 0.0)),
                    kind="error",
                    packets=(),
                    error_message=str(rec.get("message", "HID I/O error")),
                )
            )

    if device_info is None:
        raise ValueError(f"Fixture {path} is missing a 'device' metadata record.")

    return LoadedHidFixture(device_info=device_info, steps=tuple(steps))


class FakeGamepadPoller:
    """Cross-platform in-memory GamepadPoller for testing XInput + DirectInput sessions."""

    def __init__(
        self,
        xinput: dict[int, dict[str, float]] | None = None,
        dinput: dict[int, dict[str, float]] | None = None,
    ) -> None:
        self.xinput: dict[int, dict[str, float]] = {
            uid: dict(axes) for uid, axes in (xinput or {}).items()
        }
        self.dinput: dict[int, dict[str, float]] = {
            jid: dict(axes) for jid, axes in (dinput or {}).items()
        }

    def list_xinput_ids(self) -> list[int]:
        return sorted(self.xinput.keys())

    def list_dinput_ids(self) -> list[int]:
        return sorted(self.dinput.keys())

    def read_xinput(self, uid: int) -> dict[str, float] | None:
        axes = self.xinput.get(uid)
        return dict(axes) if axes is not None else None

    def read_dinput(self, jid: int) -> dict[str, float] | None:
        axes = self.dinput.get(jid)
        return dict(axes) if axes is not None else None
