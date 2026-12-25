"""Read-only Clausewitz save parsing.

This is a deliberately small parser for Stellaris ``.sav`` files. A save is a
ZIP archive containing a ``meta`` file and a (much larger) ``gamestate`` file.
Both use the Clausewitz text format: nested ``key = value`` and ``key = { ... }``
blocks, with anonymous blocks and bare list values in a few places.

The parser is not a game simulator. It only turns text into a tree so the
read-only bridge can inspect it without launching the game.
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional, Set, Tuple

Value = Any  # str or ClausewitzBlock


class SaveFormatError(ValueError):
    """Raised when a save file does not match the expected text format."""


_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<comment>\#[^\n]*)
  | (?P<string>"(?:\\.|[^"\\])*")
  | (?P<lbrace>\{)
  | (?P<rbrace>\})
  | (?P<op><=|>=|!=|\?=|=|<|>)
  | (?P<word>[^\s{}=<>#"]+)
    """,
    re.VERBOSE,
)


class _TokenStream:
    def __init__(self, text: str) -> None:
        self._iterator = iter(self._tokens(text))
        self._buffer: Optional[Tuple[str, str]] = None

    @staticmethod
    def _tokens(text: str) -> Iterator[Tuple[str, str]]:
        position = 0
        length = len(text)
        while position < length:
            match = _TOKEN_RE.match(text, position)
            if match is None:
                snippet = text[position : position + 40]
                raise SaveFormatError(f"unexpected character near {snippet!r}")
            position = match.end()
            kind = match.lastgroup
            value = match.group()
            if kind in ("ws", "comment"):
                continue
            if kind is None:
                continue
            yield kind, value

    def next(self) -> Tuple[str, str]:
        if self._buffer is not None:
            token = self._buffer
            self._buffer = None
            return token
        return next(self._iterator)

    def peek(self) -> Tuple[str, str]:
        if self._buffer is None:
            self._buffer = next(self._iterator)
        return self._buffer


def _decode_token(kind: str, value: str) -> str:
    if kind != "string":
        return value
    inner = value[1:-1]
    if "\\" not in inner:
        return inner
    # Stellaris strings are close enough to JSON-style escapes for our uses.
    replacements = {
        r"\\": "\\",
        r"\"": '"',
        r"\n": "\n",
        r"\t": "\t",
        r"\r": "\r",
    }
    result: List[str] = []
    i = 0
    while i < len(inner):
        if inner[i] == "\\" and i + 1 < len(inner):
            escaped = inner[i : i + 2]
            result.append(replacements.get(escaped, inner[i + 1]))
            i += 2
        else:
            result.append(inner[i])
            i += 1
    return "".join(result)


@dataclass
class ClausewitzBlock:
    """An ordered list of entries.

    Entries are ``(key, value)`` pairs. A key of ``None`` means an anonymous
    value or anonymous block, which occurs in lists and ``player = { { ... } }``.
    """

    entries: List[Tuple[Optional[str], Value]] = field(default_factory=list)

    def __iter__(self) -> Iterator[Tuple[Optional[str], Value]]:
        return iter(self.entries)

    def __contains__(self, key: str) -> bool:
        return any(entry_key == key for entry_key, _ in self.entries)

    def get_all(self, key: str) -> List[Value]:
        return [value for entry_key, value in self.entries if entry_key == key]

    def get(self, key: str, default: Optional[Value] = None) -> Value:
        """Return the last value for ``key`` (config-style last-one-wins)."""
        result = default
        for entry_key, value in self.entries:
            if entry_key == key:
                result = value
        return result

    def get_block(self, key: str) -> Optional["ClausewitzBlock"]:
        value = self.get(key)
        return value if isinstance(value, ClausewitzBlock) else None

    def anonymous_blocks(self) -> List["ClausewitzBlock"]:
        return [
            value
            for entry_key, value in self.entries
            if entry_key is None and isinstance(value, ClausewitzBlock)
        ]

    def scalar(self, key: str, default: Optional[str] = None) -> Optional[str]:
        value = self.get(key, default)
        return value if isinstance(value, str) else default

    def keys(self) -> List[str]:
        return [key for key, _ in self.entries if key is not None]

    def as_dict(self) -> Dict[str, Any]:
        result: Dict[str, Any] = {}
        for key, value in self.entries:
            if key is None:
                continue
            converted = value.as_dict() if isinstance(value, ClausewitzBlock) else value
            if key in result:
                existing = result[key]
                if isinstance(existing, list):
                    existing.append(converted)
                else:
                    result[key] = [existing, converted]
            else:
                result[key] = converted
        return result


