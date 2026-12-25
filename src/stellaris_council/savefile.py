"""Read-only Clausewitz save parsing with optional native C++ arm64 accelerator.

This is a deliberately small parser for Stellaris ``.sav`` files. A save is a
ZIP archive containing a ``meta`` file and a (much larger) ``gamestate`` file.
Both use the Clausewitz text format: nested ``key = value`` and ``key = { ... }``
blocks, with anonymous blocks and bare list values in a few places.

When ``native/fast_parser/build/libstellaris_fastparse.dylib`` is present,
``read_save_fast`` parses wanted top-level sections in C++17 (skipping unused
country noise sub-blocks) for ~20-50x speedup on 50+ MB 4.x saves, falling
back transparently to the iterative pure-Python parser otherwise.
"""

from __future__ import annotations

import ctypes
import json
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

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

_FASTPARSE_DYLIB = (
    Path(__file__).resolve().parent.parent.parent
    / "native"
    / "fast_parser"
    / "build"
    / "libstellaris_fastparse.dylib"
)
_FASTPARSE_LIB: Optional[ctypes.CDLL] = None
_FASTPARSE_TRIED = False


def _load_fastparse_lib() -> Optional[ctypes.CDLL]:
    global _FASTPARSE_LIB, _FASTPARSE_TRIED
    if _FASTPARSE_TRIED:
        return _FASTPARSE_LIB
    _FASTPARSE_TRIED = True
    if not _FASTPARSE_DYLIB.is_file():
        return None
    try:
        lib = ctypes.CDLL(str(_FASTPARSE_DYLIB))
        lib.sc_parse_sections_to_json.argtypes = [
            ctypes.c_char_p,
            ctypes.c_size_t,
            ctypes.c_char_p,
            ctypes.POINTER(ctypes.c_size_t),
        ]
        lib.sc_parse_sections_to_json.restype = ctypes.c_void_p
        lib.sc_free_buf.argtypes = [ctypes.c_void_p]
        lib.sc_free_buf.restype = None
        _FASTPARSE_LIB = lib
    except OSError:
        _FASTPARSE_LIB = None
    return _FASTPARSE_LIB


def _decode_token(kind: str, value: str) -> str:
    if kind != "string":
        return value
    inner = value[1:-1]
    if "\\" not in inner:
        return inner
    replacements = {
        r"\\": "\\",
        r"\"": '"',
        r"\n": "\n",
        r"\t": "\t",
        r"\r": "\r",
    }
    result: List[str] = []
    i = 0
    n = len(inner)
    while i < n:
        ch = inner[i]
        if ch == "\\" and i + 1 < n:
            escaped = inner[i : i + 2]
            result.append(replacements.get(escaped, inner[i + 1]))
            i += 2
        else:
            result.append(ch)
            i += 1
    return "".join(result)


@dataclass
class ClausewitzBlock:
    """An ordered list of entries with lazy O(1) lookup indexing.

    Entries are ``(key, value)`` pairs. A key of ``None`` means an anonymous
    value or anonymous block, which occurs in lists and ``player = { { ... } }``.
    """

    entries: List[Tuple[Optional[str], Value]] = field(default_factory=list)
    _last_index: Optional[Dict[str, Value]] = field(default=None, repr=False, compare=False)
    _indexed_len: int = field(default=-1, repr=False, compare=False)

    def _ensure_index(self) -> Dict[str, Value]:
        cur_len = len(self.entries)
        if self._last_index is None or self._indexed_len != cur_len:
            idx: Dict[str, Value] = {}
            for entry_key, value in self.entries:
                if entry_key is not None:
                    idx[entry_key] = value
            self._last_index = idx
            self._indexed_len = cur_len
        return self._last_index

    def __iter__(self):
        return iter(self.entries)

    def __contains__(self, key: str) -> bool:
        if len(self.entries) > 16:
            return key in self._ensure_index()
        return any(entry_key == key for entry_key, _ in self.entries)

    def get_all(self, key: str) -> List[Value]:
        return [value for entry_key, value in self.entries if entry_key == key]

    def get(self, key: str, default: Optional[Value] = None) -> Value:
        """Return the last value for ``key`` (config-style last-one-wins)."""
        if len(self.entries) > 16:
            return self._ensure_index().get(key, default)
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


def _block_from_pairs_iterative(pairs: List[Any]) -> ClausewitzBlock:
    """Convert compact JSON ``[[key_or_null, val_or_list], ...]`` into ClausewitzBlock."""
    root = ClausewitzBlock()
    # Stack holds (target_entries_list, source_pairs_list, next_index)
    stack: List[Tuple[List[Tuple[Optional[str], Value]], List[Any], int]] = [
        (root.entries, pairs, 0)
    ]
    while stack:
        dst_entries, src_pairs, idx = stack[-1]
        n = len(src_pairs)
        while idx < n:
            pair = src_pairs[idx]
            idx += 1
            k = pair[0]
            v = pair[1]
            if isinstance(v, list):
                child = ClausewitzBlock()
                dst_entries.append((k, child))
                stack[-1] = (dst_entries, src_pairs, idx)
                stack.append((child.entries, v, 0))
                break
            dst_entries.append((k, v))
        else:
            stack.pop()
    return root


def _parse_sections_native(gamestate_bytes: bytes, wanted: Set[str]) -> Optional[ClausewitzBlock]:
    lib = _load_fastparse_lib()
    if lib is None:
        return None
    wanted_csv = ",".join(sorted(wanted)).encode("utf-8")
    out_len = ctypes.c_size_t(0)
    ptr = lib.sc_parse_sections_to_json(
        gamestate_bytes,
        len(gamestate_bytes),
        wanted_csv,
        ctypes.byref(out_len),
    )
    if not ptr:
        return None
    try:
        raw_json = ctypes.string_at(ptr, out_len.value)
    finally:
        lib.sc_free_buf(ptr)
    pairs = json.loads(raw_json)
    return _block_from_pairs_iterative(pairs)


