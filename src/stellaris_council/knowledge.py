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


_STRATEGIC_RESOURCES = {
    "volatile_motes",
    "exotic_gases",
    "rare_crystals",
    "sr_zro",
    "sr_dark_matter",
    "sr_living_metal",
    "nanites",
    "minor_artifacts",
    "astral_threads",
}

_UNCHECKABLE_GATED_KEYS = {
    "has_crisis_level",
    "is_galactic_custodian",
    "is_galactic_emperor",
    "is_galactic_community_member",
    "has_federation",
    "any_owned_planet",
    "any_relation",
    "has_relic",
    "has_seen_any_bypass",
    "has_global_flag",
    "is_at_war",
    "has_overlord",
    "is_subject",
}


def _eval_trigger_dict(
    blk: Any,
    empire: Any,
    *,
    is_potential: bool = True,
) -> tuple[bool, List[str]]:
    """Conservative recursive evaluator for common Stellaris 4.x country triggers."""
    if not isinstance(blk, dict) or not blk:
        return True, []
    reasons: List[str] = []

    authority = str(getattr(empire, "authority", "") or "")
    origin = str(getattr(empire, "origin", "") or "")
    ethics = set(getattr(empire, "ethics", []) or [])
    civics = set(getattr(empire, "civics", []) or [])
    techs = set(getattr(empire, "researched_techs", []) or [])
    traditions = set(getattr(empire, "traditions", []) or [])
    perks = set(getattr(empire, "ascension_perks", []) or [])
    pflags = set(getattr(empire, "policy_flags", []) or [])
    relics = set(getattr(empire, "relics", []) or [])
    active_edicts = set(getattr(empire, "edicts", []) or [])
    stockpiles = getattr(empire, "stockpiles", {}) or {}
    income = getattr(empire, "monthly_income", {}) or getattr(empire, "monthly_balance", {}) or {}

    is_hive = authority == "auth_hive_mind"
    is_machine = authority == "auth_machine_intelligence"
    is_gestalt = is_hive or is_machine
    is_megacorp = authority == "auth_corporate"
    is_regular = not is_gestalt
    is_nomadic = "nomad" in origin or "nomad" in authority or any("nomad" in c for c in civics)

    _CIVIC_EMPIRE_FLAGS = {
        "is_galactic_curators_empire": {"civic_galactic_curators", "civic_corporate_galactic_curators", "civic_hive_galactic_curators", "civic_machine_galactic_curators"},
        "is_dark_consortium_empire": {"civic_dark_consortium", "civic_corporate_dark_consortium"},
        "is_entropy_drinkers_empire": {"civic_entropy_drinkers", "civic_corporate_entropy_drinkers", "civic_hive_entropy_drinkers", "civic_machine_entropy_drinkers"},
        "is_natural_design_empire": {"civic_natural_design", "civic_corporate_natural_design", "civic_hive_natural_design"},
        "is_criminal_syndicate": {"civic_criminal_heritage"},
        "is_catalytic_empire": {"civic_catalytic_processing", "civic_corporate_catalytic_processing", "civic_hive_catalytic_processing", "civic_machine_catalytic_processing"},
        "is_anglers_empire": {"civic_anglers", "civic_corporate_anglers"},
        "is_memorialist_empire": {"civic_memorialist", "civic_hive_memorialist", "civic_machine_memorialist"},
        "is_death_cult_empire": {"civic_death_cult", "civic_death_cult_corporate"},
        "is_idyllic_bloom_empire": {"civic_idyllic_bloom", "civic_hive_idyllic_bloom"},
        "is_astrometeorology_empire": {"civic_astrometeorology", "civic_corporate_astrometeorology", "civic_hive_astrometeorology", "civic_machine_astrometeorology"},
        "is_beastmasters_empire": {"civic_beastmasters", "civic_corporate_beastmasters", "civic_hive_beastmasters", "civic_machine_beastmasters"},
    }

    def _as_list(val: Any) -> List[Any]:
        return val if isinstance(val, list) else [val]

    def _check_single(key: str, val: Any) -> tuple[bool, Optional[str]]:
        if key == "always":
            if str(val).lower() == "no":
                return False, "事件/剧情专属或已禁用"
            return True, None
        if key == "is_gestalt":
            want = str(val).lower() == "yes"
            if is_gestalt != want:
                return False, "仅格式塔政体" if want else "格式塔不可用"
            return True, None
        if key == "is_regular_empire":
            want = str(val).lower() == "yes"
            if is_regular != want:
                return False, "仅常规政体" if want else "常规政体不可用"
            return True, None
        if key == "is_machine_empire":
            want = str(val).lower() == "yes"
            if is_machine != want:
                return False, "仅机械帝国" if want else "机械帝国不可用"
            return True, None
        if key == "is_hive_empire":
            want = str(val).lower() == "yes"
            if is_hive != want:
                return False, "仅蜂巢思维" if want else "蜂巢思维不可用"
            return True, None
        if key == "is_megacorp":
            want = str(val).lower() == "yes"
            if is_megacorp != want:
                return False, "仅巨型企业" if want else "巨型企业不可用"
            return True, None
        if key == "is_wilderness_empire":
            want = str(val).lower() == "yes"
            is_wild = origin == "origin_wilderness"
            if is_wild != want:
                return False, "仅荒野起源" if want else "荒野起源不可用"
            return True, None
        if key == "is_nomadic":
            want = str(val).lower() == "yes"
            if is_nomadic != want:
                return False, "仅游牧帝国" if want else "游牧帝国不可用"
            return True, None
        if key in _CIVIC_EMPIRE_FLAGS:
            want = str(val).lower() == "yes"
            has_c = bool(civics & _CIVIC_EMPIRE_FLAGS[key])
            if has_c != want:
                return False, f"需要特定国民理念 ({key})" if want else f"国民理念互斥 ({key})"
            return True, None
        if key == "is_individual_machine":
            want = str(val).lower() == "yes"
            has_im = is_machine and not is_gestalt
            if has_im != want:
                return False, "仅个体机械帝国" if want else "个体机械帝国不可用"
            return True, None
        if key in ("is_synthetic_empire", "has_synthetic_ascension", "has_cybernetic_ascension", "has_genetic_ascension", "has_psionic_ascension", "has_purity_ascension", "has_cloning_ascension", "has_mutation_ascension"):
            want = str(val).lower() == "yes"
            if want:
                return False, f"需要飞升路线 {key}"
            return True, None
        if key == "has_edict":
            sval = str(val)
            if sval not in active_edicts:
                return False, f"未启用法令 {sval}"
            return True, None
        if key == "has_resource" and isinstance(val, dict):
            rtype = str(val.get("type") or "")
            if rtype and float(stockpiles.get(rtype, 0.0) or 0.0) <= 0.0 and float(income.get(rtype, 0.0) or 0.0) <= 0.0:
                return False, f"缺乏资源 {rtype}"
            return True, None
        if key in ("has_menace_perk", "has_modifier", "any_situation", "num_researched_techs_of_tier", "has_tech_option", "has_special_project", "has_crisis_level", "is_galactic_custodian", "is_galactic_emperor", "has_federation", "any_owned_planet", "has_overlord", "is_subject"):
            return False, f"需要特殊条件 {key}"
        if key.startswith("is_") and key.endswith("_empire") and str(val).lower() == "yes":
            return False, f"需要特定帝国类型 {key}"
        if key == "has_origin":
            sval = str(val)
            if origin != sval:
                return False, f"需要起源 {sval}"
            return True, None
        if key == "has_authority":
            sval = str(val)
            if authority != sval:
                return False, f"需要政体 {sval}"
            return True, None
        if key == "has_ethic":
            sval = str(val)
            # Handle fanatic equivalence conservatively
            base_match = sval in ethics
            if not base_match and sval.startswith("ethic_") and not sval.startswith("ethic_fanatic_"):
                fan = "ethic_fanatic_" + sval[len("ethic_") :]
                base_match = fan in ethics
            if not base_match:
                return False, f"需要思潮 {sval}"
            return True, None
        if key in ("is_egalitarian", "is_authoritarian", "is_xenophobe", "is_xenophile", "is_pacifist", "is_militarist", "is_spiritualist", "is_materialist"):
            want = str(val).lower() == "yes"
            eth_name = key[len("is_") :]
            has_e = (f"ethic_{eth_name}" in ethics) or (f"ethic_fanatic_{eth_name}" in ethics)
            if has_e != want:
                return False, f"需要思潮 ethic_{eth_name}" if want else f"思潮互斥 ethic_{eth_name}"
            return True, None
        if key in ("has_civic", "has_valid_civic"):
            sval = str(val)
            if sval not in civics:
                return False, f"需要国民理念 {sval}"
            return True, None
        if key == "has_technology":
            sval = str(val)
            if sval not in techs:
                return False, f"需要科技 {sval}"
            return True, None
        if key in ("has_tradition", "has_active_tradition"):
            sval = str(val)
            if sval not in traditions:
                return False, f"需要传统 {sval}"
            return True, None
        if key in ("has_comms_with_alien_empire", "has_comms_with_alien_civilization"):
            want = str(val).lower() == "yes"
            has_comms = any(bool(r.get("communications")) for r in (getattr(empire, "relations", []) or []))
            if has_comms != want:
                return False, "需要已接触外星文明" if want else "已接触外星文明时不可用"
            return True, None
        if key in ("is_galactic_community_member", "is_active_resolution", "has_active_tenet"):
            if str(val).lower() == "no":
                return True, None
            return False, f"需要星河共同体/教义条件 {key}"
        if key == "has_ascension_perk":
            sval = str(val)
            if sval not in perks:
                return False, f"需要飞升 {sval}"
            return True, None
        if key == "has_policy_flag":
            sval = str(val)
            if sval not in pflags:
                return False, f"需要政策条件 {sval}"
            return True, None
        if key == "has_relic":
            sval = str(val)
            if sval not in relics:
                return False, f"需要遗珍 {sval}"
            return True, None
        if key == "has_country_flag":
            sval = str(val)
            if sval not in pflags:
                return False, f"需要解锁标记 {sval}"
            return True, None
        if key == "custom_tooltip" and isinstance(val, dict):
            ok_ct, rs_ct = _eval_trigger_dict(val, empire, is_potential=is_potential)
            return ok_ct, (rs_ct[0] if (not ok_ct and rs_ct) else None)
        if key in ("OR", "or"):
            sub_list = _as_list(val)
            if not any(isinstance(sd, dict) and _eval_trigger_dict(sd, empire, is_potential=is_potential)[0] for sd in sub_list):
                return False, "未满足任一前置条件"
            return True, None
        if key in ("AND", "and"):
            for sd in _as_list(val):
                if isinstance(sd, dict):
                    ok, rs = _eval_trigger_dict(sd, empire, is_potential=is_potential)
                    if not ok:
                        return False, (rs[0] if rs else "未满足复合条件")
            return True, None
        if key in ("NOR", "nor"):
            for sd in _as_list(val):
                if isinstance(sd, dict):
                    ok, _rs = _eval_trigger_dict(sd, empire, is_potential=is_potential)
                    if ok:
                        return False, "触发互斥限制"
            return True, None
        if key in ("NOT", "not"):
            for sd in _as_list(val):
                if isinstance(sd, dict):
                    ok, _rs = _eval_trigger_dict(sd, empire, is_potential=is_potential)
                    if ok:
                        return False, "触发排除条件"
            return True, None
        return True, None

    for k, v in blk.items():
        if k in ("fail_text", "text", "success_text", "value"):
            continue
        if k in ("OR", "AND", "NOR", "NOT", "or", "and", "nor", "not"):
            ok, msg = _check_single(k, v)
            if not ok and msg:
                reasons.append(msg)
        else:
            for item in _as_list(v):
                ok, msg = _check_single(k, item)
                if not ok and msg:
                    reasons.append(msg)
    # Deduplicate preserving order
    dedup = list(dict.fromkeys(reasons))
    return len(dedup) == 0, dedup[:3]


