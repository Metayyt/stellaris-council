"""Single Source of Truth projection layer for strict 1:1 UI / LLM / MCP parity.

Every player-facing surface (Web Console APIs, LLM ``EmpireStrategist`` prompt &
tools, and ``McpServer`` read/write tools) reads from the **exact same**
Fog-of-War masked ``GameState`` through the helpers here. That guarantees the
LLM sees the exact same clock, agendas, schedules, cooldowns, queues, situations,
first contacts, known systems, and empire intelligence as the human player.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .fog_of_war import apply_fog_of_war
from .galaxy import analyze_ai_empires, cardinal_direction, galaxy_summary, shortest_path_jumps
from .knowledge import (
    LocalGameKnowledge,
    evaluate_agenda_eligibility,
    evaluate_ascension_perk_eligibility,
    evaluate_decision_eligibility,
    evaluate_edict_eligibility,
    evaluate_tradition_tree_eligibility,
)
from .models import GameState

SPEED_LABELS = {
    0: "1x（最慢）",
    1: "2x（慢速）",
    2: "3x（正常）",
    3: "4x（快速）",
    4: "5x（最快）",
}


_AGENDA_COST_CONSTANTS: Dict[str, float] = {
    "@base_tradition_agenda_cost": 6000.0,
    "@base_council_agenda_cost": 7000.0,
    "@base_agenda_cost": 7000.0,
}


def compute_agenda_progress_metrics(
    raw_progress: float,
    agenda_cost_str: str = "",
    empire_size: float = 100.0,
) -> tuple[float, float, float]:
    """Return ``(progress_pct, progress_raw, estimated_cost)`` for a council agenda.

    Stellaris 4.x saves store ``council_agenda_progress`` as raw unity points
    (e.g. ``5948.3`` out of ``~7000``), whereas unit fixtures may already pass a
    0–100 percentage. Values ``<= 100.0`` are kept as percentages directly.
    """
    raw = float(raw_progress or 0.0)
    cost_str = str(agenda_cost_str or "").strip()
    base_cost = _AGENDA_COST_CONSTANTS.get(cost_str, 0.0)
    if base_cost <= 0.0:
        try:
            base_cost = float(cost_str)
        except ValueError:
            base_cost = 7000.0
    scale = 1.0 + max(0.0, float(empire_size or 100.0) - 100.0) * 0.002
    est_cost = round(base_cost * scale, 1)
    if raw <= 100.0:
        return (round(max(0.0, raw), 1), round(raw, 1), est_cost)
    pct = round(min(100.0, (raw / max(1.0, est_cost)) * 100.0), 1)
    return (pct, round(raw, 1), est_cost)


def _find_capital_system(state: GameState, empire_id: Optional[str] = None):
    eid = empire_id or state.player_id or ""
    emp = state.empires.get(eid)
    if emp and emp.capital_planet_id and emp.capital_planet_id in emp.planets:
        sid = emp.planets[emp.capital_planet_id].system_id
        if sid and sid in state.systems:
            return state.systems[sid]
    for s in state.systems.values():
        if s.owner_id == eid:
            return s
    return None


def project_clock(state: GameState, bridge_info: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    bi = bridge_info or {}
    spd = state.speed
    return {
        "date": state.date,
        "tick": state.tick,
        "paused": state.paused,
        "speed": spd,
        "speed_label": SPEED_LABELS.get(int(spd), f"{int(spd) + 1}x") if spd is not None else "未知",
        "connected": bool(bi.get("connected")),
        "mode": bi.get("mode", "disconnected"),
        "in_game": bool(bi.get("connected") and bi.get("mode") == "active"),
        "pid": bi.get("pid"),
    }


def project_schedule_and_agenda(
    state: GameState,
    empire_id: Optional[str] = None,
    knowledge: Optional[LocalGameKnowledge] = None,
    pending_actions: Optional[List[Dict[str, Any]]] = None,
    bridge_info: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Unified '议程与日程' view shared by Web UI, LLM tools, and MCP."""
    eid = empire_id or state.player_id or "0"
    emp = state.empires.get(eid)
    clock = project_clock(state, bridge_info)
    if emp is None:
        return {
            "empire_id": eid,
            "error": f"帝国 #{eid} 尚未建交或不在当前情报范围内",
            "clock": clock,
        }

    is_player = emp.id == state.player_id
    agenda_catalog = knowledge.agendas() if knowledge else {}
    tech_catalog = knowledge.technologies() if knowledge else {}
    pol_catalog = knowledge.policies() if knowledge else {}

    # Council agenda (owner-only)
    raw_ag = emp.council_agenda or {}
    ag_key = str(raw_ag.get("agenda") or "")
    ag_meta = agenda_catalog.get(ag_key, {})
    cooldowns_out = [
        {
            "key": k,
            "label": agenda_catalog.get(k, {}).get("label", k),
            "until_or_days": v,
        }
        for k, v in (raw_ag.get("cooldowns") or {}).items()
    ]
    ag_pct, ag_raw_pts, ag_est_cost = compute_agenda_progress_metrics(
        float(raw_ag.get("progress") or 0.0),
        str(ag_meta.get("agenda_cost") or ""),
        float((emp.metrics or {}).get("empire_size") or 100.0),
    )
    council_out = {
        "agenda": ag_key,
        "agenda_label": ag_meta.get("label", ag_key) if ag_key else "",
        "progress": ag_pct,
        "progress_raw": ag_raw_pts,
        "estimated_cost": ag_est_cost,
        "ready": bool(ag_key and ag_pct >= 100.0),
        "agenda_cost": ag_meta.get("agenda_cost", ""),
        "next_election": raw_ag.get("next_election") or "",
        "cooldowns": cooldowns_out,
        "positions": list(raw_ag.get("positions") or []),
    }

    # Active research (3 branches)
    research_out: List[Dict[str, Any]] = []
    for area in ("physics", "society", "engineering"):
        cur = (emp.current_research or {}).get(area)
        if not cur:
            continue
        tkey = str(cur.get("technology") or "")
        tmeta = tech_catalog.get(tkey, {})
        research_out.append(
            {
                "area": area,
                "technology": tkey,
                "label": tmeta.get("label", tkey),
                "progress": round(float(cur.get("progress") or 0.0), 1),
                "cost": tmeta.get("cost", ""),
            }
        )

    # Incoming diplomatic offers / proposals with timeout dates
    incoming_out: List[Dict[str, Any]] = []
    for item in emp.incoming_actions or []:
        actor_id = str(item.get("actor") or "")
        actor_name = (
            state.empires[actor_id].name
            if actor_id in state.empires
            else f"帝国 #{actor_id}" if actor_id else "未知"
        )
        incoming_out.append(
            {
                **item,
                "actor_name": actor_name,
            }
        )

    # Trade deal schedule (viewer's own deals only)
    trade_schedule: List[Dict[str, Any]] = []
    for td_id, td in sorted(state.trade_deals.items()):
        if eid not in (td.first_country, td.second_country):
            continue
        cp = td.counterparty_for(eid) or ""
        cp_name = state.empires[cp].name if cp in state.empires else f"帝国 #{cp}"
        trade_schedule.append(
            {
                "id": td_id,
                "counterparty_id": cp,
                "counterparty_name": cp_name,
                "date": td.date,
                "length_years": td.length,
                "outflow": td.outflow_for(eid),
                "inflow": td.inflow_for(eid),
            }
        )

    # Policy cooldowns
    policy_cd_out = [
        {
            "policy": pkey,
            "label": pol_catalog.get(pkey, {}).get("label", pkey),
            "last_changed": dt,
        }
        for pkey, dt in sorted((emp.policy_cooldowns or {}).items())
    ]

    # Eligible council agendas (excluding cooldowns and mismatched authorities)
    eligible_agendas: List[Dict[str, Any]] = []
    if is_player:
        for ag_k, ag_m in sorted(agenda_catalog.items()):
            ok_ag, _rs = evaluate_agenda_eligibility(ag_m, emp)
            if ok_ag:
                eligible_agendas.append(
                    {
                        "key": ag_k,
                        "label": ag_m.get("label", ag_k),
                        "agenda_cost": ag_m.get("agenda_cost", ""),
                    }
                )

    return {
        "empire_id": emp.id,
        "empire_name": emp.name,
        "is_player": is_player,
        "clock": clock,
        "council_agenda": council_out if is_player else {},
        "eligible_agendas": eligible_agendas,
        "situations": list(emp.situations) if is_player else [],
        "current_research": research_out if is_player else [],
        "incoming_actions": incoming_out if is_player else [],
        "build_queues": list(emp.build_queues) if is_player else [],
        "first_contacts": list(emp.first_contacts) if is_player else [],
        "focus_cards": list(emp.focus_cards) if is_player else [],
        "policy_cooldowns": policy_cd_out if is_player else [],
        "trade_deal_schedule": trade_schedule,
        "monthly_market_trades": list(emp.monthly_market_trades) if is_player else [],
        "visible_pois": list(emp.active_events[:25]) if is_player else [],
        "pending_actions": list(pending_actions or []),
    }


