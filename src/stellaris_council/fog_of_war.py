"""Strict Fog-of-War & Intel anti-cheat filter for Stellaris Council.

Save files contain the entire galaxy, uncontacted empires, exact AI stockpiles,
and hidden engine timers. Passing raw save snapshots to the UI, LLM, or external
MCP agents lets the AI "cheat" with information a human player cannot see.

``apply_fog_of_war(state, viewer_id)`` projects the raw ``GameState`` down to
exactly what ``viewer_id`` legally knows in-game:
  - Unexplored deep-space systems outside ``visited_objects | hyperlane_systems``
    are completely omitted (L-Cluster, far-galaxy layout, etc. stay hidden).
  - Sensor-fringe systems (known hyperlane only, unvisited) mask their name,
    star class, planets, bypasses, and spoiler flags.
  - Uncontacted empires (no ``communications`` and no shared ``trade_deal``) are
    omitted completely.
  - Contacted empires are gated by real ``intel_manager.intel`` tiers:
      * Always hide stockpiles, monthly budget, tech alternatives, active events.
      * Exact military/economy/tech floats are hidden unless ``intel >= 90``;
        coarse relative bands (``superior`` / ``equivalent`` / ...) unlock at 30.
      * Policies/edicts/traditions/perks unlock at 60; planet buildings/districts
        unlock at 80 (only for visited systems).
"""

from __future__ import annotations

import copy
from typing import Dict, List, Optional, Set

from .galaxy import _relative_label, annotate_galaxy_topology
from .models import Empire, GameState, Planet, StarSystem, TradeDeal


def has_fog_telemetry(empire: Optional[Empire]) -> bool:
    """Return True when the save snapshot carries real 4.x fog/intel data."""
    if empire is None:
        return False
    return bool(
        empire.visited_systems
        or empire.known_hyperlane_systems
        or empire.intel_by_country
    )


def intel_tier(intel: float) -> str:
    if intel >= 90.0:
        return "full"
    if intel >= 60.0:
        return "high"
    if intel >= 30.0:
        return "medium"
    return "low"


def compute_intel_for(viewer: Empire, other_id: str, has_shared_deal: bool = False) -> float:
    base = float(viewer.intel_by_country.get(other_id, 15.0))
    if has_shared_deal:
        base = max(base, 30.0)
    return base


def _shared_deal_counterparties(state: GameState, viewer_id: str) -> Set[str]:
    result: Set[str] = set()
    for td in state.trade_deals.values():
        cp = td.counterparty_for(viewer_id)
        if cp:
            result.add(cp)
    return result


