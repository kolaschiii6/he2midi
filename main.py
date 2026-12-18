"""Main entry point for he2midi (GUI by default, --cli for terminal mode)."""

from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="he2midi",
        description="Convert Hall Effect switch travel to 0-127 MIDI CC.",
        add_help=False,
    )
    parser.add_argument(
        "-h",
        "--help",
        action="store_true",
        help="Show this help message and exit.",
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
    parser.add_argument(
        "--no-wooting-sdk",
        action="store_true",
        help="Disable optional Tier 2 host Wooting Analog SDK probing.",
    )
    args, remainder = parser.parse_known_args(argv)

    if args.cli:
        from he2midi.cli import run_cli

        cli_argv: list[str] = []
        if args.reset_config:
            cli_argv.append("--reset-config")
        if args.no_wooting_sdk:
            cli_argv.append("--no-wooting-sdk")
        cli_argv.extend(remainder)
        if args.help:
            cli_argv.append("--help")
        raise SystemExit(run_cli(cli_argv))

    if args.help:
        parser.print_help()
        raise SystemExit(0)

    if remainder:
        parser.error(f"unrecognized arguments: {' '.join(remainder)}")

    try:
        from he2midi.gui import run_gui
    except ImportError as exc:
        print(f"[GUI] CustomTkinter unavailable ({exc}); falling back to CLI mode.")
        from he2midi.cli import run_cli

        cli_argv = []
        if args.reset_config:
            cli_argv.append("--reset-config")
        if args.no_wooting_sdk:
            cli_argv.append("--no-wooting-sdk")
        raise SystemExit(run_cli(cli_argv))

    run_gui(reset_config=args.reset_config, no_wooting_sdk=args.no_wooting_sdk)


if __name__ == "__main__":
    main(sys.argv[1:])