def project_map(state: GameState, strict_fog: bool = True) -> Dict[str, Any]:
    systems_out: List[Dict[str, Any]] = []
    edges_seen = set()
    edges: List[List[str]] = []
    owner_names: Dict[str, str] = {}
    cap_sys = _find_capital_system(state, state.player_id)
    for sid, s in state.systems.items():
        if s.owner_id and s.owner_id in state.empires:
            owner_names[s.owner_id] = state.empires[s.owner_id].name
        d_en, d_zh = cardinal_direction(s, cap_sys)
        systems_out.append(
            {
                "id": s.id,
                "name": s.name,
                "x": round(s.x, 2),
                "y": round(s.y, 2),
                "visibility": s.visibility,
                "star_class": s.star_class,
                "owner_id": s.owner_id,
                "is_chokepoint": s.is_chokepoint,
                "border_neighbors": list(s.border_neighbors),
                "bypasses": len(s.bypasses),
                "planets": len(s.planet_ids),
                "fleets": len(s.fleet_ids),
                "direction": d_en,
                "direction_zh": d_zh,
                "megastructures": [m.get("label") or m.get("type") for m in (s.megastructures or [])],
                "habitable_count": len(s.habitable_planets or []),
                "uncolonized_habitable_count": sum(1 for h in (s.habitable_planets or []) if not h.get("colonized")),
            }
        )
        for nb in s.hyperlanes:
            pair = (sid, nb) if sid < nb else (nb, sid)
            if pair not in edges_seen and nb in state.systems:
                edges_seen.add(pair)
                edges.append([pair[0], pair[1]])

    return {
        "player_id": state.player_id,
        "fog_of_war": strict_fog,
        "summary": galaxy_summary(state, state.player_id),
        "owners": owner_names,
        "systems": systems_out,
        "edges": edges,
    }


