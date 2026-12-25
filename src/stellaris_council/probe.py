"""Read-only probes for a Stellaris installation and save files."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

from .savefile import find_bundled_save, read_save

DEFAULT_GAME_DIR = (
    Path.home()
    / "Library"
    / "Application Support"
    / "Steam"
    / "steamapps"
    / "common"
    / "Stellaris"
)


def detect_game_dir() -> Optional[Path]:
    env = os.environ.get("STELLARIS_GAME_DIR")
    candidates: List[Path] = []
    if env:
        candidates.append(Path(env).expanduser())
    candidates.append(DEFAULT_GAME_DIR)
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def _run(command: List[str]) -> str:
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return (completed.stdout or "") + (completed.stderr or "")


def _binary_uuid(binary: Path) -> Dict[str, str]:
    output = _run(["dwarfdump", "--uuid", str(binary)])
    result: Dict[str, str] = {}
    for line in output.splitlines():
        match = re.match(r"UUID:\s+([0-9A-Fa-f-]+)\s+\(([^)]+)\)", line.strip())
        if match:
            result[match.group(2)] = match.group(1)
    return result


def _codesign_summary(binary: Path) -> Dict[str, Any]:
    output = _run(["codesign", "-dv", "--verbose=4", str(binary)])
    summary: Dict[str, Any] = {}
    for line in output.splitlines():
        if line.startswith("Identifier="):
            summary["identifier"] = line.split("=", 1)[1]
        elif line.startswith("Format="):
            summary["format"] = line.split("=", 1)[1]
        elif line.startswith("CodeDirectory"):
            match = re.search(r"flags=0x([0-9a-fA-F]+)", line)
            if match:
                summary["flags"] = "0x" + match.group(1)
                summary["adhoc"] = bool(int(match.group(1), 16) & 0x2)
        elif line.startswith("Signature="):
            summary["signature"] = line.split("=", 1)[1]
        elif line.startswith("TeamIdentifier="):
            summary["team_identifier"] = line.split("=", 1)[1]
        elif "Runtime" in line and "View" not in line:
            summary["runtime"] = line.strip()
    return summary


def probe_install(game_dir: Optional[Path] = None) -> Dict[str, Any]:
    game_dir = game_dir or detect_game_dir()
    if game_dir is None:
        return {"found": False, "searched": str(DEFAULT_GAME_DIR)}
    game_dir = Path(game_dir)
    launcher_path = game_dir / "launcher-settings.json"
    launcher: Dict[str, Any] = {}
    if launcher_path.exists():
        try:
            launcher = json.loads(launcher_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            launcher = {}

    executable = game_dir / launcher.get("exePath", "stellaris.app/Contents/MacOS/stellaris")
    binary_info: Dict[str, Any] = {}
    if executable.exists():
        binary_info = {
            "architectures": _run(["lipo", "-archs", str(executable)]).strip(),
            "uuids": _binary_uuid(executable),
            "codesign": _codesign_summary(executable),
        }

    user_data = Path(
        str(launcher.get("gameDataPath", "~/Documents/Paradox Interactive/Stellaris"))
    ).expanduser()
    save_dir = user_data / "save games"
    # Stellaris stores campaign saves inside subdirectories (e.g. save games/_-1633469658/*.sav).
    saves = (
        sorted(save_dir.rglob("*.sav"), key=lambda path: path.stat().st_mtime)
        if save_dir.exists()
        else []
    )
    bundled = find_bundled_save(game_dir)

    return {
        "found": True,
        "game_dir": str(game_dir),
        "version": launcher.get("version"),
        "raw_version": launcher.get("rawVersion"),
        "mods_compatibility_version": launcher.get("modsCompatibilityVersion"),
        "using_steam": launcher.get("distPlatform") == "steam",
        "executable": str(executable),
        "executable_exists": executable.exists(),
        "binary": binary_info,
        "user_data_dir": str(user_data),
        "user_data_exists": user_data.exists(),
        "save_dir": str(save_dir),
        "save_dir_exists": save_dir.exists(),
        "save_count": len(saves),
        "newest_save": str(saves[-1]) if saves else None,
        "saves": [str(p) for p in saves[-20:]],
        "bundled_save": str(bundled) if bundled else None,
    }


def probe_save(path: Path) -> Dict[str, Any]:
    save = read_save(Path(path))
    return save.info()