def _parse_block(stream: _TokenStream) -> ClausewitzBlock:
    block = ClausewitzBlock()
    while True:
        try:
            kind, value = stream.next()
        except StopIteration as exc:
            raise SaveFormatError("unexpected end of file inside a block") from exc

        if kind == "rbrace":
            return block

        if kind == "lbrace":
            block.entries.append((None, _parse_block(stream)))
            continue

        if kind not in ("word", "string"):
            raise SaveFormatError(f"expected a key or value, got {kind!r} {value!r}")

        key = _decode_token(kind, value)
        try:
            next_kind, next_value = stream.peek()
        except StopIteration:
            block.entries.append((None, key))
            return block

        if next_kind == "op":
            stream.next()  # operator
            value_kind, value_value = stream.next()
            if value_kind == "lbrace":
                block.entries.append((key, _parse_block(stream)))
            elif value_kind in ("word", "string"):
                block.entries.append((key, _decode_token(value_kind, value_value)))
            else:
                raise SaveFormatError(
                    f"expected a scalar or block after {key!r}, got {value_kind!r}"
                )
        else:
            block.entries.append((None, key))


def parse_clausewitz(text: str) -> ClausewitzBlock:
    stream = _TokenStream(text)
    root = ClausewitzBlock()
    while True:
        try:
            kind, value = stream.next()
        except StopIteration:
            return root

        if kind == "lbrace":
            root.entries.append((None, _parse_block(stream)))
            continue

        if kind not in ("word", "string"):
            raise SaveFormatError(f"unexpected top-level token {kind!r} {value!r}")

        key = _decode_token(kind, value)
        try:
            next_kind, next_value = stream.peek()
        except StopIteration:
            root.entries.append((None, key))
            continue

        if next_kind == "op":
            stream.next()
            value_kind, value_value = stream.next()
            if value_kind == "lbrace":
                root.entries.append((key, _parse_block(stream)))
            elif value_kind in ("word", "string"):
                root.entries.append((key, _decode_token(value_kind, value_value)))
            else:
                raise SaveFormatError(
                    f"expected a scalar or block after {key!r}, got {value_kind!r}"
                )
        else:
            root.entries.append((None, key))


@dataclass
class SaveFile:
    path: Path
    meta: ClausewitzBlock
    gamestate: ClausewitzBlock

    def info(self) -> Dict[str, Any]:
        player_name: Optional[str] = None
        player_country: Optional[str] = None
        player = self.gamestate.get_block("player")
        if player is not None:
            anonymous = player.anonymous_blocks()
            if anonymous:
                player_name = anonymous[0].scalar("name")
                player_country = anonymous[0].scalar("country")

        return {
            "path": str(self.path),
            "version": self.gamestate.get("version") or self.meta.get("version"),
            "name": self.gamestate.get("name") or self.meta.get("name"),
            "date": self.gamestate.get("date") or self.meta.get("date"),
            "player_name": player_name,
            "player_country": player_country,
            "top_level_keys": len(self.gamestate.entries),
        }


DEFAULT_FAST_SECTIONS: Set[str] = {
    "version",
    "name",
    "date",
    "tick",
    "player",
    "country",
    "colony",
    "planets",
    "galactic_object",
    "starbase_mgr",
    "buildings",
    "districts",
    "trade_deal",
    "agreements",
    "war",
    "situations",
    "galactic_community",
    "market",
    "cheated_on_save",
}

_TOP_SECTION_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=", re.M)


def slice_top_level_sections(text: str, wanted: Set[str]) -> str:
    """Extract only requested top-level Clausewitz sections quickly.

    Uses a C-accelerated regex scan over column-0 ``key=`` headers instead of
    a Python character-by-character brace loop, giving massive speedup on
    50+ MB Stellaris 4.x gamestate files.
    """
    matches = list(_TOP_SECTION_RE.finditer(text))
    if not matches:
        return ""
    parts: List[str] = []
    n = len(text)
    for idx, match in enumerate(matches):
        key = match.group(1)
        if key not in wanted:
            continue
        start = match.start()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else n
        parts.append(text[start:end])
    return "\n".join(parts)


def read_save(
    path: Path,
    parse_gamestate: bool = True,
    sections: Optional[Set[str]] = None,
) -> SaveFile:
    path = Path(path)
    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            meta_text = archive.read("meta").decode("utf-8", errors="replace") if "meta" in names else ""
            gamestate_text = (
                archive.read("gamestate").decode("utf-8", errors="replace")
                if parse_gamestate and "gamestate" in names
                else ""
            )
    except zipfile.BadZipFile as exc:
        raise SaveFormatError(f"{path} is not a ZIP-based Stellaris save") from exc

    if gamestate_text and sections is not None:
        gamestate_text = slice_top_level_sections(gamestate_text, sections)

    return SaveFile(
        path=path,
        meta=parse_clausewitz(meta_text) if meta_text else ClausewitzBlock(),
        gamestate=parse_clausewitz(gamestate_text) if gamestate_text else ClausewitzBlock(),
    )


def read_save_fast(
    path: Path, sections: Optional[Set[str]] = None
) -> SaveFile:
    """Fast save reader that only parses governance-relevant top-level sections."""
    return read_save(path, parse_gamestate=True, sections=sections or DEFAULT_FAST_SECTIONS)


def find_bundled_save(game_dir: Path) -> Optional[Path]:
    candidate = Path(game_dir) / "curated_save_games" / "tutorial.sav"
    return candidate if candidate.exists() else None


def iter_top_level(block: ClausewitzBlock) -> Iterable[Tuple[Optional[str], Value]]:
    return iter(block.entries)
