"""Command-line entry points."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from .demo import build_demo_council, format_history, format_planets
from .probe import detect_game_dir, probe_install, probe_save
from .savefile import find_bundled_save


def _print_json(data: object) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="stellaris-council")
    subparsers = parser.add_subparsers(dest="command")

    demo = subparsers.add_parser("demo", help="run the offline mock campaign")
    demo.add_argument("--turns", type=int, default=2, help="number of mock turns")

    subparsers.add_parser("probe-install", help="inspect the local Stellaris installation")

    probe_save_parser = subparsers.add_parser("probe-save", help="parse a .sav read-only")
    probe_save_parser.add_argument(
        "--save",
        type=Path,
        default=None,
        help="path to a .sav; defaults to the bundled tutorial save",
    )

    args = parser.parse_args(argv)
    if args.command == "demo":
        if args.turns < 1:
            parser.error("--turns must be at least 1")
        council = build_demo_council()
        history = council.run(args.turns)
        print("Stellaris Council - local mock campaign (no game connection)")
        print(format_history(history))
        print("Final planets:")
        print(format_planets(council.current_state()))
        return 0
    if args.command == "probe-install":
        _print_json(probe_install())
        return 0
    if args.command == "probe-save":
        save_path = args.save
        if save_path is None:
            game_dir = detect_game_dir()
            save_path = find_bundled_save(game_dir) if game_dir else None
        if save_path is None:
            parser.error("--save is required when no bundled save can be found")
        _print_json(probe_save(save_path))
        return 0

    parser.print_help()
    return 2