def evaluate_edict_eligibility(edict_meta: Dict[str, Any], empire: Any) -> tuple[bool, List[str]]:
    """Return ``(eligible, blocked_reasons)`` for one edict on ``empire``."""
    key = str(edict_meta.get("key") or "")
    if key in (getattr(empire, "edicts", []) or []):
        return True, []
    reasons: List[str] = []

    # Check tech prerequisites
    researched = set(getattr(empire, "researched_techs", []) or [])
    for prereq in edict_meta.get("prerequisites") or []:
        if prereq and prereq not in researched:
            reasons.append(f"需要科技 {prereq}")
    for group in edict_meta.get("prerequisites_any") or []:
        if group and not any(t in researched for t in group):
            reasons.append(f"需要任一科技 {'/'.join(group[:2])}")

    # Evaluate potential & allow triggers
    ok_p, r_p = _eval_trigger_dict(edict_meta.get("potential"), empire, is_potential=True)
    if not ok_p:
        reasons.extend(r_p)
    ok_a, r_a = _eval_trigger_dict(edict_meta.get("allow"), empire, is_potential=False)
    if not ok_a:
        reasons.extend(r_a)

    # Check strategic resource availability for cost/upkeep
    stockpiles = getattr(empire, "stockpiles", {}) or {}
    income = getattr(empire, "monthly_income", {}) or getattr(empire, "monthly_balance", {}) or {}
    for bucket_name in ("cost", "upkeep"):
        bucket = edict_meta.get(bucket_name) or {}
        for rk in bucket:
            if rk in _STRATEGIC_RESOURCES:
                if float(stockpiles.get(rk, 0.0) or 0.0) <= 0.0 and float(income.get(rk, 0.0) or 0.0) <= 0.0:
                    reasons.append(f"缺乏战略资源 {rk}")

    dedup = list(dict.fromkeys(reasons))
    return len(dedup) == 0, dedup[:3]