def project_system(state: GameState, sys_id: str) -> Dict[str, Any]:
    sys = state.systems.get(sys_id)
    if sys is None:
        return {"error": "该星系尚未探索或不在当前情报范围内"}
    planets = []
    for emp in state.empires.values():
        for pl in emp.planets.values():
            if pl.system_id == sys_id:
                planets.append(
                    {
                        "id": pl.id,
                        "name": pl.name,
                        "owner_id": pl.owner_id,
                        "owner_name": emp.name,
                        "designation": pl.designation,
                        "stability": round(pl.stability, 1) if pl.owner_id == state.player_id else None,
                        "num_pops": pl.num_pops if pl.num_pops > 0 else None,
                    }
                )
    cap_sys = _find_capital_system(state, state.player_id)
    d_en, d_zh = cardinal_direction(sys, cap_sys)
    return {
        "id": sys.id,
        "name": sys.name,
        "x": sys.x,
        "y": sys.y,
        "direction": d_en,
        "direction_zh": d_zh,
        "visibility": sys.visibility,
        "star_class": sys.star_class,
        "owner_id": sys.owner_id,
        "owner_name": (
            state.empires[sys.owner_id].name
            if (sys.owner_id and sys.owner_id in state.empires)
            else None
        ),
        "is_chokepoint": sys.is_chokepoint,
        "border_neighbors": list(sys.border_neighbors),
        "neighbors": [
            {"id": nid, "name": state.systems[nid].name}
            for nid in sys.hyperlanes
            if nid in state.systems
        ],
        "bypasses": list(sys.bypasses),
        "flags": list(sys.flags[:20]),
        "claims": [
            {
                **c,
                "owner_name": (
                    state.empires[str(c.get("owner") or "")].name
                    if str(c.get("owner") or "") in state.empires
                    else f"帝国 #{c.get('owner')}"
                ),
            }
            for c in (sys.claims or [])
        ],
        "megastructures": list(sys.megastructures or []),
        "habitable_planets": list(sys.habitable_planets or []),
        "colonies": planets,
    }


