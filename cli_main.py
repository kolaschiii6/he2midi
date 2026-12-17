"""Dedicated CLI entry point for packaging he2midi-cli.exe without GUI dependencies."""

from __future__ import annotations

import sys

from he2midi.cli import run_cli

if __name__ == "__main__":
    raise SystemExit(run_cli(sys.argv[1:]))
