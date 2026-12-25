"""Read-only loader and parameterized resolver for Stellaris localisation files.

Supports multi-language fallback chains (e.g. ``simp_chinese`` -> ``english``),
in-process caching, and Stellaris 4.x parameterized name blocks such as
``%ADJECTIVE%``, ``%ADJ%``, ``AofB``, and ``$KEY$`` substitutions.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

_LINE_RE = re.compile(r'^\s*([A-Za-z0-9_.\-]+):\d*\s+"(.*)"\s*$')
_DOLLAR_RE = re.compile(r"\$([A-Za-z0-9_.\-]+)\$")
_FORMAT_CODE_RE = re.compile(r"§[A-Za-z!]|£[A-Za-z0-9_]+£|\|\|\|[^\s]*|\d*&![A-Za-z]+")

_CACHE: Dict[Tuple[str, Tuple[str, ...]], "Localisation"] = {}
_DISK_CACHE_DIR = Path(__file__).resolve().parent.parent.parent / "runtime" / "cache"


class Localisation:
    def __init__(self, entries: Optional[Dict[str, str]] = None) -> None:
        self.entries: Dict[str, str] = dict(entries or {})

    def __len__(self) -> int:
        return len(self.entries)

    def resolve(self, key: Optional[str], default: Optional[str] = None) -> Optional[str]:
        if not key:
            return default
        val = self.entries.get(key)
        if val is None:
            return default
        return self._expand_inline(val)

    def _expand_inline(self, text: str, depth: int = 0) -> str:
        if depth > 4 or "$" not in text:
            return _FORMAT_CODE_RE.sub("", text).strip()

        def _repl(match: "re.Match[str]") -> str:
            sub_key = match.group(1)
            sub_val = self.entries.get(sub_key)
            if sub_val is None:
                return sub_key
            return self._expand_inline(sub_val, depth + 1)

        out = _DOLLAR_RE.sub(_repl, text)
        return _FORMAT_CODE_RE.sub("", out).strip()

    def resolve_name_block(self, name_block: Any, fallback: str = "") -> str:
        """Resolve a Clausewitz ``name = { key = ... variables = { ... } }`` block."""
        if name_block is None:
            return fallback
        if isinstance(name_block, str):
            return self.resolve(name_block, name_block) or fallback

        key = name_block.scalar("key") if hasattr(name_block, "scalar") else None
        if not key:
            return fallback

        vars_map: Dict[str, str] = {}
        vars_block = name_block.get_block("variables") if hasattr(name_block, "get_block") else None
        if vars_block is not None:
            for item in vars_block.anonymous_blocks():
                vkey = item.scalar("key")
                val_blk = item.get_block("value")
                if vkey and val_blk is not None:
                    vars_map[vkey] = self.resolve_name_block(val_blk, "")
                elif vkey:
                    raw_val = item.scalar("value")
                    if raw_val:
                        vars_map[vkey] = self.resolve(raw_val, raw_val) or raw_val

        # Handle Stellaris 4.x composite empire/planet/leader templates
        if key in ("%ADJECTIVE%", "%ADJ%") or (key.startswith("%") and key.endswith("%") and key not in self.entries):
            parts = [vars_map[k] for k in sorted(vars_map) if vars_map[k]]
            if parts:
                return " ".join(parts)
            return fallback
        if key == "AofB":
            a = vars_map.get("1") or vars_map.get("A") or ""
            b = vars_map.get("2") or vars_map.get("B") or ""
            if a and b:
                return f"{b}{a}" if _has_cjk(a + b) else f"{a} of {b}"

        resolved = self.entries.get(key)
        if resolved is None:
            # Literal custom names (e.g. "太平天国", "太阳") or fallback keys
            text = key
        else:
            text = resolved

        if vars_map:
            for vk, vv in vars_map.items():
                text = text.replace(f"[{vk}]", vv)
                text = text.replace(f"${vk}$", vv)
            # Clean any leftover $var$ keys from template expansions
            text = self._expand_inline(text)
            # Also handle nested placeholder like "%ADJ%" inside templates
            if "%ADJ%" in text or "%ADJECTIVE%" in text:
                joined = " ".join(v for v in vars_map.values() if v)
                if joined:
                    text = text.replace("%ADJECTIVE%", joined).replace("%ADJ%", joined)
            # If template still looks like "$prefix$$suffix$", join variable values
            if "$" in text and vars_map:
                joined = "".join(v for k, v in sorted(vars_map.items()) if v)
                if joined:
                    text = joined
        else:
            text = self._expand_inline(text)

        return text.strip() or fallback

    @classmethod
    def from_game_dir(
        cls,
        game_dir: Path,
        language: str = "english",
        fallback_languages: Optional[Sequence[str]] = None,
    ) -> "Localisation":
        langs: List[str] = [language]
        if fallback_languages:
            for fl in fallback_languages:
                if fl not in langs:
                    langs.append(fl)
        elif language != "english":
            langs.append("english")

        cache_key = (str(Path(game_dir).resolve()), tuple(langs))
        cached = _CACHE.get(cache_key)
        if cached is not None:
            return cached

        # Compute lightweight fingerprint from localisation files for persistent disk cache.
        file_list: List[Tuple[str, Path]] = []
        max_mtime = 0
        for lang in reversed(langs):
            directory = Path(game_dir) / "localisation" / lang
            if not directory.is_dir():
                continue
            for path in sorted(directory.rglob("*.yml")):
                file_list.append((lang, path))
                try:
                    st = path.stat()
                    if st.st_mtime_ns > max_mtime:
                        max_mtime = st.st_mtime_ns
                except OSError:
                    pass

        sig = hashlib.sha1(
            f"{cache_key[0]}|{','.join(langs)}|{len(file_list)}|{max_mtime}".encode("utf-8")
        ).hexdigest()[:16]
        disk_path = _DISK_CACHE_DIR / f"loc_{sig}.json"
        if disk_path.is_file():
            try:
                loaded = json.loads(disk_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and loaded:
                    loc = cls(loaded)
                    _CACHE[cache_key] = loc
                    return loc
            except Exception:
                pass

        entries: Dict[str, str] = {}
        # Load fallbacks first so primary language overrides them.
        for _lang, path in file_list:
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

        if entries:
            try:
                _DISK_CACHE_DIR.mkdir(parents=True, exist_ok=True)
                tmp = disk_path.with_suffix(f".tmp.{os.getpid()}")
                tmp.write_text(json.dumps(entries, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp, disk_path)
            except OSError:
                pass

        loc = cls(entries)
        _CACHE[cache_key] = loc
        return loc


def _has_cjk(text: str) -> bool:
    for ch in text:
        if "\u4e00" <= ch <= "\u9fff":
            return True
    return False
