"""Static registry of Direct HID protocol adapters (PyInstaller-safe, no dynamic discovery)."""

from __future__ import annotations

from .base import HidProtocolAdapter, PollResult
from .drunkdeer import DrunkDeerAdapter
from .keychron import KeychronAdapter
from .madlions import MadlionsAdapter
from .nuphy import NuPhyAdapter
from .razer_hid import RazerHidAdapter
from .sayo_v2 import SayoV2Adapter
from .wooting import WootingV1Adapter, WootingV2Adapter

# Explicitly registered tuple so PyInstaller bundles all protocol adapters deterministically.
# Order matters: WootingV2Adapter precedes WootingV1Adapter (which declares superseded_by=("wooting_v2",)).
HID_PROTOCOL_ADAPTERS: tuple[HidProtocolAdapter, ...] = (
    SayoV2Adapter(),
    WootingV2Adapter(),
    WootingV1Adapter(),
    DrunkDeerAdapter(),
    NuPhyAdapter(),
    KeychronAdapter(),
    MadlionsAdapter(),
    RazerHidAdapter(),
)

__all__ = [
    "DrunkDeerAdapter",
    "HID_PROTOCOL_ADAPTERS",
    "HidProtocolAdapter",
    "KeychronAdapter",
    "MadlionsAdapter",
    "NuPhyAdapter",
    "PollResult",
    "RazerHidAdapter",
    "SayoV2Adapter",
    "WootingV1Adapter",
    "WootingV2Adapter",
]
