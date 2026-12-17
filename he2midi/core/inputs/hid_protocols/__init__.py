"""Static registry of Direct HID protocol adapters (PyInstaller-safe, no dynamic discovery)."""

from __future__ import annotations

from .base import HidProtocolAdapter
from .sayo_v2 import SayoV2Adapter

# Explicitly registered tuple so PyInstaller bundles all protocol adapters deterministically.
HID_PROTOCOL_ADAPTERS: tuple[HidProtocolAdapter, ...] = (
    SayoV2Adapter(),
)

__all__ = [
    "HID_PROTOCOL_ADAPTERS",
    "HidProtocolAdapter",
    "SayoV2Adapter",
]
