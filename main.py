"""Main entry point for he2midi (GUI by default, --cli for terminal mode)."""

from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="he2midi",
        description="Convert Hall Effect switch travel to 0-127 MIDI CC.",
    )
    parser.add_argument(
        "--cli",
        action="store_true",
        help="Run in super-light terminal CLI mode instead of the desktop GUI.",
    )
    parser.add_argument(
        "--reset-config",
        action="store_true",
        help="Delete saved config.json and start fresh with default settings.",
    )
    args = parser.parse_args(argv)

    if args.cli:
        from he2midi.cli import run_cli

        cli_argv = ["--reset-config"] if args.reset_config else []
        run_cli(cli_argv)
        return

    try:
        from he2midi.gui import run_gui
    except ImportError as exc:
        print(f"[GUI] CustomTkinter unavailable ({exc}); falling back to CLI mode.")
        from he2midi.cli import run_cli

        cli_argv = ["--reset-config"] if args.reset_config else []
        run_cli(cli_argv)
        return

    run_gui(reset_config=args.reset_config)


if __name__ == "__main__":
    main(sys.argv[1:])