def apply_fog_of_war(state: GameState, viewer_id: Optional[str] = None) -> GameState:
    """Return a deep-copied ``GameState`` masked to ``viewer_id``'s legal knowledge."""
    vid = viewer_id or state.player_id
    if not vid or vid not in state.empires:
        return copy.deepcopy(state)

    viewer = state.empires[vid]
    if not has_fog_telemetry(viewer):
        # Preserve backward compatibility for mock demo campaigns & minimal fixtures.
        return copy.deepcopy(state)

    deal_partners = _shared_deal_counterparties(state, vid)
    communicated: Set[str] = {vid} | deal_partners
    for rel in viewer.relations:
        cid = rel.get("country")
        if cid is not None and rel.get("communications"):
            communicated.add(str(cid))

    owned_sys = {sid for sid, s in state.systems.items() if s.owner_id == vid}
    visited: Set[str] = set(viewer.visited_systems) | owned_sys
    known: Set[str] = set(viewer.known_hyperlane_systems) | visited
    vis_fleets: Set[str] = set(viewer.visible_fleet_ids) | set(viewer.fleets.keys())

    # 1. Mask star systems (omit unexplored deep space completely).
    masked_systems: Dict[str, StarSystem] = {}
    for sid in known:
        s = state.systems.get(sid)
        if s is None:
            continue
        known_lanes = [n for n in s.hyperlanes if n in known and n in state.systems]
        if sid in visited:
            owner = s.owner_id if (s.owner_id in communicated) else None
            flags = ["hostile_system"] if "hostile_system" in s.flags else []
            masked_claims = [
                copy.deepcopy(c)
                for c in (s.claims or [])
                if str(c.get("owner") or "") == vid
                or (s.owner_id == vid and str(c.get("owner") or "") in communicated)
            ]
            masked_hab = [
                {
                    **copy.deepcopy(hp),
                    "owner_id": (
                        str(hp.get("owner_id") or "")
                        if str(hp.get("owner_id") or "") in communicated
                        else ""
                    ),
                }
                for hp in (s.habitable_planets or [])
            ]
            masked_megas = [
                {
                    **copy.deepcopy(mg),
                    "owner_id": (
                        str(mg.get("owner_id") or "")
                        if str(mg.get("owner_id") or "") in communicated
                        else ""
                    ),
                }
                for mg in (s.megastructures or [])
            ]
            masked_systems[sid] = StarSystem(
                id=s.id,
                name=s.name,
                x=s.x,
                y=s.y,
                star_class=s.star_class,
                owner_id=owner,
                hyperlanes=known_lanes,
                bypasses=list(s.bypasses),
                planet_ids=list(s.planet_ids),
                fleet_ids=[f for f in s.fleet_ids if f in vis_fleets],
                flags=flags,
                claims=masked_claims,
                megastructures=masked_megas,
                habitable_planets=masked_hab,
                visibility="full",
            )
        else:
            owner_intel = compute_intel_for(viewer, s.owner_id, s.owner_id in deal_partners) if s.owner_id else 0.0
            owner = (
                s.owner_id
                if (s.owner_id in communicated and (s.owner_id == vid or owner_intel >= 30.0))
                else None
            )
            masked_systems[sid] = StarSystem(
                id=s.id,
                name=f"未探索 #{s.id}",
                x=s.x,
                y=s.y,
                star_class="unknown",
                owner_id=owner,
                hyperlanes=known_lanes,
                bypasses=[],
                planet_ids=[],
                fleet_ids=[f for f in s.fleet_ids if f in vis_fleets],
                flags=[],
                claims=[],
                megastructures=[],
                habitable_planets=[],
                visibility="sensor_fringe",
            )

    annotate_galaxy_topology(masked_systems)

    # 2. Mask empires strictly by communications + intel level.
    viewer_mil = viewer.metrics.get("military_power", 0.0) or 1.0
    viewer_eco = viewer.metrics.get("economy_power", 0.0) or 1.0
    viewer_tech = viewer.metrics.get("tech_power", 0.0) or 1.0

    masked_empires: Dict[str, Empire] = {}
    for eid, emp in state.empires.items():
        if eid == vid:
            me = copy.deepcopy(emp)
            # Filter viewer's own relation rows to drop uncontacted country IDs
            me.relations = [
                r
                for r in emp.relations
                if r.get("communications")
                or r.get("contact")
                or str(r.get("country") or "") in communicated
            ]
            masked_empires[eid] = me
            continue
        if eid not in communicated:
            continue

        intel = compute_intel_for(viewer, eid, eid in deal_partners)
        me = copy.deepcopy(emp)

        # Always strip private internal empire state from other countries.
        me.stockpiles = {}
        me.monthly_income = {}
        me.monthly_expenses = {}
        me.monthly_balance = {}
        me.resources = {}
        me.tech_alternatives = {}
        me.current_research = {}
        me.researched_techs = []
        me.active_events = []
        me.situations = []
        me.visited_systems = []
        me.known_hyperlane_systems = []
        me.visible_fleet_ids = []
        me.intel_by_country = {}
        me.casus_belli = []
        me.council_agenda = {}
        me.policy_cooldowns = {}
        me.focus_cards = []
        me.incoming_actions = []
        me.first_contacts = []
        me.build_queues = []
        me.tradition_categories = []
        me.relics = []
        me.leaders = []
        me.factions = []
        me.monthly_market_trades = []
        me.starbases = []
        me.fleet_templates = []
        me.archaeological_sites = []
        me.astral_rifts = []
        me.agreements = [
            copy.deepcopy(ag)
            for ag in (emp.agreements or [])
            if str(ag.get("owner") or "") == vid or str(ag.get("target") or "") == vid
        ]
        me.trade_deal_ids = [
            td_id
            for td_id, td in state.trade_deals.items()
            if {td.first_country, td.second_country} == {vid, eid}
        ]

        # Record intel summary in notes without leaking raw power floats below 90.
        raw_mil = emp.metrics.get("military_power", 0.0)
        raw_eco = emp.metrics.get("economy_power", 0.0)
        raw_tech = emp.metrics.get("tech_power", 0.0)
        if intel >= 30.0:
            rel_mil = _relative_label(raw_mil, viewer_mil)
            rel_eco = _relative_label(raw_eco, viewer_eco)
            rel_tech = _relative_label(raw_tech, viewer_tech)
        else:
            rel_mil = rel_eco = rel_tech = "unknown"

        me.notes = [
            f"intel={round(intel, 1)}",
            f"intel_tier={intel_tier(intel)}",
            f"relative_military={rel_mil}",
            f"relative_economy={rel_eco}",
            f"relative_tech={rel_tech}",
        ]

        if intel < 90.0:
            me.metrics = {"intel": round(intel, 1)}
        else:
            me.metrics = {**dict(emp.metrics), "intel": round(intel, 1)}

        if intel < 20.0:
            me.ethics = []
            me.civics = []
            me.origin = ""
            me.personality = "unknown"
            me.government = "unknown"
            me.authority = "unknown"
            me.active_policies = {}
            me.policy_flags = []
            me.edicts = []
            me.traditions = []
            me.ascension_perks = []
            me.planets = {}
            me.fleets = {}
            me.relations = []
            me.rivals = []
        elif intel < 40.0:
            me.civics = []
            me.origin = ""
            me.active_policies = {}
            me.policy_flags = []
            me.edicts = []
            me.traditions = []
            me.ascension_perks = []
            me.planets = {}
            me.fleets = {}
            me.relations = []
        elif intel < 60.0:
            me.active_policies = {}
            me.policy_flags = []
            me.edicts = []
            me.traditions = []
            me.ascension_perks = []
            me.fleets = {fid: f for fid, f in emp.fleets.items() if fid in vis_fleets}
            me.planets = {
                pid: Planet(
                    id=p.id,
                    name=p.name,
                    owner_id=p.owner_id,
                    system_id=p.system_id,
                    planet_class=p.planet_class,
                    size=p.size,
                    designation="unknown",
                    stability=0.0,
                )
                for pid, p in emp.planets.items()
                if p.system_id in visited
            }
        elif intel < 80.0:
            me.fleets = {fid: f for fid, f in emp.fleets.items() if fid in vis_fleets}
            me.planets = {
                pid: Planet(
                    id=p.id,
                    name=p.name,
                    owner_id=p.owner_id,
                    system_id=p.system_id,
                    planet_class=p.planet_class,
                    size=p.size,
                    designation=p.designation,
                    num_pops=p.num_pops,
                    stability=0.0,
                )
                for pid, p in emp.planets.items()
                if p.system_id in visited
            }
        else:
            me.fleets = {fid: f for fid, f in emp.fleets.items() if fid in vis_fleets}
            me.planets = {
                pid: copy.deepcopy(p)
                for pid, p in emp.planets.items()
                if p.system_id in visited
            }

        masked_empires[eid] = me

    # 3. Mask trade deals (only viewer's own deals).
    masked_deals: Dict[str, TradeDeal] = {
        td_id: copy.deepcopy(td)
        for td_id, td in state.trade_deals.items()
        if vid in (td.first_country, td.second_country)
    }

    # 4. Mask wars so uncontacted wars between unknown empires never leak.
    masked_wars: List[Dict[str, object]] = []
    for w in state.wars:
        if str(w.get("name", "")) == "":
            continue
        attackers = {str(x) for x in (w.get("attackers") or [])}
        defenders = {str(x) for x in (w.get("defenders") or [])}
        if attackers or defenders:
            if (attackers | defenders) & communicated:
                masked_wars.append(copy.deepcopy(w))
        else:
            # Legacy fixtures without participant lists: keep only when no strict fog
            continue

    # 5. Mask Galactic Community (drop uncontacted empire IDs).
    masked_gc: Dict[str, object] = {}
    if state.galactic_community:
        raw_gc = state.galactic_community
        members = [str(m) for m in (raw_gc.get("members") or []) if str(m) in communicated]
        council = [str(m) for m in (raw_gc.get("council") or []) if str(m) in communicated]
        custodian = str(raw_gc.get("custodian") or "")
        if custodian and custodian not in communicated:
            custodian = ""
        emperor = str(raw_gc.get("emperor") or "")
        if emperor and emperor not in communicated:
            emperor = ""
        masked_proposed: List[Dict[str, object]] = []
        for pr in raw_gc.get("proposed_resolutions") or []:
            proposer = str(pr.get("proposer") or "")
            target = str(pr.get("target") or "")
            masked_proposed.append(
                {
                    "type": pr.get("type") or "",
                    "proposer": proposer if (not proposer or proposer in communicated) else "",
                    "target": target if (not target or target in communicated) else "",
                    "supporters": [str(x) for x in (pr.get("supporters") or []) if str(x) in communicated],
                    "opposers": [str(x) for x in (pr.get("opposers") or []) if str(x) in communicated],
                }
            )
        sf_raw = raw_gc.get("senate_floor") or {}
        masked_sf: Dict[str, object] = {}
        if sf_raw:
            sf_prop = str(sf_raw.get("proposer") or "")
            masked_sf = {
                "type": sf_raw.get("type") or "",
                "proposer": sf_prop if (not sf_prop or sf_prop in communicated) else "",
                "days_left": sf_raw.get("days_left") or 0,
                "supporters": [str(x) for x in (sf_raw.get("supporters") or []) if str(x) in communicated],
                "opposers": [str(x) for x in (sf_raw.get("opposers") or []) if str(x) in communicated],
            }
        masked_gc = {
            "formed": bool(raw_gc.get("formed")),
            "election": raw_gc.get("election") or 0,
            "could_end_senate_session": bool(raw_gc.get("could_end_senate_session")),
            "custodian": custodian,
            "emperor": emperor,
            "members": members,
            "council": council,
            "passed_resolutions": list(raw_gc.get("passed_resolutions") or []),
            "proposed_resolutions": masked_proposed,
            "senate_floor": masked_sf,
            "emergency_fund": copy.deepcopy(raw_gc.get("emergency_fund") or {}),
        }

    # 6. Mask federations (only reveal federations involving contacted empires).
    masked_feds: Dict[str, Dict[str, object]] = {}
    for fid, fed in (state.federations or {}).items():
        members = [str(m) for m in (fed.get("members") or []) if str(m) in communicated]
        associates = [str(m) for m in (fed.get("associates") or []) if str(m) in communicated]
        if not members and not associates:
            continue
        is_member = vid in members
        leader = str(fed.get("leader") or "")
        if leader and leader not in communicated:
            leader = ""
        masked_feds[fid] = {
            "id": fid,
            "name": fed.get("name") or fid,
            "type": fed.get("type") or "",
            "level": fed.get("level") or 1,
            "experience": fed.get("experience") if is_member else None,
            "cohesion": fed.get("cohesion") if is_member else None,
            "leader": leader,
            "members": members,
            "associates": associates,
            "laws": copy.deepcopy(fed.get("laws") or {}) if is_member else {},
            "perks": list(fed.get("perks") or []) if is_member else [],
            "succession_type": fed.get("succession_type") or "" if is_member else "",
            "succession_term": fed.get("succession_term") or "" if is_member else "",
            "start_date": fed.get("start_date") or "",
        }

    # 7. Mask vassal/overlord agreements (only viewer's own or contacted pairs).
    masked_agreements: List[Dict[str, object]] = [
        copy.deepcopy(ag)
        for ag in (state.agreements or [])
        if str(ag.get("owner") or "") == vid or str(ag.get("target") or "") == vid
    ]

    # 8. Mask archaeological sites & astral rifts (strictly player-visible only).
    masked_sites: List[Dict[str, object]] = []
    for s in state.archaeological_sites or []:
        vis = [str(x) for x in (s.get("visible_to") or [])]
        last_exc = str(s.get("last_excavator_country") or "")
        if vid in vis or last_exc == vid:
            sc = copy.deepcopy(s)
            sc["visible_to"] = [vid] if vid in vis else []
            masked_sites.append(sc)

    masked_rifts: List[Dict[str, object]] = []
    for r in state.astral_rifts or []:
        vis = [str(x) for x in (r.get("visible_to") or [])]
        owner_r = str(r.get("owner") or "")
        if vid in vis or owner_r == vid:
            rc = copy.deepcopy(r)
            rc["visible_to"] = [vid] if vid in vis else []
            masked_rifts.append(rc)

    # Ensure player's own archaeological_sites & astral_rifts match masked lists.
    if vid in masked_empires:
        masked_empires[vid].archaeological_sites = copy.deepcopy(masked_sites)
        masked_empires[vid].astral_rifts = copy.deepcopy(masked_rifts)

    return GameState(
        turn=state.turn,
        empires=masked_empires,
        messages=copy.deepcopy(state.messages),
        audit=copy.deepcopy(state.audit),
        date=state.date,
        tick=state.tick,
        player_id=state.player_id,
        game_version=state.game_version,
        systems=masked_systems,
        trade_deals=masked_deals,
        wars=masked_wars,
        galactic_community=masked_gc,
        federations=masked_feds,
        agreements=masked_agreements,
        archaeological_sites=masked_sites,
        astral_rifts=masked_rifts,
        paused=state.paused,
        speed=state.speed,
        cheated_on_save=state.cheated_on_save,
    )
