"""CustomTkinter desktop GUI for he2midi."""

from __future__ import annotations


def run_gui(reset_config: bool = False, no_wooting_sdk: bool = False) -> None:
    """Lazy entrypoint so importing submodules like he2midi.gui.tray stays headless-safe."""
    from .app import run_gui as _run_gui

    _run_gui(reset_config=reset_config, no_wooting_sdk=no_wooting_sdk)


__all__ = ["run_gui"]
