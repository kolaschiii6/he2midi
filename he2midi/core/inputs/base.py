"""Input backend interfaces and shared sample types."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass
class InputChannelInfo:
    backend: str
    device_id: str
    channel_index: int
    label: str


class AnalogInputBackend(ABC):
    """Abstract interface for Hall Effect / Analog input sources."""

    name: str = "base"

    @abstractmethod
    def open(self) -> bool:
        """Open connection to hardware/OS API. Returns True if at least one device is ready."""

    @abstractmethod
    def close(self) -> None:
        """Release hardware handles."""

    @abstractmethod
    def read_channels(self) -> dict[int, float]:
        """Return mapping of channel_index -> raw analog value."""
