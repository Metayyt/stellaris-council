"""Read-only local Clausewitz script knowledge base + online Stellaris Wiki search.

Allows the LLM strategist to:
  1. Enumerate exact legal policies, edicts, technologies, and decisions from the
     installed Stellaris 4.6.2 script files (never modifies game files).
  2. Read an event's exact options, triggers, resource gains/costs, and follow-up
     chains straight from ``events/*.txt`` with Chinese/English localisation.
  3. Query the official Stellaris Paradox Wiki API online for unfamiliar events,
     leviathans, crisis strategies, or meta recommendations.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

from .localisation import Localisation
from .probe import detect_game_dir
from .savefile import ClausewitzBlock, parse_clausewitz

_KB_CACHE_DIR = Path(__file__).resolve().parent.parent.parent / "runtime" / "cache"

_EVENT_ID_RE = re.compile(r"^\s*id\s*=\s*([A-Za-z0-9_.\-]+)", re.M)
_RISK_KEYWORDS = (
    "create_fleet",
    "declare_war",
    "kill_leader",
    "kill_pop",
    "destroy_colony",
    "set_country_type",
    "add_modifier",
    "begin_event_chain",
    "spawn_system",
)
_REWARD_KEYWORDS = (
    "add_resource",
    "add_monthly_resource_mult",
    "give_technology",
    "add_tech_progress",
    "add_relic",
    "add_research_option",
    "add_unity",
)


def _strip_comments(text: str) -> str:
    out_lines: List[str] = []
    for line in text.splitlines():
        if "#" in line:
            in_str = False
            cut = None
            for i, ch in enumerate(line):
                if ch == '"':
                    in_str = not in_str
                elif ch == "#" and not in_str:
                    cut = i
                    break
            if cut is not None:
                line = line[:cut]
        if line.strip():
            out_lines.append(line)
    return "\n".join(out_lines)


def _extract_braced_block(text: str, brace_pos: int) -> Tuple_str_int:  # type: ignore[name-defined]
    depth = 0
    in_str = False
    for i in range(brace_pos, len(text)):
        ch = text[i]
        if ch == '"':
            in_str = not in_str
        elif not in_str:
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    return text[brace_pos : i + 1], i + 1
    return text[brace_pos:], len(text)


Tuple_str_int = Any  # Python 3.9 typing alias convenience for helper above


def _safe_parse(path: Path) -> Optional[ClausewitzBlock]:
    try:
        raw = path.read_text(encoding="utf-8-sig", errors="replace")
        return parse_clausewitz(raw)
    except Exception:
        return None


class LocalGameKnowledge:
    """Lazy, read-only index over the installed Stellaris ``common/`` and ``events/``."""

    def __init__(
        self,
        game_dir: Optional[Path] = None,
        language: str = "simp_chinese",
    ) -> None:
        self.game_dir = Path(game_dir) if game_dir is not None else detect_game_dir()
        self.language = language
        self._loc: Optional[Localisation] = None
        self._policies: Optional[Dict[str, Dict[str, Any]]] = None
        self._edicts: Optional[Dict[str, Dict[str, Any]]] = None
        self._techs: Optional[Dict[str, Dict[str, Any]]] = None
        self._agendas: Optional[Dict[str, Dict[str, Any]]] = None
        self._event_cache: Dict[str, Dict[str, Any]] = {}
        self._disk_loaded = False

    def _catalog_cache_path(self) -> Optional[Path]:
        if self.game_dir is None or not self.game_dir.is_dir():
            return None
        file_count = 0
        max_mtime = 0
        for sub in ("policies", "edicts", "technology", "council_agendas"):
            d = self.game_dir / "common" / sub
            if not d.is_dir():
                continue
            for p in d.glob("*.txt"):
                file_count += 1
                try:
                    st = p.stat()
                    if st.st_mtime_ns > max_mtime:
                        max_mtime = st.st_mtime_ns
                except OSError:
                    pass
        sig = hashlib.sha1(
            f"{self.game_dir.resolve()}|{self.language}|{file_count}|{max_mtime}".encode("utf-8")
        ).hexdigest()[:16]
        return _KB_CACHE_DIR / f"kb_{sig}.json"

    def _ensure_disk_cache_loaded(self) -> None:
        if self._disk_loaded:
            return
        self._disk_loaded = True
        cp = self._catalog_cache_path()
        if cp is None or not cp.is_file():
            return
        try:
            data = json.loads(cp.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                if isinstance(data.get("policies"), dict):
                    self._policies = data["policies"]
                if isinstance(data.get("edicts"), dict):
                    self._edicts = data["edicts"]
                if isinstance(data.get("techs"), dict):
                    self._techs = data["techs"]
                if isinstance(data.get("agendas"), dict):
                    self._agendas = data["agendas"]
        except Exception:
            pass

    def _save_disk_cache(self) -> None:
        if (
            self._policies is None
            or self._edicts is None
            or self._techs is None
            or self._agendas is None
        ):
            return
        cp = self._catalog_cache_path()
        if cp is None:
            return
        try:
            _KB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            tmp = cp.with_suffix(f".tmp.{os.getpid()}")
            tmp.write_text(
                json.dumps(
                    {
                        "policies": self._policies,
                        "edicts": self._edicts,
                        "techs": self._techs,
                        "agendas": self._agendas,
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            os.replace(tmp, cp)
        except OSError:
            pass

    def _localisation(self) -> Optional[Localisation]:
        if self._loc is None and self.game_dir is not None and self.game_dir.is_dir():
            self._loc = Localisation.from_game_dir(self.game_dir, self.language)
        return self._loc

    def _loc_text(self, key: str, fallback: Optional[str] = None) -> str:
        loc = self._localisation()
        if loc is None:
            return fallback or key
        return loc.resolve(key, fallback or key) or (fallback or key)

    def policies(self) -> Dict[str, Dict[str, Any]]:
        self._ensure_disk_cache_loaded()
        if self._policies is not None:
            return self._policies
        result: Dict[str, Dict[str, Any]] = {}
        if self.game_dir is None:
            self._policies = result
            return result
        folder = self.game_dir / "common" / "policies"
        if not folder.is_dir():
            self._policies = result
            return result
        for path in sorted(folder.glob("*.txt")):
            blk = _safe_parse(path)
            if blk is None:
                continue
            for policy_key, pblk in blk.entries:
                if not policy_key or not isinstance(pblk, ClausewitzBlock):
                    continue
                if policy_key.startswith("@"):
                    continue
                options: List[Dict[str, Any]] = []
                for opt in pblk.get_all("option"):
                    if not isinstance(opt, ClausewitzBlock):
                        continue
                    opt_name = opt.scalar("name") or ""
                    if not opt_name:
                        continue
                    pf = opt.get_block("policy_flags")
                    flags = [v for _, v in pf.entries if isinstance(v, str)] if pf else []
                    mod_blk = opt.get_block("modifier")
                    modifiers = (
                        {k: v for k, v in mod_blk.entries if k and isinstance(v, str)}
                        if mod_blk
                        else {}
                    )
                    options.append(
                        {
                            "key": opt_name,
                            "label": self._loc_text(f"policy_{opt_name}", self._loc_text(opt_name, opt_name)),
                            "policy_flags": flags,
                            "modifiers": modifiers,
                        }
                    )
                if options:
                    result[policy_key] = {
                        "key": policy_key,
                        "label": self._loc_text(f"policy_{policy_key}", self._loc_text(policy_key, policy_key)),
                        "options": options,
                        "source": path.name,
                    }
        self._policies = result
        self._save_disk_cache()
        return result

    def edicts(self) -> Dict[str, Dict[str, Any]]:
        self._ensure_disk_cache_loaded()
        if self._edicts is not None:
            return self._edicts
        result: Dict[str, Dict[str, Any]] = {}
        if self.game_dir is None:
            self._edicts = result
            return result
        folder = self.game_dir / "common" / "edicts"
        if not folder.is_dir():
            self._edicts = result
            return result
        for path in sorted(folder.glob("*.txt")):
            blk = _safe_parse(path)
            if blk is None:
                continue
            for edict_key, eblk in blk.entries:
                if not edict_key or not isinstance(eblk, ClausewitzBlock) or edict_key.startswith("@"):
                    continue
                mod_blk = eblk.get_block("modifier")
                modifiers = (
                    {k: v for k, v in mod_blk.entries if k and isinstance(v, str)}
                    if mod_blk
                    else {}
                )
                res_blk = eblk.get_block("resources")
                upkeep: Dict[str, str] = {}
                cost: Dict[str, str] = {}
                if res_blk is not None:
                    ub = res_blk.get_block("upkeep")
                    cb = res_blk.get_block("cost")
                    if ub is not None:
                        upkeep = {k: v for k, v in ub.entries if k and isinstance(v, str)}
                    if cb is not None:
                        cost = {k: v for k, v in cb.entries if k and isinstance(v, str)}
                result[edict_key] = {
                    "key": edict_key,
                    "label": self._loc_text(f"edict_{edict_key}", self._loc_text(edict_key, edict_key)),
                    "length": eblk.scalar("length") or "",
                    "modifiers": modifiers,
                    "cost": cost,
                    "upkeep": upkeep,
                    "source": path.name,
                }
        self._edicts = result
        self._save_disk_cache()
        return result

    def technologies(self) -> Dict[str, Dict[str, Any]]:
        self._ensure_disk_cache_loaded()
        if self._techs is not None:
            return self._techs
        result: Dict[str, Dict[str, Any]] = {}
        if self.game_dir is None:
            self._techs = result
            return result
        folder = self.game_dir / "common" / "technology"
        if not folder.is_dir():
            self._techs = result
            return result
        for path in sorted(folder.glob("*.txt")):
            blk = _safe_parse(path)
            if blk is None:
                continue
            for tech_key, tblk in blk.entries:
                if not tech_key or not isinstance(tblk, ClausewitzBlock) or tech_key.startswith("@"):
                    continue
                prereq_blk = tblk.get_block("prerequisites")
                prereqs = [v for _, v in prereq_blk.entries if isinstance(v, str)] if prereq_blk else []
                result[tech_key] = {
                    "key": tech_key,
                    "label": self._loc_text(tech_key, tech_key),
                    "area": tblk.scalar("area") or "",
                    "tier": tblk.scalar("tier") or "",
                    "cost": tblk.scalar("cost") or "",
                    "category": [v for _, v in (tblk.get_block("category") or ClausewitzBlock()).entries if isinstance(v, str)],
                    "prerequisites": prereqs,
                }
        self._techs = result
        self._save_disk_cache()
        return result

    def agendas(self) -> Dict[str, Dict[str, Any]]:
        """Index Stellaris 4.x ``common/council_agendas/*.txt`` read-only."""
        self._ensure_disk_cache_loaded()
        if self._agendas is not None:
            return self._agendas
        result: Dict[str, Dict[str, Any]] = {}
        if self.game_dir is None:
            self._agendas = result
            return result
        folder = self.game_dir / "common" / "council_agendas"
        if not folder.is_dir():
            self._agendas = result
            return result
        for path in sorted(folder.glob("*.txt")):
            blk = _safe_parse(path)
            if blk is None:
                continue
            for ag_key, ablk in blk.entries:
                if not ag_key or not isinstance(ablk, ClausewitzBlock) or ag_key.startswith("@"):
                    continue
                fin_mod = ablk.get_block("finish_modifier")
                modifiers = (
                    {k: v for k, v in fin_mod.entries if k and isinstance(v, str)}
                    if fin_mod
                    else {}
                )
                result[ag_key] = {
                    "key": ag_key,
                    "label": self._loc_text(f"council_{ag_key}_name", self._loc_text(ag_key, ag_key)),
                    "agenda_cost": ablk.scalar("agenda_cost") or "",
                    "agenda_cooldown": ablk.scalar("agenda_cooldown") or "",
                    "finish_modifier": modifiers,
                    "source": path.name,
                }
        self._agendas = result
        self._save_disk_cache()
        return result

    def lookup_event(self, event_id: str) -> Dict[str, Any]:
        """Locate and summarize a Clausewitz event by exact ID (e.g. ``anomaly.1``)."""
        event_id = event_id.strip()
        if not event_id:
            return {"found": False, "error": "empty event_id"}
        if event_id in self._event_cache:
            return self._event_cache[event_id]
        if self.game_dir is None:
            return {"found": False, "event_id": event_id, "error": "game_dir unavailable"}
        events_dir = self.game_dir / "events"
        if not events_dir.is_dir():
            return {"found": False, "event_id": event_id, "error": "events directory not found"}

        needle_re = re.compile(rf"\bid\s*=\s*{re.escape(event_id)}(?![A-Za-z0-9_.\-])")
        for path in sorted(events_dir.rglob("*.txt")):
            try:
                raw = path.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                continue
            if event_id not in raw:
                continue
            if not needle_re.search(raw):
                continue

            parsed = self._extract_event_from_text(event_id, raw, path.name)
            if parsed is not None:
                self._event_cache[event_id] = parsed
                return parsed

        result = {"found": False, "event_id": event_id, "error": "event id not found in events/"}
        self._event_cache[event_id] = result
        return result

    def _extract_event_from_text(
        self, event_id: str, raw: str, filename: str
    ) -> Optional[Dict[str, Any]]:
        clean = _strip_comments(raw)
        id_line_re = re.compile(
            rf"^\s*id\s*=\s*{re.escape(event_id)}(?![A-Za-z0-9_.\-])", re.M
        )
        top_event_re = re.compile(r"^[A-Za-z_]+_event\s*=\s*\{", re.M)

        blk: Optional[ClausewitzBlock] = None
        for ev_match in top_event_re.finditer(clean):
            brace_pos = clean.find("{", ev_match.start())
            if brace_pos == -1:
                continue
            block_text, _ = _extract_braced_block(clean, brace_pos)
            # Fast filter before parsing full block
            if event_id not in block_text:
                continue
            if not id_line_re.search(block_text):
                continue
            try:
                cand = parse_clausewitz(block_text[1:-1])
            except Exception:
                continue
            if cand.scalar("id") == event_id:
                blk = cand
                break

        if blk is None:
            return None

        title_key = blk.scalar("title") or ""
        desc_val = blk.get("desc")
        desc_key = desc_val if isinstance(desc_val, str) else ""
        if isinstance(desc_val, ClausewitzBlock):
            desc_key = desc_val.scalar("text") or ""

        hide_window = blk.scalar("hide_window") == "yes"
        immediate_followups: List[str] = []
        imm_blk = blk.get_block("immediate")
        if imm_blk is not None:
            raw_imm = json.dumps(imm_blk.as_dict(), ensure_ascii=False)
            immediate_followups = sorted(
                set(
                    re.findall(
                        r"(?:country_event|planet_event|ship_event|fleet_event).*?id\"?\s*:\s*\"?([A-Za-z0-9_.\-]+)",
                        raw_imm,
                    )
                )
            )[:12]

        options: List[Dict[str, Any]] = []
        for opt_idx, opt in enumerate(blk.get_all("option")):
            if not isinstance(opt, ClausewitzBlock):
                continue
            opt_name = opt.scalar("name") or f"option_{opt_idx}"
            raw_opt = json.dumps(opt.as_dict(), ensure_ascii=False)
            followups = re.findall(
                r"(?:country_event|planet_event|ship_event|fleet_event).*?id\"?\s*:\s*\"?([A-Za-z0-9_.\-]+)",
                raw_opt,
            )
            risk_hits = [kw for kw in _RISK_KEYWORDS if kw in raw_opt]
            reward_hits = [kw for kw in _REWARD_KEYWORDS if kw in raw_opt]
            options.append(
                {
                    "index": opt_idx,
                    "key": opt_name,
                    "label": self._loc_text(opt_name, opt_name),
                    "rewards": reward_hits,
                    "risks": risk_hits,
                    "followups": sorted(set(followups))[:8],
                    "script_preview": raw_opt[:600],
                }
            )

        return {
            "found": True,
            "event_id": event_id,
            "file": filename,
            "hide_window": hide_window,
            "immediate_followups": immediate_followups,
            "title_key": title_key,
            "title": self._loc_text(title_key, title_key) if title_key else event_id,
            "desc_key": desc_key,
            "desc": self._loc_text(desc_key, desc_key) if desc_key else "",
            "options": options,
        }

    def search_local(self, query: str) -> Dict[str, Any]:
        q = query.strip().lower()
        if not q:
            return {"policies": [], "edicts": [], "technologies": []}
        return {
            "policies": [
                p for p in self.policies().values()
                if q in p["key"].lower() or q in p["label"].lower()
            ][:10],
            "edicts": [
                e for e in self.edicts().values()
                if q in e["key"].lower() or q in e["label"].lower()
            ][:10],
            "technologies": [
                t for t in self.technologies().values()
                if q in t["key"].lower() or q in t["label"].lower()
            ][:12],
        }


class WikiSearcher:
    """Live Stellaris Paradox Wiki API client (zero third-party dependencies)."""

    API_URL = "https://stellaris.paradoxwikis.com/api.php"

    def __init__(self, timeout: float = 8.0) -> None:
        self.timeout = timeout

    def search(self, query: str, limit: int = 4) -> Dict[str, Any]:
        query = query.strip()
        if not query:
            return {"ok": False, "query": query, "results": [], "error": "empty query"}
        params = urllib.parse.urlencode(
            {
                "action": "query",
                "list": "search",
                "format": "json",
                "srsearch": query,
                "srlimit": str(max(1, min(limit, 8))),
            }
        )
        url = f"{self.API_URL}?{params}"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "StellarisCouncil/0.2 (macOS local research assistant)"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception as exc:
            return {"ok": False, "query": query, "results": [], "error": str(exc)}

        hits = []
        for item in data.get("query", {}).get("search", []):
            title = item.get("title", "")
            snippet = re.sub(r"<[^>]+>", "", item.get("snippet", ""))
            page_url = f"https://stellaris.paradoxwikis.com/{urllib.parse.quote(title.replace(' ', '_'))}"
            hits.append({"title": title, "snippet": snippet, "url": page_url})
        return {"ok": True, "query": query, "results": hits}

    def fetch_extract(self, title: str, max_chars: int = 1800) -> Dict[str, Any]:
        params = urllib.parse.urlencode(
            {
                "action": "query",
                "prop": "extracts",
                "explaintext": "1",
                "titles": title,
                "format": "json",
            }
        )
        url = f"{self.API_URL}?{params}"
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "StellarisCouncil/0.2 (macOS local research assistant)"},
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except Exception as exc:
            return {"ok": False, "title": title, "error": str(exc)}
        pages = data.get("query", {}).get("pages", {})
        for page in pages.values():
            extract = str(page.get("extract") or "")
            if extract:
                return {"ok": True, "title": page.get("title", title), "extract": extract[:max_chars]}
        return {"ok": False, "title": title, "error": "no extract found"}