def evaluate_agenda_eligibility(agenda_meta: Dict[str, Any], empire: Any) -> tuple[bool, List[str]]:
    reasons: List[str] = []
    ok_p, r_p = _eval_trigger_dict(agenda_meta.get("potential"), empire, is_potential=True)
    if not ok_p:
        reasons.extend(r_p)
    ok_a, r_a = _eval_trigger_dict(agenda_meta.get("allow"), empire, is_potential=False)
    if not ok_a:
        reasons.extend(r_a)
    cd = (getattr(empire, "council_agenda", {}) or {}).get("cooldowns") or {}
    if agenda_meta.get("key") in cd:
        reasons.append("议程冷却中")
    dedup = list(dict.fromkeys(reasons))
    return len(dedup) == 0, dedup[:3]


def evaluate_tradition_tree_eligibility(tree_meta: Dict[str, Any], empire: Any) -> tuple[bool, List[str]]:
    ok_p, r_p = _eval_trigger_dict(tree_meta.get("potential"), empire, is_potential=True)
    return ok_p, r_p


def evaluate_ascension_perk_eligibility(perk_meta: Dict[str, Any], empire: Any) -> tuple[bool, List[str]]:
    key = str(perk_meta.get("key") or "")
    if key in (getattr(empire, "ascension_perks", []) or []):
        return False, ["已激活"]
    reasons: List[str] = []
    ok_p, r_p = _eval_trigger_dict(perk_meta.get("potential"), empire, is_potential=True)
    if not ok_p:
        reasons.extend(r_p)
    ok_a, r_a = _eval_trigger_dict(perk_meta.get("possible"), empire, is_potential=False)
    if not ok_a:
        reasons.extend(r_a)
    dedup = list(dict.fromkeys(reasons))
    return len(dedup) == 0, dedup[:3]