def parse_clausewitz(text: str) -> ClausewitzBlock:
    """Parse Clausewitz text iteratively using C-accelerated ``finditer``."""
    root = ClausewitzBlock()
    # Stack of ClausewitzBlock entries lists
    stack: List[List[Tuple[Optional[str], Value]]] = [root.entries]
    pending_key: Optional[str] = None
    expect_value = False

    for match in _TOKEN_RE.finditer(text):
        kind = match.lastgroup
        if kind == "ws" or kind == "comment" or kind is None:
            continue
        raw = match.group()

        if expect_value:
            expect_value = False
            if kind == "lbrace":
                child = ClausewitzBlock()
                stack[-1].append((pending_key, child))
                stack.append(child.entries)
                pending_key = None
                continue
            if kind == "word":
                stack[-1].append((pending_key, raw))
                pending_key = None
                continue
            if kind == "string":
                stack[-1].append((pending_key, _decode_token(kind, raw)))
                pending_key = None
                continue
            raise SaveFormatError(
                f"expected a scalar or block after {pending_key!r}, got {kind!r}"
            )

        if kind == "op":
            if pending_key is None:
                raise SaveFormatError(f"unexpected operator {raw!r}")
            expect_value = True
            continue

        # Flush any buffered bare key/value before handling the next token.
        if pending_key is not None:
            stack[-1].append((None, pending_key))
            pending_key = None

        if kind == "rbrace":
            if len(stack) == 1:
                raise SaveFormatError("unexpected top-level token 'rbrace' '}'")
            stack.pop()
            continue

        if kind == "lbrace":
            child = ClausewitzBlock()
            stack[-1].append((None, child))
            stack.append(child.entries)
            continue

        if kind == "word":
            pending_key = raw
            continue

        if kind == "string":
            pending_key = _decode_token(kind, raw)
            continue

        raise SaveFormatError(f"expected a key or value, got {kind!r} {raw!r}")

    if expect_value:
        raise SaveFormatError(f"unexpected end of file after {pending_key!r}")
    if pending_key is not None:
        stack[-1].append((None, pending_key))
    if len(stack) != 1:
        raise SaveFormatError("unexpected end of file inside a block")
    return root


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
    "federation",
    "fleet",
    "fleet_template",
    "war",
    "situations",
    "galactic_community",
    "market",
    "cheated_on_save",
    "construction",
    "first_contacts",
    "focus_cards",
    "council_positions",
    "archaeological_sites",
    "astral_rifts",
    "megastructures",
    "leaders",
    "pop_factions",
}


def slice_top_level_sections(text: str, wanted: Set[str]) -> str:
    """Extract only requested top-level Clausewitz sections using fast str.find.

    Avoids slow multiline regex scans over 50+ MB Stellaris 4.x gamestate files
    and preserves exact repeated top-level keys.
    """
    n = len(text)
    if n == 0 or not wanted:
        return ""
    parts: List[str] = []
    pos = 0
    while pos < n:
        ch = text[pos]
        if ch not in ("\t", " ", "}", "#", "\r", "\n", "{"):
            eq = text.find("=", pos)
            nl = text.find("\n", pos)
            if nl == -1:
                nl = n
            if eq != -1 and eq < nl:
                key = text[pos:eq].strip()
                if key in wanted:
                    # Determine whether scalar (ends at nl) or block (starts with '{' on same/next line)
                    after = eq + 1
                    while after < nl and text[after] in (" ", "\t"):
                        after += 1
                    if after < nl and text[after] == "{":
                        # Inline single-line or multi-line block
                        if "\n" not in text[after:nl] and "}" in text[after:nl]:
                            end = nl
                        else:
                            close = text.find("\n}", after)
                            end = (text.find("\n", close + 2) if close != -1 else n)
                            if end == -1:
                                end = n
                    elif after == nl:
                        # Next line starts `{`
                        next_pos = nl + 1
                        if next_pos < n and text[next_pos] == "{":
                            close = text.find("\n}", next_pos)
                            end = (text.find("\n", close + 2) if close != -1 else n)
                            if end == -1:
                                end = n
                        else:
                            end = nl
                    else:
                        end = nl
                    parts.append(text[pos:end])
                    pos = end + 1
                    continue
        nl = text.find("\n", pos)
        if nl == -1:
            break
        pos = nl + 1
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
            meta_bytes = archive.read("meta") if "meta" in names else b""
            gamestate_bytes = (
                archive.read("gamestate")
                if parse_gamestate and "gamestate" in names
                else b""
            )
    except zipfile.BadZipFile as exc:
        raise SaveFormatError(f"{path} is not a ZIP-based Stellaris save") from exc

    meta_block = (
        parse_clausewitz(meta_bytes.decode("utf-8", errors="replace"))
        if meta_bytes
        else ClausewitzBlock()
    )

    if not gamestate_bytes:
        return SaveFile(path=path, meta=meta_block, gamestate=ClausewitzBlock())

    if sections is not None:
        native_gs = _parse_sections_native(gamestate_bytes, sections)
        if native_gs is not None:
            return SaveFile(path=path, meta=meta_block, gamestate=native_gs)
        gamestate_text = slice_top_level_sections(
            gamestate_bytes.decode("utf-8", errors="replace"), sections
        )
        return SaveFile(path=path, meta=meta_block, gamestate=parse_clausewitz(gamestate_text))

    gamestate_text = gamestate_bytes.decode("utf-8", errors="replace")
    return SaveFile(path=path, meta=meta_block, gamestate=parse_clausewitz(gamestate_text))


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