def project_empire(
    state: GameState,
    empire_id: Optional[str] = None,
    knowledge: Optional[LocalGameKnowledge] = None,
    audit_log: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    eid = empire_id or state.player_id or "0"
    emp = state.empires.get(eid)
    if emp is None:
        return {"error": f"帝国 #{eid} 尚未建交或不在当前情报范围内"}

    is_player = emp.id == state.player_id
    pol_catalog = knowledge.policies() if knowledge else {}
    edict_catalog = knowledge.edicts() if knowledge else {}
    tech_catalog = knowledge.technologies() if knowledge else {}
    tc_catalog = knowledge.tradition_categories() if knowledge else {}
    trad_catalog = knowledge.traditions() if knowledge else {}
    perk_catalog = knowledge.ascension_perks() if knowledge else {}
    relic_catalog = knowledge.relics() if knowledge else {}
    decision_catalog = knowledge.decisions() if knowledge else {}

    policies_ui = []
    for pkey, selected in sorted(emp.active_policies.items()):
        meta = pol_catalog.get(pkey, {})
        policies_ui.append(
            {
                "key": pkey,
                "label": meta.get("label", pkey),
                "selected": selected,
                "cooldown_date": (emp.policy_cooldowns or {}).get(pkey, ""),
                "options": meta.get("options", [{"key": selected, "label": selected}]),
            }
        )

    edicts_ui: List[Dict[str, Any]] = []
    locked_edicts_ui: List[Dict[str, Any]] = []
    active_edict_set = set(emp.edicts)
    for ekey in emp.edicts:
        meta = edict_catalog.get(ekey, {})
        edicts_ui.append(
            {
                "key": ekey,
                "label": meta.get("label", ekey),
                "active": True,
                "eligible": True,
                "blocked_reasons": [],
                "upkeep": meta.get("upkeep", {}),
                "modifiers": meta.get("modifiers", {}),
            }
        )
    if is_player:
        for ekey, meta in sorted(edict_catalog.items()):
            if ekey in active_edict_set:
                continue
            ok_ed, blocked = evaluate_edict_eligibility(meta, emp)
            row = {
                "key": ekey,
                "label": meta.get("label", ekey),
                "active": False,
                "eligible": ok_ed,
                "blocked_reasons": blocked,
                "upkeep": meta.get("upkeep", {}),
                "modifiers": meta.get("modifiers", {}),
            }
            if ok_ed:
                edicts_ui.append(row)
            else:
                locked_edicts_ui.append(row)

    current_research_list: List[Dict[str, Any]] = []
    if is_player:
        for area in ("physics", "society", "engineering"):
            cur = (emp.current_research or {}).get(area)
            if cur:
                tk = str(cur.get("technology") or "")
                tm = tech_catalog.get(tk, {})
                current_research_list.append(
                    {
                        "area": area,
                        "technology": tk,
                        "label": tm.get("label", tk),
                        "progress": round(float(cur.get("progress") or 0.0), 1),
                        "cost": tm.get("cost", ""),
                    }
                )

    tech_alts_ui: Dict[str, List[Dict[str, Any]]] = {}
    for area, keys in emp.tech_alternatives.items():
        tech_alts_ui[area] = [
            {
                "key": tk,
                "label": tech_catalog.get(tk, {}).get("label", tk),
                "cost": tech_catalog.get(tk, {}).get("cost", ""),
                "tier": tech_catalog.get(tk, {}).get("tier", ""),
            }
            for tk in keys
        ]

    # Unity Progression: Adopted Tradition Trees, Adoptable Trees, Ascension Perks, Relics, Leaders, Factions
    unity_progression: Dict[str, Any] = {}
    if is_player:
        owned_trads = set(emp.traditions)
        adopted_cat_keys = list(emp.tradition_categories)
        adopted_trees: List[Dict[str, Any]] = []
        finished_count = 0
        for ckey in adopted_cat_keys:
            cmeta = tc_catalog.get(ckey, {})
            tlist = list(cmeta.get("traditions") or [])
            adopt_key = str(cmeta.get("adoption_bonus") or "")
            finish_key = str(cmeta.get("finish_bonus") or "")
            picked = [tk for tk in tlist if tk in owned_trads]
            avail_next = [
                {
                    "key": tk,
                    "label": trad_catalog.get(tk, {}).get("label", tk),
                    "unlocks_agenda": trad_catalog.get(tk, {}).get("unlocks_agenda", ""),
                }
                for tk in tlist
                if tk not in owned_trads
            ]
            is_finished = bool(finish_key and finish_key in owned_trads) or (len(tlist) > 0 and len(picked) >= len(tlist))
            if is_finished:
                finished_count += 1
            adopted_trees.append(
                {
                    "key": ckey,
                    "label": cmeta.get("label", ckey),
                    "picked_count": len(picked),
                    "total_count": len(tlist),
                    "finished": is_finished,
                    "adoption_bonus": adopt_key,
                    "finish_bonus": finish_key,
                    "picked_traditions": [
                        {"key": tk, "label": trad_catalog.get(tk, {}).get("label", tk)}
                        for tk in picked
                    ],
                    "available_next_traditions": avail_next,
                }
            )

        adopted_set = set(adopted_cat_keys)
        available_new_trees: List[Dict[str, Any]] = []
        for ckey, cmeta in sorted(tc_catalog.items()):
            if ckey in adopted_set:
                continue
            ok_tr, _rs = evaluate_tradition_tree_eligibility(cmeta, emp)
            if ok_tr:
                available_new_trees.append(
                    {
                        "key": ckey,
                        "label": cmeta.get("label", ckey),
                        "adoption_bonus": cmeta.get("adoption_bonus", ""),
                    }
                )

        # Ascension perks (1 base unlocked slot per finished tree; cap display at 8)
        unlocked_slots = min(8, finished_count)
        active_perks = [
            {"key": pk, "label": perk_catalog.get(pk, {}).get("label", pk)}
            for pk in emp.ascension_perks
        ]
        eligible_perks: List[Dict[str, Any]] = []
        locked_perks: List[Dict[str, Any]] = []
        for pk, pmeta in sorted(perk_catalog.items()):
            if pk in emp.ascension_perks:
                continue
            ok_ap, rs_ap = evaluate_ascension_perk_eligibility(pmeta, emp)
            row = {"key": pk, "label": pmeta.get("label", pk), "eligible": ok_ap, "blocked_reasons": rs_ap}
            if ok_ap:
                eligible_perks.append(row)
            else:
                locked_perks.append(row)

        owned_relics = [
            {
                "key": rk,
                "label": relic_catalog.get(rk, {}).get("label", rk),
                "activation_duration": relic_catalog.get(rk, {}).get("activation_duration", ""),
            }
            for rk in emp.relics
        ]

        unity_progression = {
            "adopted_trees": adopted_trees,
            "available_new_trees": available_new_trees[:18],
            "ascension_perks": {
                "unlocked_slots": unlocked_slots,
                "used_count": len(active_perks),
                "open_slots": max(0, unlocked_slots - len(active_perks)),
                "active_perks": active_perks,
                "eligible_perks": eligible_perks[:24],
                "locked_perks_count": len(locked_perks),
            },
            "relics": owned_relics,
            "leaders": list(emp.leaders[:30]),
            "factions": list(emp.factions),
            "monthly_market_trades": list(emp.monthly_market_trades),
        }

    eligible_decisions: List[Dict[str, Any]] = []
    if is_player:
        for dkey, dmeta in sorted(decision_catalog.items()):
            ok_dec, _rs_dec = evaluate_decision_eligibility(dmeta, emp)
            if ok_dec:
                eligible_decisions.append(
                    {
                        "key": dkey,
                        "label": dmeta.get("label", dkey),
                        "cost": dict(dmeta.get("cost") or {}),
                    }
                )

    return {
        "id": emp.id,
        "name": emp.name,
        "is_player": is_player,
        "country_type": emp.country_type,
        "personality": emp.personality,
        "government": emp.government,
        "authority": emp.authority,
        "ethics": list(emp.ethics),
        "civics": list(emp.civics),
        "origin": emp.origin,
        "federation_id": emp.federation_id if is_player else None,
        "diplomatic_weight": emp.diplomatic_weight if is_player else None,
        "metrics": dict(emp.metrics),
        "notes": list(emp.notes),
        "stockpiles": dict(emp.stockpiles),
        "monthly_balance": dict(emp.monthly_balance or emp.resources),
        "policies": policies_ui,
        "edicts": edicts_ui,
        "locked_edicts": locked_edicts_ui[:60],
        "traditions": list(emp.traditions),
        "ascension_perks": list(emp.ascension_perks),
        "unity_progression": unity_progression,
        "current_research": dict(emp.current_research) if is_player else {},
        "current_research_list": current_research_list,
        "tech_alternatives": tech_alts_ui,
        "researched_tech_count": len(emp.researched_techs),
        "active_events": list(emp.active_events[:25]),
        "council_agenda": dict(emp.council_agenda) if is_player else {},
        "situations": list(emp.situations) if is_player else [],
        "monthly_market_trades": list(emp.monthly_market_trades) if is_player else [],
        "build_queues": list(emp.build_queues) if is_player else [],
        "starbases": list(emp.starbases[:40]) if is_player else [],
        "archaeological_sites": list(emp.archaeological_sites[:30]) if is_player else [],
        "astral_rifts": list(emp.astral_rifts[:30]) if is_player else [],
        "eligible_decisions": eligible_decisions[:40] if is_player else [],
        "fleets": [
            {
                "id": f.id,
                "name": f.name,
                "system_id": f.system_id,
                "ship_count": f.ship_count,
                "military_power": round(f.military_power, 1) if (is_player or "military_power" in emp.metrics) else None,
                "is_civilian": f.is_civilian,
                "stance": f.stance,
            }
            for f in list(emp.fleets.values())[:40]
        ],
        "planets": [
            {
                "id": pl.id,
                "name": pl.name,
                "colony_id": pl.colony_id,
                "system_id": pl.system_id,
                "designation": pl.designation,
                "planet_class": pl.planet_class,
                "size": pl.size,
                "ascension_tier": pl.ascension_tier,
                "stability": round(pl.stability, 1) if is_player else None,
                "crime": round(pl.crime, 1) if is_player else None,
                "free_amenities": round(pl.free_amenities, 1) if is_player else None,
                "free_housing": pl.free_housing if is_player else None,
                "total_housing": pl.total_housing if is_player else None,
                "num_pops": pl.num_pops if pl.num_pops > 0 else None,
                "districts": dict(pl.districts),
                "buildings": list(pl.buildings),
                "produces": dict(pl.produces),
                "upkeep": dict(pl.upkeep),
                "build_queue_summary": list(pl.build_queue_summary) if is_player else [],
                "automated_development": pl.automated_development,
            }
            for pl in emp.planets.values()
        ],
        "recent_audit": list((audit_log or [])[-25:]),
    }


def project_ai_empires(raw_state: GameState, strict_fog: bool = True) -> List[Dict[str, Any]]:
    return analyze_ai_empires(raw_state, raw_state.player_id, strict_fog=strict_fog)


def project_galactic_community(
    state: GameState,
    empire_id: Optional[str] = None,
    knowledge: Optional[LocalGameKnowledge] = None,
) -> Dict[str, Any]:
    """Fog-safe Galactic Community overview shared by Web UI, LLM, and MCP."""
    eid = empire_id or state.player_id or "0"
    gc = state.galactic_community or {}
    res_catalog = knowledge.resolutions() if knowledge else {}

    def _emp_name(cid: str) -> str:
        return state.empires[cid].name if cid in state.empires else f"帝国 #{cid}"

    members = [
        {"id": str(m), "name": _emp_name(str(m))}
        for m in (gc.get("members") or [])
        if str(m) in state.empires
    ]
    council = [
        {"id": str(m), "name": _emp_name(str(m))}
        for m in (gc.get("council") or [])
        if str(m) in state.empires
    ]
    passed = [
        {
            "key": str(rk),
            "label": res_catalog.get(str(rk), {}).get("label", str(rk)),
        }
        for rk in (gc.get("passed_resolutions") or [])
    ]
    proposed = []
    for pr in gc.get("proposed_resolutions") or []:
        rk = str(pr.get("type") or "")
        prop_id = str(pr.get("proposer") or "")
        proposed.append(
            {
                "key": rk,
                "label": res_catalog.get(rk, {}).get("label", rk),
                "proposer": prop_id if prop_id in state.empires else "",
                "proposer_name": _emp_name(prop_id) if prop_id in state.empires else "",
                "supporters": [str(x) for x in (pr.get("supporters") or []) if str(x) in state.empires],
                "opposers": [str(x) for x in (pr.get("opposers") or []) if str(x) in state.empires],
            }
        )
    sf_raw = gc.get("senate_floor") or {}
    senate_floor: Dict[str, Any] = {}
    if sf_raw and sf_raw.get("type"):
        sfk = str(sf_raw.get("type") or "")
        sf_prop = str(sf_raw.get("proposer") or "")
        senate_floor = {
            "key": sfk,
            "label": res_catalog.get(sfk, {}).get("label", sfk),
            "days_left": int(sf_raw.get("days_left") or 0),
            "proposer": sf_prop if sf_prop in state.empires else "",
            "proposer_name": _emp_name(sf_prop) if sf_prop in state.empires else "",
            "supporters": [str(x) for x in (sf_raw.get("supporters") or []) if str(x) in state.empires],
            "opposers": [str(x) for x in (sf_raw.get("opposers") or []) if str(x) in state.empires],
        }
    custodian = str(gc.get("custodian") or "")
    emperor = str(gc.get("emperor") or "")
    is_member = any(m["id"] == eid for m in members)
    sample_resolutions = [
        {"key": k, "label": m.get("label", k), "cost": dict(m.get("cost") or {})}
        for k, m in sorted(res_catalog.items())[:40]
    ]
    return {
        "empire_id": eid,
        "formed": bool(gc.get("formed")),
        "is_member": is_member,
        "election_days": int(gc.get("election") or 0),
        "could_end_senate_session": bool(gc.get("could_end_senate_session")),
        "custodian": custodian if custodian in state.empires else "",
        "custodian_name": _emp_name(custodian) if custodian in state.empires else "",
        "emperor": emperor if emperor in state.empires else "",
        "emperor_name": _emp_name(emperor) if emperor in state.empires else "",
        "members": members,
        "council": council,
        "passed_resolutions": passed,
        "proposed_resolutions": proposed,
        "senate_floor": senate_floor,
        "emergency_fund": dict(gc.get("emergency_fund") or {}),
        "available_resolutions": sample_resolutions,
    }


def project_diplomacy_and_federations(
    state: GameState,
    empire_id: Optional[str] = None,
    knowledge: Optional[LocalGameKnowledge] = None,
) -> Dict[str, Any]:
    """Fog-safe federations, vassal/overlord agreements, and incoming offers."""
    eid = empire_id or state.player_id or "0"
    emp = state.empires.get(eid)

    def _emp_name(cid: str) -> str:
        return state.empires[cid].name if cid in state.empires else f"帝国 #{cid}"

    federations_out: List[Dict[str, Any]] = []
    for fid, fed in sorted((state.federations or {}).items()):
        members = [
            {"id": str(m), "name": _emp_name(str(m))}
            for m in (fed.get("members") or [])
            if str(m) in state.empires
        ]
        associates = [
            {"id": str(m), "name": _emp_name(str(m))}
            for m in (fed.get("associates") or [])
            if str(m) in state.empires
        ]
        if not members and not associates:
            continue
        leader = str(fed.get("leader") or "")
        federations_out.append(
            {
                "id": fid,
                "name": fed.get("name") or fid,
                "type": fed.get("type") or "",
                "level": int(fed.get("level") or 1),
                "is_member": any(m["id"] == eid for m in members),
                "leader": leader if leader in state.empires else "",
                "leader_name": _emp_name(leader) if leader in state.empires else "",
                "cohesion": fed.get("cohesion"),
                "experience": fed.get("experience"),
                "members": members,
                "associates": associates,
                "laws": dict(fed.get("laws") or {}),
                "perks": list(fed.get("perks") or []),
                "succession_type": fed.get("succession_type") or "",
                "succession_term": fed.get("succession_term") or "",
            }
        )

    agreements_out: List[Dict[str, Any]] = []
    for ag in state.agreements or []:
        owner = str(ag.get("owner") or "")
        target = str(ag.get("target") or "")
        if owner != eid and target != eid:
            continue
        agreements_out.append(
            {
                **ag,
                "owner_name": _emp_name(owner) if owner else "",
                "target_name": _emp_name(target) if target else "",
                "role": "overlord" if owner == eid else "subject",
            }
        )

    incoming_out: List[Dict[str, Any]] = []
    if emp is not None and emp.id == state.player_id:
        for item in emp.incoming_actions or []:
            actor_id = str(item.get("actor") or "")
            incoming_out.append(
                {
                    **item,
                    "actor_name": _emp_name(actor_id) if actor_id else "未知",
                }
            )

    rivals_out = []
    if emp is not None:
        for rid in emp.rivals:
            if rid in state.empires:
                rivals_out.append({"id": rid, "name": _emp_name(rid)})

    trade_deals_out: List[Dict[str, Any]] = []
    for td_id, td in sorted(state.trade_deals.items()):
        if eid not in (td.first_country, td.second_country):
            continue
        cp = td.counterparty_for(eid) or ""
        trade_deals_out.append(
            {
                "id": td_id,
                "counterparty_id": cp,
                "counterparty_name": _emp_name(cp),
                "date": td.date,
                "length_years": td.length,
                "outflow": td.outflow_for(eid),
                "inflow": td.inflow_for(eid),
            }
        )

    return {
        "empire_id": eid,
        "empire_name": emp.name if emp else _emp_name(eid),
        "federation_id": emp.federation_id if emp else None,
        "federations": federations_out,
        "agreements": agreements_out,
        "incoming_actions": incoming_out,
        "rivals": rivals_out,
        "trade_deals": trade_deals_out,
    }


def project_fleets_and_wars(
    state: GameState,
    empire_id: Optional[str] = None,
    knowledge: Optional[LocalGameKnowledge] = None,
) -> Dict[str, Any]:
    """Fog-safe fleets, templates, starbases, active wars, and claims."""
    eid = empire_id or state.player_id or "0"
    emp = state.empires.get(eid)
    is_player = emp is not None and emp.id == state.player_id
    wg_catalog = knowledge.war_goals() if knowledge else {}

    def _sys_name(sid: Optional[str]) -> str:
        if not sid:
            return ""
        return state.systems[sid].name if sid in state.systems else ""

    def _emp_name(cid: str) -> str:
        return state.empires[cid].name if cid in state.empires else f"帝国 #{cid}"

    fleets_out: List[Dict[str, Any]] = []
    if emp is not None:
        for f in emp.fleets.values():
            fleets_out.append(
                {
                    "id": f.id,
                    "name": f.name,
                    "system_id": f.system_id,
                    "system_name": _sys_name(f.system_id),
                    "ship_count": f.ship_count,
                    "military_power": round(f.military_power, 1),
                    "is_civilian": f.is_civilian,
                    "stance": f.stance,
                    "ground_support_stance": f.ground_support_stance,
                    "ship_class": f.ship_class,
                }
            )
    fleets_out.sort(key=lambda x: (x["is_civilian"], -x["military_power"]))

    starbases_out = list(emp.starbases[:60]) if (emp is not None and is_player) else []
    templates_out = list(emp.fleet_templates[:40]) if (emp is not None and is_player) else []

    wars_out: List[Dict[str, Any]] = []
    for w in state.wars or []:
        attackers = [
            {"id": str(c), "name": _emp_name(str(c))}
            for c in (w.get("attackers") or [])
            if str(c) in state.empires
        ]
        defenders = [
            {"id": str(c), "name": _emp_name(str(c))}
            for c in (w.get("defenders") or [])
            if str(c) in state.empires
        ]
        wars_out.append(
            {
                "id": str(w.get("id") or ""),
                "name": str(w.get("name") or ""),
                "start_date": str(w.get("start_date") or ""),
                "attacker_war_exhaustion": round(float(w.get("attacker_war_exhaustion") or 0.0), 3),
                "defender_war_exhaustion": round(float(w.get("defender_war_exhaustion") or 0.0), 3),
                "attackers": attackers,
                "defenders": defenders,
                "involving_player": any(a["id"] == eid for a in attackers) or any(d["id"] == eid for d in defenders),
            }
        )

    claims_out: List[Dict[str, Any]] = []
    for s in state.systems.values():
        for cl in s.claims or []:
            owner_cl = str(cl.get("owner") or "")
            if owner_cl == eid or (s.owner_id == eid and owner_cl in state.empires):
                claims_out.append(
                    {
                        "system_id": s.id,
                        "system_name": s.name,
                        "system_owner_id": s.owner_id,
                        "system_owner_name": _emp_name(s.owner_id) if s.owner_id else "",
                        "claimant_id": owner_cl,
                        "claimant_name": _emp_name(owner_cl),
                        "claims": int(cl.get("claims") or 1),
                        "date": str(cl.get("date") or ""),
                        "direction": "outgoing" if owner_cl == eid else "incoming",
                    }
                )

    war_goals_sample = [
        {"key": k, "label": m.get("label", k), "casus_belli": m.get("casus_belli", "")}
        for k, m in sorted(wg_catalog.items())[:30]
    ]

    return {
        "empire_id": eid,
        "empire_name": emp.name if emp else _emp_name(eid),
        "fleet_size": emp.metrics.get("fleet_size", 0.0) if emp else 0.0,
        "used_naval_capacity": emp.metrics.get("used_naval_capacity", 0.0) if emp else 0.0,
        "starbase_capacity": emp.starbase_capacity if emp else 0,
        "starbase_capacity_used": emp.starbase_capacity_used if emp else 0,
        "fleets": fleets_out[:60],
        "fleet_templates": templates_out,
        "starbases": starbases_out,
        "wars": wars_out,
        "claims": claims_out,
        "casus_belli": list(emp.casus_belli[:20]) if (emp is not None and is_player) else [],
        "war_goals": war_goals_sample,
    }


_DIR_ALIASES: Dict[str, str] = {
    "north": "north", "n": "north", "北": "north", "北方": "north", "北边": "north",
    "south": "south", "s": "south", "南": "south", "南方": "south", "南边": "south",
    "east": "east", "e": "east", "东": "east", "东方": "east", "东边": "east",
    "west": "west", "w": "west", "西": "west", "西方": "west", "西边": "west",
    "northeast": "northeast", "ne": "northeast", "东北": "northeast",
    "northwest": "northwest", "nw": "northwest", "西北": "northwest",
    "southeast": "southeast", "se": "southeast", "东南": "southeast",
    "southwest": "southwest", "sw": "southwest", "西南": "southwest",
    "center": "center", "核心": "center", "中部": "center",
}


def search_known_systems(
    state: GameState,
    query: str = "",
    owner_id: Optional[str] = None,
    chokepoints_only: bool = False,
    direction: Optional[str] = None,
    has_megastructure: bool = False,
    habitable_only: bool = False,
    uncolonized_only: bool = False,
    near_system_id: Optional[str] = None,
    max_jumps: int = 3,
    limit: int = 25,
) -> List[Dict[str, Any]]:
    q = (query or "").strip().lower()
    want_dir = _DIR_ALIASES.get((direction or "").strip().lower(), "") if direction else ""
    cap_sys = _find_capital_system(state, state.player_id)
    near_sid = str(near_system_id).strip() if near_system_id else ""
    hits: List[Dict[str, Any]] = []
    for s in state.systems.values():
        if owner_id and s.owner_id != owner_id:
            continue
        if chokepoints_only and not s.is_chokepoint:
            continue
        d_en, d_zh = cardinal_direction(s, cap_sys)
        if want_dir and want_dir not in d_en and d_en != want_dir:
            continue
        megas = list(s.megastructures or [])
        habs = list(s.habitable_planets or [])
        if has_megastructure and not megas and not any("ringworld" in str(h.get("planet_class") or "") for h in habs):
            continue
        if habitable_only and not habs:
            continue
        if uncolonized_only and not any(not h.get("colonized") for h in habs):
            continue
        if q:
            hay = " ".join(
                [
                    s.name,
                    s.id,
                    s.star_class or "",
                    *(str(m.get("type") or "") + " " + str(m.get("label") or "") for m in megas),
                    *(str(h.get("name") or "") + " " + str(h.get("planet_class_label") or "") for h in habs),
                ]
            ).lower()
            if q not in hay:
                continue
        jumps_near: Optional[int] = None
        if near_sid and near_sid in state.systems:
            jumps_near = shortest_path_jumps(state.systems, {near_sid}, {s.id}, max_depth=max(1, int(max_jumps)))
            if jumps_near is None:
                continue
        jumps_cap = (
            shortest_path_jumps(state.systems, {cap_sys.id}, {s.id}, max_depth=20)
            if cap_sys is not None
            else None
        )
        hits.append(
            {
                "id": s.id,
                "name": s.name,
                "visibility": s.visibility,
                "owner_id": s.owner_id,
                "owner_name": (
                    state.empires[s.owner_id].name
                    if (s.owner_id and s.owner_id in state.empires)
                    else None
                ),
                "star_class": s.star_class,
                "is_chokepoint": s.is_chokepoint,
                "direction": d_en,
                "direction_zh": d_zh,
                "jumps_from_capital": jumps_cap,
                "jumps_from_target": jumps_near,
                "hyperlanes": len(s.hyperlanes),
                "colonies": len(s.planet_ids),
                "megastructures": megas,
                "habitable_planets": habs,
            }
        )
    hits.sort(key=lambda r: (
        r["jumps_from_target"] if r["jumps_from_target"] is not None else 999,
        r["jumps_from_capital"] if r["jumps_from_capital"] is not None else 999,
        r["name"],
    ))
    return hits[: max(1, int(limit))]


def get_masked_state(raw_state: GameState, strict_fog: bool = True) -> GameState:
    return apply_fog_of_war(raw_state, raw_state.player_id) if strict_fog else raw_state