_HIGH_RISK_EVENT_KEYWORDS = (
    "kill_leader",
    "declare_war",
    "destroy_colony",
    "set_country_type",
    "crisis",
    "end_of_the_cycle",
    "delete_fleet",
    "remove_planet",
)
_MEDIUM_RISK_EVENT_KEYWORDS = (
    "create_fleet",
    "kill_pop",
    "add_modifier",
    "begin_event_chain",
    "spawn_system",
)


def assess_event_risk(event_info: Dict[str, Any]) -> Dict[str, Any]:
    """Classify an event's risk tier for hard-pause & approval gating.

    Returns ``{risk_tier, flags, requires_approval, summary}``. Unknown or
    unfound (e.g. modded) events are conservatively treated as ``high`` risk.
    """
    info = event_info if isinstance(event_info, dict) else {}
    flags: List[str] = []

    found = info.get("found")
    if found is False:
        flags.append("unknown_event")
        return {
            "risk_tier": "high",
            "flags": flags,
            "requires_approval": True,
            "summary": "未知或未在本地脚本中定位的事件（可能来自模组），需人工确认",
        }

    # Build normalized haystack across event metadata and all options.
    parts: List[str] = [
        str(info.get("event_id") or info.get("event_key") or ""),
        str(info.get("title") or ""),
        str(info.get("desc") or ""),
        " ".join(str(x) for x in (info.get("immediate_followups") or [])),
    ]
    for opt in info.get("options") or []:
        if not isinstance(opt, dict):
            continue
        parts.append(str(opt.get("key") or ""))
        parts.append(str(opt.get("label") or ""))
        parts.append(str(opt.get("script_preview") or ""))
        parts.append(str(opt.get("tooltip") or ""))
        parts.append(" ".join(str(x) for x in (opt.get("risks") or [])))
        parts.append(" ".join(str(x) for x in (opt.get("followups") or [])))
    haystack = " ".join(parts).lower()

    high_hits = [kw for kw in _HIGH_RISK_EVENT_KEYWORDS if kw in haystack]
    med_hits = [kw for kw in _MEDIUM_RISK_EVENT_KEYWORDS if kw in haystack]
    flags.extend(high_hits)
    for kw in med_hits:
        if kw not in flags:
            flags.append(kw)

    if high_hits:
        return {
            "risk_tier": "high",
            "flags": flags,
            "requires_approval": True,
            "summary": f"高风险事件，涉及不可逆/重大效果：{', '.join(high_hits)}",
        }
    if med_hits:
        return {
            "risk_tier": "medium",
            "flags": flags,
            "requires_approval": False,
            "summary": f"中等风险事件，包含效果：{', '.join(med_hits)}",
        }
    return {
        "risk_tier": "low",
        "flags": flags,
        "requires_approval": False,
        "summary": "低风险常规事件",
    }


