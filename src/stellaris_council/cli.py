"""Command-line entry points."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional

from .advisor import EmpireStrategist
from .demo import build_demo_council, format_history, format_planets
from .localisation import Localisation
from .mcp_server import McpServer, StateStore, run_stdio
from .native_bridge import NativeMacBridge
from .pdx_launcher import launch_paradox_launcher
from .probe import detect_game_dir, probe_install, probe_save
from .save_adapter import game_state_from_save
from .savefile import find_bundled_save, read_save, read_save_fast
from .views import player_view, state_view
from .web_ui import run_ui


def _print_json(data: object) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True))


def _load_state(save_path: Path, language: str):
    save = read_save_fast(save_path)
    game_dir = detect_game_dir()
    localisation = Localisation.from_game_dir(game_dir, language) if game_dir else None
    return game_state_from_save(save, localisation)


def _snapshot_text(state, include_empires: bool) -> str:
    lines = [
        f"Version: {state.game_version}",
        f"Date:    {state.date} (tick {state.tick})",
        f"Player:  {state.player_id}",
        f"Empires: {len(state.empires)}",
    ]
    player = state.empires.get(state.player_id or "")
    if player is not None:
        lines.append(f"Empire:  {player.name} ({player.personality or 'unknown personality'})")
        lines.append(f"Ethics:  {', '.join(player.ethics)}")
        lines.append(f"Gov:     {player.government} / {player.authority}")
        lines.append(f"Planets: {len(player.planets)}")
        for planet in player.planets.values():
            lines.append(
                f"  - {planet.name} [{planet.designation}] "
                f"buildings={', '.join(planet.buildings) or '-'} "
                f"districts={planet.districts} "
                f"stability={planet.stability:.1f} pops={planet.num_pops} "
                f"free_housing={planet.free_housing}"
            )
        if player.resources:
            lines.append("Resources:")
            for key in sorted(player.resources):
                lines.append(f"  {key}: {player.resources[key]:.2f}")
        if player.metrics:
            lines.append("Metrics:")
            for key in sorted(player.metrics):
                lines.append(f"  {key}: {player.metrics[key]:.2f}")
        if player.relations:
            lines.append(f"Relations: {len(player.relations)}")
    if include_empires:
        lines.append("Empires:")
        for empire_id in sorted(state.empires):
            empire = state.empires[empire_id]
            marker = " (player)" if empire_id == state.player_id else ""
            lines.append(f"  [{empire_id}] {empire.name}{marker} planets={len(empire.planets)}")
    return "\n".join(lines)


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

    snapshot = subparsers.add_parser("snapshot", help="read a .sav into a read-only GameState")
    snapshot.add_argument(
        "--save",
        type=Path,
        default=None,
        help="path to a .sav; defaults to the bundled tutorial save",
    )
    snapshot.add_argument("--language", default="english", help="localisation language")
    snapshot.add_argument("--json", action="store_true", help="print JSON instead of text")
    snapshot.add_argument("--all", action="store_true", help="include all empires in output")

    mcp = subparsers.add_parser("mcp", help="run the MCP server over stdio (read-only by default)")
    mcp.add_argument("--save", type=Path, default=None, help="path to a .sav")
    mcp.add_argument("--game-dir", type=Path, default=None, help="Stellaris installation directory")
    mcp.add_argument("--language", default="simp_chinese", help="localisation language")
    mcp.add_argument(
        "--control",
        action="store_true",
        help="enable guarded control tools via NativeMacBridge and EconomyAndTradeGuard",
    )
    mcp.add_argument(
        "--no-fog",
        action="store_true",
        help="disable Fog-of-War anti-cheat masking",
    )

    ui = subparsers.add_parser("ui", help="launch the interactive local Web Console")
    ui.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    ui.add_argument("--port", type=int, default=8765, help="port (default 8765)")
    ui.add_argument("--save", type=Path, default=None, help="path to a .sav")
    ui.add_argument("--socket", type=Path, default=None, help="Unix socket for injected dylib")
    ui.add_argument("--language", default="simp_chinese", help="localisation language")
    ui.add_argument("--open", action="store_true", help="open browser automatically")
    ui.add_argument("--no-fog", action="store_true", help="disable Fog-of-War anti-cheat masking")

    subparsers.add_parser("build-bridge", help="dump macOS arm64 SDK and build libstellaris_bridge.dylib")
    subparsers.add_parser("build-app", help="build the native Stellaris Council.app desktop bundle")

    open_launcher = subparsers.add_parser(
        "open-launcher",
        help="open the official Paradox Launcher with injected bridge via --pdxlGameDir",
    )
    open_launcher.add_argument("--with-mt", action="store_true", help="chain TrueMultiThreadingStellaris if installed")
    open_launcher.add_argument("--no-mt", action="store_true", help="do not chain TrueMultiThreadingStellaris")
    open_launcher.add_argument("--dry-run", action="store_true", help="prepare profile and print command without launching")

    launch = subparsers.add_parser("launch-game", help="launch Stellaris on macOS with injected bridge")
    launch.add_argument("--with-mt", action="store_true", help="chain TrueMultiThreadingStellaris if installed")
    launch.add_argument("--no-mt", action="store_true", help="do not chain TrueMultiThreadingStellaris")
    launch.add_argument("--dry-run", action="store_true", help="print launch command without starting the game")

    args = parser.parse_args(argv)
    repo_root = Path(__file__).resolve().parent.parent.parent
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
    if args.command == "mcp":
        strict_fog = not bool(args.no_fog)
        if args.control:
            bridge = NativeMacBridge(
                save_path=args.save,
                game_dir=args.game_dir,
                language=args.language,
            )
            strategist = EmpireStrategist(bridge=bridge)
            store = StateStore(
                save_path=args.save,
                language=args.language,
                game_dir=args.game_dir,
                bridge=bridge,
            )
            return run_stdio(
                McpServer(
                    store,
                    allow_control=True,
                    strict_fog=strict_fog,
                    strategist=strategist,
                )
            )
        store = StateStore(save_path=args.save, language=args.language, game_dir=args.game_dir)
        return run_stdio(McpServer(store, allow_control=False, strict_fog=strict_fog))
    if args.command == "ui":
        return run_ui(
            host=args.host,
            port=args.port,
            save_path=args.save,
            sock_path=args.socket,
            language=args.language,
            open_browser=args.open,
            strict_fog=not bool(args.no_fog),
        )
    if args.command == "build-bridge":
        script = repo_root / "native" / "macos_bridge" / "build_macos.sh"
        return subprocess.call(["bash", str(script)])
    if args.command == "build-app":
        script = repo_root / "native" / "macos_app" / "build_app.sh"
        return subprocess.call(["bash", str(script)])
    if args.command == "open-launcher":
        with_mt = True if args.with_mt else (False if args.no_mt else True)
        result = launch_paradox_launcher(with_mt=with_mt, dry_run=bool(args.dry_run))
        _print_json(result)
        return 0 if result.get("ok") else 1
    if args.command == "launch-game":
        script = repo_root / "scripts" / "run_stellaris_bridge_macos.command"
        cmd = ["bash", str(script)]
        if args.with_mt:
            cmd.append("--with-mt")
        if args.no_mt:
            cmd.append("--no-mt")
        if args.dry_run:
            cmd.append("--dry-run")
        return subprocess.call(cmd)
    if args.command in ("probe-save", "snapshot"):
        save_path = args.save
        if save_path is None:
            game_dir = detect_game_dir()
            save_path = find_bundled_save(game_dir) if game_dir else None
        if save_path is None:
            parser.error("--save is required when no bundled save can be found")
        if args.command == "probe-save":
            _print_json(probe_save(save_path))
            return 0

        state = _load_state(save_path, args.language)
        if args.json:
            data: Dict[str, Any] = {
                "summary": state_view(state),
                "player": player_view(state, include_planets=True),
            }
            if args.all:
                data["empires"] = state_view(state, include_empires=True, include_planets=True)["empires"]
            _print_json(data)
        else:
            print(_snapshot_text(state, include_empires=args.all))
        return 0

    parser.print_help()
    return 2
