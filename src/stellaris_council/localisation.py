"""Small read-only loader for Stellaris localisation files.

The save stores keys such as ``NAME_Earth`` and ``EMPIRE_DESIGN_humans1``. This
loader resolves those keys from the game's ``localisation/<language>`` tree
without requiring the game process or any third-party YAML parser.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Dict, Optional

_LINE_RE = re.compile(r"^\s*([A-Za-z0-9_.\-]+):\d*\s+\"(.*)\"\s*$")


class Localisation:
    def __init__(self, entries: Optional[Dict[str, str]] = None) -> None:
        self.entries: Dict[str, str] = dict(entries or {})

    def __len__(self) -> int:
        return len(self.entries)

    def resolve(self, key: Optional[str], default: Optional[str] = None) -> Optional[str]:
        if not key:
            return default
        return self.entries.get(key, default)

    @classmethod
    def from_game_dir(cls, game_dir: Path, language: str = "english") -> "Localisation":
        directory = Path(game_dir) / "localisation" / language
        entries: Dict[str, str] = {}
        if directory.is_dir():
            for path in sorted(directory.rglob("*.yml")):
                try:
                    text = path.read_text(encoding="utf-8-sig", errors="replace")
                except OSError:
                    continue
                for line in text.splitlines():
                    if not line or line.lstrip().startswith("#"):
                        continue
                    match = _LINE_RE.match(line)
                    if match:
                        entries[match.group(1)] = match.group(2)
        return cls(entries)
