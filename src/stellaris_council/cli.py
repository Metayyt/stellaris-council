"""Command-line entry points."""

from __future__ import annotations

import argparse

from .demo import build_demo_council, format_history, format_planets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="stellaris-council")
    subparsers = parser.add_subparsers(dest="command")

    demo = subparsers.add_parser("demo", help="run the offline mock campaign")
    demo.add_argument("--turns", type=int, default=2, help="number of mock turns")

    args = parser.parse_args(argv)
    if args.command != "demo":
        parser.print_help()
        return 2

    if args.turns < 1:
        parser.error("--turns must be at least 1")

    council = build_demo_council()
    history = council.run(args.turns)
    print("Stellaris Council - local mock campaign (no game connection)")
    print(format_history(history))
    print("Final planets:")
    print(format_planets(council.current_state()))
    return 0
