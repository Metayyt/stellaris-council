"""Cached, Fog-of-War-safe Layer-1 Strategic Briefing pre-injected into LLM prompts.

Inspired by MIT-licensed patterns in ``gitmaan/stellaris-companion``
(``briefing_reuse.py`` / ``model_briefing.py``) and strategy-game agent
harnesses (Voyager / FLE): front-load a compact, structured, player-visible
empire & spatial dossier (~1,200–1,800 tokens) into the system prompt so the
LLM answers strategic discussion questions immediately in **0–1 tool calls**
instead of burning its entire tool budget hunting basic state or star systems.

Zero third-party dependencies. Strictly respects ``apply_fog_of_war``.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

from .economy_guard import EconomyAndTradeGuard
from .galaxy import analyze_ai_empires, cardinal_direction, galaxy_summary, shortest_path_jumps
from .knowledge import LocalGameKnowledge
from .models import GameState
from .projection import (
    _find_capital_system,
    compute_agenda_progress_metrics,
    project_clock,
    project_diplomacy_and_federations,
    project_fleets_and_wars,
    project_galactic_community,
)

_BRIEFING_CACHE: "OrderedDict[Tuple[Any, ...], Dict[str, Any]]" = OrderedDict()
_MAX_CACHE = 8


def clear_briefing_cache() -> None:
    _BRIEFING_CACHE.clear()


def _estimate_tokens(text: str) -> int:
    """Rough cross-script token estimate (CJK ~1 char/tok, ASCII ~4 chars/tok)."""
    cjk = sum(1 for ch in text if "\u4e00" <= ch <= "\u9fff")
    other = len(text) - cjk
    return max(1, cjk + other // 4)


def _fmt_num(val: Any) -> str:
    try:
        v = float(val or 0.0)
        return f"{v:+.1f}" if v != int(v) else f"{int(v):+d}"
    except Exception:
        return str(val)


def build_strategic_briefing(
    raw_state: GameState,
    masked_state: GameState,
    empire_id: Optional[str] = None,
    *,
    knowledge: Optional[LocalGameKnowledge] = None,
    guard: Optional[EconomyAndTradeGuard] = None,
    bridge_info: Optional[Dict[str, Any]] = None,
    journal: Any = None,
    lang: str = "zh-CN",
    session_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """Compile (or reuse cached) Layer-1 Strategic Briefing for ``empire_id``."""
    eid = str(empire_id or masked_state.player_id or "0")
    clock = project_clock(masked_state, bridge_info)
    eff_mode = session_mode or ("live_command" if clock["in_game"] else "review")

    emp = masked_state.empires.get(eid)
    # Lightweight LRU cache fingerprint (reused across consecutive discussion turns!)
    fp: Tuple[Any, ...] = (
        masked_state.date,
        masked_state.tick,
        eid,
        len(masked_state.systems),
        len(masked_state.empires),
        len(masked_state.trade_deals),
        len(emp.planets) if emp else 0,
        len(emp.researched_techs) if emp else 0,
        len(emp.traditions) if emp else 0,
        str((emp.council_agenda or {}).get("agenda") or "") if emp else "",
        round(float((emp.council_agenda or {}).get("progress") or 0.0), 1) if emp else 0.0,
        lang,
        eff_mode,
        bool(clock["in_game"]),
        bool(clock["paused"]),
        clock["speed"],
    )
    cached = _BRIEFING_CACHE.get(fp)
    if cached is not None:
        _BRIEFING_CACHE.move_to_end(fp)
        return cached

    is_en = lang.startswith("en")
    if emp is None:
        res = {
            "fingerprint": "|".join(str(x) for x in fp),
            "session_mode": eff_mode,
            "text": "No empire snapshot loaded yet." if is_en else "当前尚未加载到帝国快照。",
            "sections": {},
            "token_estimate": 12,
        }
        return res

    cap_sys = _find_capital_system(masked_state, eid)
    owner_name = lambda oid: masked_state.empires[oid].name if (oid and oid in masked_state.empires) else (oid or ("Unclaimed" if is_en else "无主"))

    # 1. Mode & Empire Identity
    mode_label = (
        ("LIVE COMMAND MODE (game running)" if eff_mode == "live_command" else "REVIEW / DISCUSSION MODE (game not running — analyze & advise directly, do not mutate game state)")
        if is_en
        else ("实时指挥模式（游戏运行中，可执行玩家合法原生指令）" if eff_mode == "live_command" else "离线复盘与战略讨论模式（游戏未启动；请直接基于本简报深入分析，不要调用变更工具）")
    )
    s_identity = (
        f"## 1. Session & Empire Identity\n"
        f"- Mode: {mode_label}\n"
        f"- Date: {clock['date']} (tick {clock['tick']}) | Clock: {'Paused' if clock['paused'] else clock['speed_label']} | Bridge: {'active' if clock['in_game'] else 'offline/save'}\n"
        f"- Empire: [{eid}] {emp.name} | Origin: {emp.origin or '-'} | Auth: {emp.authority or '-'} | Ethics: {', '.join(emp.ethics) or '-'} | Civics: {', '.join(emp.civics) or '-'}\n"
        f"- Size: {int((emp.metrics or {}).get('empire_size') or 0)} | Pops: {int((emp.metrics or {}).get('num_sapient_pops') or 0)} | Naval: {int((emp.metrics or {}).get('used_naval_capacity') or 0)}/{int((emp.metrics or {}).get('fleet_size') or 0)} | Starbases: {emp.starbase_capacity_used}/{emp.starbase_capacity}\n"
    )

    # 2. Economy, Market & Trade Safety
    safety = guard.report(masked_state, eid) if guard is not None else {"deals": [], "alerts": []}
    key_res = ("energy", "minerals", "food", "consumer_goods", "alloys", "trade", "unity", "influence", "volatile_motes", "exotic_gases", "rare_crystals")
    econ_items = []
    for rk in key_res:
        st_v = emp.stockpiles.get(rk)
        bal_v = emp.monthly_balance.get(rk)
        if st_v is None and bal_v is None:
            continue
        econ_items.append(f"{rk}: {int(st_v or 0)} ({_fmt_num(bal_v)}/m)")
    alert_lines = [f"  - [{a.get('severity', 'warn')}] {a.get('message')}" for a in (safety.get("alerts") or [])[:6]]
    deal_lines = [
        f"  - deal#{d.get('id')} vs {owner_name(str(d.get('counterparty') or ''))}: out={d.get('monthly_outflow') or {}} in={d.get('monthly_inflow') or {}}"
        for d in (safety.get("deals") or [])[:8]
    ]
    market_lines = [
        f"{m.get('trade_type')} {m.get('amount')} {m.get('resource')}"
        for m in (emp.monthly_market_trades or [])[:6]
    ]
    s_econ = (
        f"## 2. Economy & Trade Safety\n"
        f"- Resources: {' | '.join(econ_items) or 'N/A'}\n"
        f"- Active trade deals: {len(safety.get('deals') or [])} | Alerts: {len(safety.get('alerts') or [])}\n"
        + (("\n".join(alert_lines) + "\n") if alert_lines else "")
        + (("\n".join(deal_lines) + "\n") if deal_lines else "")
        + (f"- Monthly market orders: {'; '.join(market_lines)}\n" if market_lines else "")
    )

    # 3. Colonies, Research, Agenda, Unity & Situations
    col_lines: List[str] = []
    for pl in sorted(emp.planets.values(), key=lambda x: (-x.num_pops, x.name))[:16]:
        psys = masked_state.systems.get(pl.system_id or "")
        _, d_zh = cardinal_direction(psys, cap_sys) if psys else ("center", "核心")
        col_lines.append(
            f"  - {pl.name} (id={pl.id}, sys={psys.name if psys else '-'}[{d_zh}], {pl.planet_class}, sz={pl.size}, "
            f"desig={pl.designation}, pops={pl.num_pops}, stab={round(pl.stability, 0)}, free_h={pl.free_housing}, tier={pl.ascension_tier})"
        )
    tech_catalog = knowledge.technologies() if knowledge else {}
    res_lines = []
    for area in ("physics", "society", "engineering"):
        cur = (emp.current_research or {}).get(area) or {}
        tk = str(cur.get("technology") or "")
        lbl = tech_catalog.get(tk, {}).get("label", tk) if tk else ("IDLE" if is_en else "空闲")
        alts = len((emp.tech_alternatives or {}).get(area) or [])
        res_lines.append(f"{area}={lbl} ({round(float(cur.get('progress') or 0), 0)}, alts={alts})")

    ag = emp.council_agenda or {}
    ag_key = str(ag.get("agenda") or "")
    ag_meta = (knowledge.agendas().get(ag_key, {}) if (knowledge and ag_key) else {})
    ag_pct, ag_raw, ag_cost = compute_agenda_progress_metrics(
        float(ag.get("progress") or 0.0),
        str(ag_meta.get("agenda_cost") or ""),
        float((emp.metrics or {}).get("empire_size") or 100.0),
    )
    ag_label = ag_meta.get("label", ag_key) if ag_key else ("None" if is_en else "无")
    sit_lines = [f"{s.get('label') or s.get('type')} ({s.get('progress')}%)" for s in (emp.situations or [])[:5]]
    inc_lines = [f"{ia.get('action_type')} from {owner_name(str(ia.get('actor') or ''))}" for ia in (emp.incoming_actions or [])[:5]]
    s_gov = (
        f"## 3. Colonies, Research, Agenda & Unity\n"
        f"- Colonies ({len(emp.planets)}):\n"
        + ("\n".join(col_lines) + "\n" if col_lines else "  - (none)\n")
        + f"- Research: {' | '.join(res_lines)}\n"
        + f"- Council Agenda: {ag_label} — {ag_pct}% (raw {ag_raw}/{ag_cost}, ready={'YES' if ag_pct >= 100.0 else 'NO'})\n"
        + f"- Traditions: {', '.join(emp.tradition_categories) or '-'} ({len(emp.traditions)} picks) | Perks: {', '.join(emp.ascension_perks) or '-'} | Relics: {', '.join(emp.relics) or '-'}\n"
        + f"- Active policies: {len(emp.active_policies)} | Active edicts: {', '.join(emp.edicts) or '-'}\n"
        + (f"- Situations: {'; '.join(sit_lines)}\n" if sit_lines else "")
        + (f"- Incoming diplo offers: {'; '.join(inc_lines)}\n" if inc_lines else "")
    )

    # 4. Known Galaxy Spatial & Strategic Index (Ringworlds / Megastructures / Habitable Worlds!)
    gsum = galaxy_summary(masked_state, eid)
    cap_label = f"{cap_sys.name} (id={cap_sys.id})" if cap_sys else "-"
    mega_rows: List[Tuple[int, str]] = []
    hab_rows: List[Tuple[int, int, str]] = []
    for s in masked_state.systems.values():
        if s.visibility != "full":
            continue
        d_en, d_zh = cardinal_direction(s, cap_sys)
        jumps = (
            shortest_path_jumps(masked_state.systems, {cap_sys.id}, {s.id}, max_depth=18)
            if cap_sys is not None
            else None
        )
        j_sort = jumps if jumps is not None else 99
        j_str = f"{jumps}j" if jumps is not None else "?j"
        megas = list(s.megastructures or [])
        habs = list(s.habitable_planets or [])
        has_rw = any("ringworld" in str(h.get("planet_class") or "") for h in habs)
        if megas or has_rw:
            m_desc = ", ".join(sorted({str(m.get("label") or m.get("type")) for m in megas})) or "ringworld_segment"
            # Gather nearby uncolonized habitable planets within 2 jumps!
            near_habs: List[str] = []
            visited_near = {s.id}
            frontier = [(s.id, 0)]
            while frontier:
                cur_id, dist = frontier.pop(0)
                cur_s = masked_state.systems.get(cur_id)
                if cur_s is None:
                    continue
                for h in cur_s.habitable_planets or []:
                    if not h.get("colonized"):
                        near_habs.append(f"{h.get('name')}({h.get('planet_class_label') or h.get('planet_class')},sz={h.get('size')},{cur_s.name}/{dist}j)")
                if dist < 2:
                    for nb in cur_s.hyperlanes:
                        if nb not in visited_near and nb in masked_state.systems and masked_state.systems[nb].visibility == "full":
                            visited_near.add(nb)
                            frontier.append((nb, dist + 1))
            near_txt = f" | nearby uncolonized(<=2j): {', '.join(near_habs[:4])}" if near_habs else ""
            mega_rows.append(
                (j_sort, f"  - {s.name} (id={s.id}, dir={d_zh}/{d_en}, {j_str}, owner={owner_name(s.owner_id)}): {m_desc}{near_txt}")
            )

        for h in habs:
            if not h.get("colonized"):
                score = 0
                pc = str(h.get("planet_class") or "")
                if any(k in pc for k in ("gaia", "ringworld", "relic", "city")):
                    score = -20
                hab_rows.append(
                    (
                        score,
                        j_sort,
                        f"  - {h.get('name')} ({h.get('planet_class_label') or pc}, sz={h.get('size')}) @ {s.name} (id={s.id}, dir={d_zh}/{d_en}, {j_str}, sys_owner={owner_name(s.owner_id)})",
                    )
                )

    mega_rows.sort(key=lambda x: x[0])
    hab_rows.sort(key=lambda x: (x[0], x[1]))
    choke_lines = [
        f"{c['name']}(id={c['id']},nb={','.join(owner_name(n) for n in (c.get('border_neighbors') or []))})"
        for c in (gsum.get("empire_chokepoints") or [])[:10]
    ]
    s_spatial = (
        f"## 4. Known Galaxy Spatial & Strategic Index\n"
        f"- Capital: {cap_label} | Known systems: {gsum['total_systems']} (owned: {gsum['owned_systems']}) | Orientation matches player screen (North=up, South=down, East=right, West=left)\n"
        f"- Megastructures & Ringworlds in visited space ({len(mega_rows)}):\n"
        + ("\n".join(r[1] for r in mega_rows[:14]) + "\n" if mega_rows else "  - (none visible)\n")
        + f"- Closest/Notable uncolonized habitable worlds ({len(hab_rows)} total, top 18):\n"
        + ("\n".join(r[2] for r in hab_rows[:18]) + "\n" if hab_rows else "  - (none visible)\n")
        + (f"- Border chokepoints: {', '.join(choke_lines)}\n" if choke_lines else "")
    )

    # 5. Contacted Empires, Diplomacy, Military & Recent Deltas
    ais = analyze_ai_empires(raw_state, raw_state.player_id, strict_fog=True)[:10]
    ai_lines = []
    for a in ais:
        pwr = f"mil={a['military_power']}" if a["military_power"] is not None else f"rel_mil={a['relative_military']}"
        ai_lines.append(
            f"  - [{a['id']}] {a['name']} ({a['behavior']}, intel={a['intel']}, {pwr}, jumps={a['border_jumps']}, threat={a['threat_score']}, op={a['opinion']})"
        )
    gc = project_galactic_community(masked_state, eid, knowledge=knowledge)
    dip = project_diplomacy_and_federations(masked_state, eid, knowledge=knowledge)
    fw = project_fleets_and_wars(masked_state, eid, knowledge=knowledge)
    delta_lines = []
    if journal is not None and hasattr(journal, "recent_deltas"):
        try:
            cid = f"{raw_state.player_id or eid}:{emp.name}"
            for d in journal.recent_deltas(cid, limit=6):
                delta_lines.append(f"  - [{d.get('date')}] {d.get('kind')}: {d.get('summary')}")
        except Exception:
            pass

    s_diplo = (
        f"## 5. Contacted Empires, Military & Recent Changes\n"
        f"- Contacted AI empires (top {len(ai_lines)}, Fog-masked):\n"
        + ("\n".join(ai_lines) + "\n" if ai_lines else "  - (none contacted)\n")
        + f"- GalCom formed={gc.get('formed')} member={gc.get('is_member')} | Federations={len(dip.get('federations') or [])} | Agreements={len(dip.get('agreements') or [])}\n"
        + f"- Fleets={len(fw.get('fleets') or [])} | Starbases={len(fw.get('starbases') or [])} | Active wars={len(fw.get('wars') or [])} | Claims={len(fw.get('claims') or [])}\n"
        + (f"- Recent campaign deltas:\n" + "\n".join(delta_lines) + "\n" if delta_lines else "")
    )

    text = "\n".join([s_identity, s_econ, s_gov, s_spatial, s_diplo]).strip()
    result = {
        "fingerprint": "|".join(str(x) for x in fp),
        "session_mode": eff_mode,
        "text": text,
        "sections": {
            "identity": s_identity,
            "economy": s_econ,
            "governance": s_gov,
            "spatial": s_spatial,
            "diplomacy_military": s_diplo,
        },
        "token_estimate": _estimate_tokens(text),
        "counts": {
            "megastructure_systems": len(mega_rows),
            "uncolonized_habitable": len(hab_rows),
            "colonies": len(emp.planets),
            "contacted_ai": len(ais),
            "agenda_pct": ag_pct,
        },
    }
    _BRIEFING_CACHE[fp] = result
    while len(_BRIEFING_CACHE) > _MAX_CACHE:
        _BRIEFING_CACHE.popitem(last=False)
    return result