def evaluate_decision_eligibility(decision_meta: Dict[str, Any], empire: Any) -> tuple[bool, List[str]]:
    """Conservative country-level eligibility check for planetary decisions."""
    reasons: List[str] = []
    ok_p, r_p = _eval_trigger_dict(decision_meta.get("potential"), empire, is_potential=True)
    if not ok_p:
        reasons.extend(r_p)
    ok_a, r_a = _eval_trigger_dict(decision_meta.get("allow"), empire, is_potential=False)
    if not ok_a:
        reasons.extend(r_a)
    stockpiles = getattr(empire, "stockpiles", {}) or {}
    income = getattr(empire, "monthly_income", {}) or getattr(empire, "monthly_balance", {}) or {}
    for rk in (decision_meta.get("cost") or {}):
        if rk in _STRATEGIC_RESOURCES:
            if float(stockpiles.get(rk, 0.0) or 0.0) <= 0.0 and float(income.get(rk, 0.0) or 0.0) <= 0.0:
                reasons.append(f"缺乏战略资源 {rk}")
    dedup = list(dict.fromkeys(reasons))
    return len(dedup) == 0, dedup[:3]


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
        self._trad_cats: Optional[Dict[str, Dict[str, Any]]] = None
        self._traditions: Optional[Dict[str, Dict[str, Any]]] = None
        self._asc_perks: Optional[Dict[str, Dict[str, Any]]] = None
        self._relics: Optional[Dict[str, Dict[str, Any]]] = None
        self._decisions: Optional[Dict[str, Dict[str, Any]]] = None
        self._resolutions: Optional[Dict[str, Dict[str, Any]]] = None
        self._war_goals: Optional[Dict[str, Dict[str, Any]]] = None
        self._buildings: Optional[Dict[str, Dict[str, Any]]] = None
        self._districts: Optional[Dict[str, Dict[str, Any]]] = None
        self._event_cache: Dict[str, Dict[str, Any]] = {}
        self._disk_loaded = False

    def set_language(self, language: str) -> None:
        if language == self.language:
            return
        self.language = language
        self._loc = None
        self._policies = None
        self._edicts = None
        self._techs = None
        self._agendas = None
        self._trad_cats = None
        self._traditions = None
        self._asc_perks = None
        self._relics = None
        self._decisions = None
        self._resolutions = None
        self._war_goals = None
        self._buildings = None
        self._districts = None
        self._event_cache.clear()
        self._disk_loaded = False

    def _catalog_cache_path(self) -> Optional[Path]:
        if self.game_dir is None or not self.game_dir.is_dir():
            return None
        file_count = 0
        max_mtime = 0
        for sub in (
            "policies",
            "edicts",
            "technology",
            "council_agendas",
            "tradition_categories",
            "traditions",
            "ascension_perks",
            "relics",
            "decisions",
            "resolutions",
            "war_goals",
            "buildings",
            "districts",
        ):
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
            f"v5|{self.game_dir.resolve()}|{self.language}|{file_count}|{max_mtime}".encode("utf-8")
        ).hexdigest()[:16]
        return _KB_CACHE_DIR / f"kb_v5_{sig}.json"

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
                for attr, key in (
                    ("_policies", "policies"),
                    ("_edicts", "edicts"),
                    ("_techs", "techs"),
                    ("_agendas", "agendas"),
                    ("_trad_cats", "tradition_categories"),
                    ("_traditions", "traditions"),
                    ("_asc_perks", "ascension_perks"),
                    ("_relics", "relics"),
                    ("_decisions", "decisions"),
                    ("_resolutions", "resolutions"),
                    ("_war_goals", "war_goals"),
                    ("_buildings", "buildings"),
                    ("_districts", "districts"),
                ):
                    if isinstance(data.get(key), dict):
                        setattr(self, attr, data[key])
        except Exception:
            pass

    def _save_disk_cache(self) -> None:
        if any(
            x is None
            for x in (
                self._policies,
                self._edicts,
                self._techs,
                self._agendas,
                self._trad_cats,
                self._traditions,
                self._asc_perks,
                self._relics,
                self._decisions,
                self._resolutions,
                self._war_goals,
                self._buildings,
                self._districts,
            )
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
                        "tradition_categories": self._trad_cats,
                        "traditions": self._traditions,
                        "ascension_perks": self._asc_perks,
                        "relics": self._relics,
                        "decisions": self._decisions,
                        "resolutions": self._resolutions,
                        "war_goals": self._war_goals,
                        "buildings": self._buildings,
                        "districts": self._districts,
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
                if policy_key.startswith("@") or policy_key == "inline_script":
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
                if not edict_key or not isinstance(eblk, ClausewitzBlock) or edict_key.startswith("@") or edict_key == "inline_script":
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
                pot_blk = eblk.get_block("potential")
                allow_blk = eblk.get_block("allow")
                prereq_blk = eblk.get_block("prerequisites")
                prereqs: List[str] = []
                prereqs_any: List[List[str]] = []
                if prereq_blk is not None:
                    for pk, pv in prereq_blk.entries:
                        if isinstance(pv, str):
                            prereqs.append(pv)
                        elif pk in ("OR", "or") and isinstance(pv, ClausewitzBlock):
                            opts = [ov for _, ov in pv.entries if isinstance(ov, str)]
                            if opts:
                                prereqs_any.append(opts)
                result[edict_key] = {
                    "key": edict_key,
                    "label": self._loc_text(f"edict_{edict_key}", self._loc_text(edict_key, edict_key)),
                    "length": eblk.scalar("length") or "",
                    "modifiers": modifiers,
                    "cost": cost,
                    "upkeep": upkeep,
                    "prerequisites": prereqs,
                    "prerequisites_any": prereqs_any,
                    "potential": pot_blk.as_dict() if pot_blk else {},
                    "allow": allow_blk.as_dict() if allow_blk else {},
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
                if not tech_key or not isinstance(tblk, ClausewitzBlock) or tech_key.startswith("@") or tech_key == "inline_script":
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
                if not ag_key or not isinstance(ablk, ClausewitzBlock) or ag_key.startswith("@") or ag_key == "inline_script":
                    continue
                fin_mod = ablk.get_block("finish_modifier")
                modifiers = (
                    {k: v for k, v in fin_mod.entries if k and isinstance(v, str)}
                    if fin_mod
                    else {}
                )
                pot_blk = ablk.get_block("potential")
                allow_blk = ablk.get_block("allow")
                result[ag_key] = {
                    "key": ag_key,
                    "label": self._loc_text(f"council_agenda_{ag_key}_name", self._loc_text(f"council_{ag_key}_name", self._loc_text(ag_key, ag_key))),
                    "agenda_cost": ablk.scalar("agenda_cost") or "",
                    "agenda_cooldown": ablk.scalar("agenda_cooldown") or "",
                    "finish_modifier": modifiers,
                    "potential": pot_blk.as_dict() if pot_blk else {},
                    "allow": allow_blk.as_dict() if allow_blk else {},
                    "source": path.name,
                }
        self._agendas = result
        self._save_disk_cache()
        return result

    def tradition_categories(self) -> Dict[str, Dict[str, Any]]:
        self._ensure_disk_cache_loaded()
        if self._trad_cats is not None:
            return self._trad_cats
        result: Dict[str, Dict[str, Any]] = {}
        if self.game_dir is None:
            self._trad_cats = result
            return result
        folder = self.game_dir / "common" / "tradition_categories"
        if not folder.is_dir():
            self._trad_cats = result
            return result
        for path in sorted(folder.glob("*.txt")):
            blk = _safe_parse(path)
            if blk is None:
                continue
            for key, cblk in blk.entries:
                if not key or not isinstance(cblk, ClausewitzBlock) or key.startswith("@") or key == "inline_script":
                    continue
                t_blk = cblk.get_block("traditions")
                t_list = [v for _, v in t_blk.entries if isinstance(v, str)] if t_blk else []
                pot_blk = cblk.get_block("potential")
                result[key] = {
                    "key": key,
                    "label": self._loc_text(key, key),
                    "adoption_bonus": cblk.scalar("adoption_bonus") or "",
                    "finish_bonus": cblk.scalar("finish_bonus") or "",
                    "traditions": t_list,
                    "potential": pot_blk.as_dict() if pot_blk else {},
                    "source": path.name,
                }
        self._trad_cats = result
        self._save_disk_cache()
        return result

    def traditions(self) -> Dict[str, Dict[str, Any]]:
        self._ensure_disk_cache_loaded()
        if self._traditions is not None:
            return self._traditions
        result: Dict[str, Dict[str, Any]] = {}
        if self.game_dir is None:
            self._traditions = result
            return result
        folder = self.game_dir / "common" / "traditions"
        if not folder.is_dir():
            self._traditions = result
            return result
        for path in sorted(folder.glob("*.txt")):
            blk = _safe_parse(path)
            if blk is None:
                continue
            for key, tblk in blk.entries:
                if not key or not isinstance(tblk, ClausewitzBlock) or key.startswith("@") or key == "inline_script":
                    continue
                mod_blk = tblk.get_block("modifier")
                modifiers = {k: v for k, v in mod_blk.entries if k and isinstance(v, str)} if mod_blk else {}
                poss_blk = tblk.get_block("possible")
                result[key] = {
                    "key": key,
                    "label": self._loc_text(key, key),
                    "unlocks_agenda": tblk.scalar("unlocks_agenda") or "",
                    "modifiers": modifiers,
                    "possible": poss_blk.as_dict() if poss_blk else {},
                    "source": path.name,
                }
        self._traditions = result
        self._save_disk_cache()
        return result

    def ascension_perks(self) -> Dict[str, Dict[str, Any]]:
        self._ensure_disk_cache_loaded()
        if self._asc_perks is not None:
            return self._asc_perks
        result: Dict[str, Dict[str, Any]] = {}
        if self.game_dir is None:
            self._asc_perks = result
            return result
        folder = self.game_dir / "common" / "ascension_perks"
        if not folder.is_dir():
            self._asc_perks = result
            return result
        for path in sorted(folder.glob("*.txt")):
            blk = _safe_parse(path)
            if blk is None:
                continue
            for key, pblk in blk.entries:
                if not key or not isinstance(pblk, ClausewitzBlock) or key.startswith("@") or key == "inline_script":
                    continue
                mod_blk = pblk.get_block("modifier")
                modifiers = {k: v for k, v in mod_blk.entries if k and isinstance(v, str)} if mod_blk else {}
                pot_blk = pblk.get_block("potential")
                poss_blk = pblk.get_block("possible")
                result[key] = {
                    "key": key,
                    "label": self._loc_text(key, key),
                    "modifiers": modifiers,
                    "potential": pot_blk.as_dict() if pot_blk else {},
                    "possible": poss_blk.as_dict() if poss_blk else {},
                    "source": path.name,
                }
        self._asc_perks = result
        self._save_disk_cache()
        return result

    def relics(self) -> Dict[str, Dict[str, Any]]:
        self._ensure_disk_cache_loaded()
        if self._relics is not None:
            return self._relics
        result: Dict[str, Dict[str, Any]] = {}
        if self.game_dir is None:
            self._relics = result
            return result
        folder = self.game_dir / "common" / "relics"
        if not folder.is_dir():
            self._relics = result
            return result
        for path in sorted(folder.glob("*.txt")):
            blk = _safe_parse(path)
            if blk is None:
                continue
            for key, rblk in blk.entries:
                if not key or not isinstance(rblk, ClausewitzBlock) or key.startswith("@") or key == "inline_script":
                    continue
                result[key] = {
                    "key": key,
                    "label": self._loc_text(key, key),
                    "activation_duration": rblk.scalar("activation_duration") or "",
                    "source": path.name,
                }
        self._relics = result
        self._save_disk_cache()
        return result

    def decisions(self) -> Dict[str, Dict[str, Any]]:
        self._ensure_disk_cache_loaded()
        if self._decisions is not None:
            return self._decisions
        result: Dict[str, Dict[str, Any]] = {}
        if self.game_dir is None:
            self._decisions = result
            return result
        folder = self.game_dir / "common" / "decisions"
        if not folder.is_dir():
            self._decisions = result
            return result
        for path in sorted(folder.glob("*.txt")):
            blk = _safe_parse(path)
            if blk is None:
                continue
            for key, dblk in blk.entries:
                if not key or not isinstance(dblk, ClausewitzBlock) or key.startswith("@") or key == "inline_script":
                    continue
                pot_blk = dblk.get_block("potential")
                allow_blk = dblk.get_block("allow")
                res_blk = dblk.get_block("resources")
                cb = res_blk.get_block("cost") if res_blk else None
                cost = {k: v for k, v in cb.entries if k and isinstance(v, str)} if cb else {}
                result[key] = {
                    "key": key,
                    "label": self._loc_text(key, key),
                    "cost": cost,
                    "potential": pot_blk.as_dict() if pot_blk else {},
                    "allow": allow_blk.as_dict() if allow_blk else {},
                    "source": path.name,
                }
        self._decisions = result
        self._save_disk_cache()
        return result

    def resolutions(self) -> Dict[str, Dict[str, Any]]:
        """Index Stellaris 4.x ``common/resolutions/*.txt`` read-only."""
        self._ensure_disk_cache_loaded()
        if self._resolutions is not None:
            return self._resolutions
        result: Dict[str, Dict[str, Any]] = {}
        if self.game_dir is None:
            self._resolutions = result
            return result
        folder = self.game_dir / "common" / "resolutions"
        if not folder.is_dir():
            self._resolutions = result
            return result
        for path in sorted(folder.glob("*.txt")):
            blk = _safe_parse(path)
            if blk is None:
                continue
            for key, rblk in blk.entries:
                if not key or not isinstance(rblk, ClausewitzBlock) or key.startswith("@") or key == "inline_script" or key == "any":
                    continue
                res_blk = rblk.get_block("resources")
                cb = res_blk.get_block("cost") if res_blk else None
                cost = {k: v for k, v in cb.entries if k and isinstance(v, str)} if cb else {}
                pot_blk = rblk.get_block("potential")
                allow_blk = rblk.get_block("allow")
                result[key] = {
                    "key": key,
                    "label": self._loc_text(key, key),
                    "cost": cost,
                    "target": rblk.scalar("target") == "yes",
                    "potential": pot_blk.as_dict() if pot_blk else {},
                    "allow": allow_blk.as_dict() if allow_blk else {},
                    "source": path.name,
                }
        self._resolutions = result
        self._save_disk_cache()
        return result

    def war_goals(self) -> Dict[str, Dict[str, Any]]:
        """Index Stellaris 4.x ``common/war_goals/*.txt`` read-only."""
        self._ensure_disk_cache_loaded()
        if self._war_goals is not None:
            return self._war_goals
        result: Dict[str, Dict[str, Any]] = {}
        if self.game_dir is None:
            self._war_goals = result
            return result
        folder = self.game_dir / "common" / "war_goals"
        if not folder.is_dir():
            self._war_goals = result
            return result
        for path in sorted(folder.glob("*.txt")):
            blk = _safe_parse(path)
            if blk is None:
                continue
            for key, wblk in blk.entries:
                if not key or not isinstance(wblk, ClausewitzBlock) or key.startswith("@") or key == "inline_script":
                    continue
                result[key] = {
                    "key": key,
                    "label": self._loc_text(f"war_goal_{key}", self._loc_text(key, key)),
                    "casus_belli": wblk.scalar("casus_belli") or "",
                    "set_defender_wargoal": wblk.scalar("set_defender_wargoal") or "",
                    "source": path.name,
                }
        self._war_goals = result
        self._save_disk_cache()
        return result

    def buildings(self) -> Dict[str, Dict[str, Any]]:
        """Index Stellaris 4.x ``common/buildings/*.txt`` read-only."""
        self._ensure_disk_cache_loaded()
        if self._buildings is not None:
            return self._buildings
        result: Dict[str, Dict[str, Any]] = {}
        if self.game_dir is None:
            self._buildings = result
            return result
        folder = self.game_dir / "common" / "buildings"
        if not folder.is_dir():
            self._buildings = result
            return result
        for path in sorted(folder.glob("*.txt")):
            blk = _safe_parse(path)
            if blk is None:
                continue
            for key, bblk in blk.entries:
                if not key or not isinstance(bblk, ClausewitzBlock) or key.startswith("@") or key == "inline_script":
                    continue
                res_blk = bblk.get_block("resources")
                cb = res_blk.get_block("cost") if res_blk else None
                cost = {k: v for k, v in cb.entries if k and isinstance(v, str)} if cb else {}
                up_blk = bblk.get_block("upgrades")
                upgrades = [v for _, v in up_blk.entries if isinstance(v, str)] if up_blk else []
                prereq_blk = bblk.get_block("prerequisites")
                prereqs = [v for _, v in prereq_blk.entries if isinstance(v, str)] if prereq_blk else []
                result[key] = {
                    "key": key,
                    "label": self._loc_text(key, key),
                    "category": bblk.scalar("category") or "",
                    "base_buildtime": bblk.scalar("base_buildtime") or "",
                    "cost": cost,
                    "upgrades": upgrades,
                    "prerequisites": prereqs,
                    "source": path.name,
                }
        self._buildings = result
        self._save_disk_cache()
        return result

    def districts(self) -> Dict[str, Dict[str, Any]]:
        """Index Stellaris 4.x ``common/districts/*.txt`` read-only."""
        self._ensure_disk_cache_loaded()
        if self._districts is not None:
            return self._districts
        result: Dict[str, Dict[str, Any]] = {}
        if self.game_dir is None:
            self._districts = result
            return result
        folder = self.game_dir / "common" / "districts"
        if not folder.is_dir():
            self._districts = result
            return result
        for path in sorted(folder.glob("*.txt")):
            blk = _safe_parse(path)
            if blk is None:
                continue
            for key, dblk in blk.entries:
                if not key or not isinstance(dblk, ClausewitzBlock) or key.startswith("@") or key == "inline_script":
                    continue
                res_blk = dblk.get_block("resources")
                cb = res_blk.get_block("cost") if res_blk else None
                cost = {k: v for k, v in cb.entries if k and isinstance(v, str)} if cb else {}
                zs_blk = dblk.get_block("zone_slots")
                zone_slots = [v for _, v in zs_blk.entries if isinstance(v, str)] if zs_blk else []
                result[key] = {
                    "key": key,
                    "label": self._loc_text(key, key),
                    "base_buildtime": dblk.scalar("base_buildtime") or "",
                    "cost": cost,
                    "zone_slots": zone_slots,
                    "source": path.name,
                }
        self._districts = result
        self._save_disk_cache()
        return result

    def assess_event_risk(self, event_info: Dict[str, Any]) -> Dict[str, Any]:
        return assess_event_risk(event_info)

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
