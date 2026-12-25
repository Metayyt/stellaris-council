"""Galaxy hyperlane topology analysis and AI empire behavioral profiling."""

from __future__ import annotations

from collections import deque
from typing import Any, Dict, List, Optional, Set, Tuple

from .models import Empire, GameState, StarSystem

MAJOR_COUNTRY_TYPES = {
    "default",
    "fallen_empire",
    "awakened_fallen_empire",
    "dormant_marauders",
    "awakened_marauders",
    "swarm",
    "extradimensional",
    "extradimensional_2",
    "extradimensional_3",
    "ai_empire",
}


def annotate_galaxy_topology(systems: Dict[str, StarSystem]) -> None:
    """Populate ``border_neighbors`` and ``is_chokepoint`` on every star system."""
    if not systems:
        return
    for sys in systems.values():
        sys.border_neighbors = []
        sys.is_chokepoint = False
        if not sys.owner_id:
            # Check degree for natural corridor chokepoints
            valid_deg = sum(1 for n in sys.hyperlanes if n in systems)
            if valid_deg in (1, 2):
                # Only treat degree-2 corridors with non-adjacent neighbors as strategic chokepoints
                if valid_deg == 2:
                    n1, n2 = [n for n in sys.hyperlanes if n in systems]
                    if n2 not in systems[n1].hyperlanes:
                        sys.is_chokepoint = True
            continue

        neighbor_owners: Set[str] = set()
        for nid in sys.hyperlanes:
            nb = systems.get(nid)
            if nb is None:
                continue
            if nb.owner_id and nb.owner_id != sys.owner_id:
                neighbor_owners.add(nb.owner_id)
        sys.border_neighbors = sorted(neighbor_owners)
        # Border systems with <= 3 hyperlanes or bridging foreign space are chokepoints
        if neighbor_owners and len(sys.hyperlanes) <= 3:
            sys.is_chokepoint = True
        elif not neighbor_owners and len(sys.hyperlanes) == 2:
            n1, n2 = [n for n in sys.hyperlanes if n in systems] if len([n for n in sys.hyperlanes if n in systems]) == 2 else (None, None)
            if n1 and n2 and n2 not in systems[n1].hyperlanes:
                # Internal bridge between two unowned or owned sides
                o1 = systems[n1].owner_id
                o2 = systems[n2].owner_id
                if o1 != o2:
                    sys.is_chokepoint = True


def shortest_path_jumps(
    systems: Dict[str, StarSystem],
    start_ids: Set[str],
    target_ids: Set[str],
    max_depth: int = 30,
) -> Optional[int]:
    """BFS hyperlane distance between two sets of star systems."""
    if not start_ids or not target_ids:
        return None
    if start_ids & target_ids:
        return 0
    visited: Set[str] = set(start_ids)
    queue: deque[Tuple[str, int]] = deque((sid, 0) for sid in start_ids if sid in systems)
    while queue:
        cur, dist = queue.popleft()
        if dist >= max_depth:
            continue
        for nid in systems[cur].hyperlanes:
            if nid in target_ids:
                return dist + 1
            if nid not in visited and nid in systems:
                visited.add(nid)
                queue.append((nid, dist + 1))
    return None


def _behavior_archetype(empire: Empire) -> str:
    p = (empire.personality or "").lower()
    ethics = set(empire.ethics)
    if empire.country_type in ("fallen_empire", "awakened_fallen_empire"):
        return "fallen_ancient"
    if empire.country_type in ("dormant_marauders", "awakened_marauders"):
        return "raider_marauder"
    if any(k in p for k in ("purifier", "exterminator", "devour", "hegemonic", "imperialist", "slaver", "metalhead")):
        return "aggressive_militarist"
    if any(k in p for k in ("federation", "trader", "capitalist", "migrating")):
        return "federation_trader"
    if any(k in p for k in ("erudite", "technocrat", "isolationist", "harmonious")):
        return "isolationist_tech"
    if "ethic_fanatic_militarist" in ethics or "ethic_militarist" in ethics:
        return "militarist_expansionist"
    if "ethic_fanatic_xenophile" in ethics or "ethic_pacifist" in ethics:
        return "diplomatic_builder"
    if "ethic_materialist" in ethics or "ethic_fanatic_materialist" in ethics:
        return "technocrat_researcher"
    return "balanced_ai"


def _parse_notes_kv(notes: List[str]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for n in notes:
        if "=" in n:
            k, v = n.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def analyze_ai_empires(
    state: GameState,
    focus_empire_id: Optional[str] = None,
    strict_fog: bool = True,
) -> List[Dict[str, Any]]:
    """Return structured behavioral intelligence for AI empires in the galaxy.

    When ``strict_fog`` is True and the viewer empire carries 4.x fog/intel
    telemetry, uncontacted empires are excluded and exact military/economy/tech
    numbers are hidden unless ``intel >= 90``.
    """
    focus_id = focus_empire_id or state.player_id or ""
    focus_empire = state.empires.get(focus_id)
    focus_mil = (focus_empire.metrics.get("military_power", 0.0) if focus_empire else 0.0) or 1.0
    focus_eco = (focus_empire.metrics.get("economy_power", 0.0) if focus_empire else 0.0) or 1.0
    focus_tech = (focus_empire.metrics.get("tech_power", 0.0) if focus_empire else 0.0) or 1.0

    has_fog = bool(
        strict_fog
        and focus_empire is not None
        and (
            focus_empire.visited_systems
            or focus_empire.known_hyperlane_systems
            or focus_empire.intel_by_country
        )
    )

    # Index systems owned by each empire
    systems_by_owner: Dict[str, Set[str]] = {}
    for sys in state.systems.values():
        if sys.owner_id:
            systems_by_owner.setdefault(sys.owner_id, set()).add(sys.id)
    focus_systems = systems_by_owner.get(focus_id, set())

    # Map relations from focus empire perspective
    rel_map: Dict[str, Dict[str, Any]] = {}
    if focus_empire:
        for rel in focus_empire.relations:
            cid = rel.get("country")
            if cid:
                rel_map[str(cid)] = rel

    deal_partners: Set[str] = set()
    for td in state.trade_deals.values():
        cp = td.counterparty_for(focus_id)
        if cp:
            deal_partners.add(cp)

    focus_rivals = set(focus_empire.rivals) if focus_empire else set()

    profiles: List[Dict[str, Any]] = []
    for eid, emp in state.empires.items():
        if eid == focus_id:
            continue
        if emp.country_type not in MAJOR_COUNTRY_TYPES and len(emp.planets) == 0:
            continue

        rel = rel_map.get(eid, {})
        notes_kv = _parse_notes_kv(emp.notes)
        already_masked = "intel_tier" in notes_kv
        is_communicated = bool(rel.get("communications")) or eid in deal_partners or already_masked

        if has_fog and not is_communicated:
            continue

        intel = (
            float(notes_kv["intel"])
            if already_masked
            else float(focus_empire.intel_by_country.get(eid, 15.0)) if focus_empire else 100.0
        )
        if eid in deal_partners and intel < 30.0:
            intel = 30.0

        tier = (
            "full" if intel >= 90.0
            else "high" if intel >= 60.0
            else "medium" if intel >= 30.0
            else "low"
        ) if (has_fog or already_masked) else "full"

        raw_mil = emp.metrics.get("military_power")
        raw_eco = emp.metrics.get("economy_power")
        raw_tech = emp.metrics.get("tech_power")

        if has_fog or already_masked:
            if already_masked:
                rel_mil = notes_kv.get("relative_military", "unknown")
                rel_eco = notes_kv.get("relative_economy", "unknown")
                rel_tech = notes_kv.get("relative_tech", "unknown")
            elif intel >= 30.0:
                rel_mil = _relative_label(float(raw_mil or 0.0), focus_mil)
                rel_eco = _relative_label(float(raw_eco or 0.0), focus_eco)
                rel_tech = _relative_label(float(raw_tech or 0.0), focus_tech)
            else:
                rel_mil = rel_eco = rel_tech = "unknown"

            # Hide exact float power unless intel >= 90
            disp_mil: Optional[float] = round(float(raw_mil), 1) if (intel >= 90.0 and raw_mil is not None) else None
            disp_eco: Optional[float] = round(float(raw_eco), 1) if (intel >= 90.0 and raw_eco is not None) else None
            disp_tech: Optional[float] = round(float(raw_tech), 1) if (intel >= 90.0 and raw_tech is not None) else None
        else:
            rel_mil = _relative_label(float(raw_mil or 0.0), focus_mil)
            rel_eco = _relative_label(float(raw_eco or 0.0), focus_eco)
            rel_tech = _relative_label(float(raw_tech or 0.0), focus_tech)
            disp_mil = round(float(raw_mil or 0.0), 1)
            disp_eco = round(float(raw_eco or 0.0), 1)
            disp_tech = round(float(raw_tech or 0.0), 1)

        emp_systems = systems_by_owner.get(eid, set())
        jumps = (
            shortest_path_jumps(state.systems, focus_systems, emp_systems)
            if focus_systems and emp_systems
            else None
        )
        shared_deals = [
            td_id
            for td_id, td in state.trade_deals.items()
            if {td.first_country, td.second_country} == {focus_id, eid}
        ]

        archetype = "unknown" if (has_fog and intel < 20.0) else _behavior_archetype(emp)
        opinion = rel.get("opinion")
        is_rival = eid in focus_rivals or focus_id in emp.rivals
        threat_score = 0.0
        if rel_mil in ("overwhelming", "superior"):
            threat_score += 35.0
        elif rel_mil == "equivalent":
            threat_score += 15.0
        if archetype in ("aggressive_militarist", "raider_marauder"):
            threat_score += 30.0
        if is_rival:
            threat_score += 25.0
        if opinion is not None and opinion < -50:
            threat_score += 20.0
        if jumps is not None and jumps <= 2:
            threat_score += 20.0
        elif jumps is not None and jumps <= 5:
            threat_score += 10.0

        profiles.append(
            {
                "id": eid,
                "name": emp.name,
                "country_type": emp.country_type,
                "personality": "unknown" if (has_fog and intel < 20.0) else emp.personality,
                "behavior": archetype,
                "intel": round(intel, 1),
                "intel_tier": tier,
                "ethics": [] if (has_fog and intel < 20.0) else list(emp.ethics),
                "government": "unknown" if (has_fog and intel < 20.0) else emp.government,
                "authority": "unknown" if (has_fog and intel < 20.0) else emp.authority,
                "planet_count": len(emp.planets) if (not has_fog or intel >= 40.0) else None,
                "system_count": len(emp_systems),
                "border_jumps": jumps,
                "military_power": disp_mil,
                "economy_power": disp_eco,
                "tech_power": disp_tech,
                "relative_military": rel_mil,
                "relative_economy": rel_eco,
                "relative_tech": rel_tech,
                "contact": bool(rel.get("contact")) or is_communicated,
                "communications": is_communicated,
                "opinion": opinion,
                "trust": rel.get("trust"),
                "is_rival": is_rival,
                "active_trade_deals": shared_deals,
                "active_policies": dict(emp.active_policies) if (not has_fog or intel >= 60.0) else {},
                "edicts": list(emp.edicts) if (not has_fog or intel >= 60.0) else [],
                "threat_score": round(min(100.0, threat_score), 1),
            }
        )

    profiles.sort(key=lambda x: (-x["threat_score"], -x["intel"], x["name"]))
    return profiles


def cardinal_direction(
    sys: StarSystem,
    origin_sys: Optional[StarSystem],
) -> Tuple[str, str]:
    """Return ``(dir_en, dir_zh)`` matching Stellaris's true 2D screen orientation.

    Save coordinates: ``+X = West (left)``, ``+Y = South (down)``.
    Screen delta: ``screen_dx = -(sys.x - origin.x)``, ``screen_dy = sys.y - origin.y``.
    """
    if origin_sys is None or sys.id == origin_sys.id:
        return ("center", "核心")
    import math

    screen_dx = -(sys.x - origin_sys.x)
    screen_dy = sys.y - origin_sys.y
    dist = math.hypot(screen_dx, screen_dy)
    if dist < 8.0:
        return ("center", "核心")
    angle = math.degrees(math.atan2(screen_dy, screen_dx))  # 0=E, +90=S, -90=N, +-180=W
    if -22.5 <= angle < 22.5:
        return ("east", "东")
    if 22.5 <= angle < 67.5:
        return ("southeast", "东南")
    if 67.5 <= angle < 112.5:
        return ("south", "南")
    if 112.5 <= angle < 157.5:
        return ("southwest", "西南")
    if -67.5 <= angle < -22.5:
        return ("northeast", "东北")
    if -112.5 <= angle < -67.5:
        return ("north", "北")
    if -157.5 <= angle < -112.5:
        return ("northwest", "西北")
    return ("west", "西")


def _relative_label(other: float, ours: float) -> str:
    ratio = other / max(1.0, ours)
    if ratio >= 2.0:
        return "overwhelming"
    if ratio >= 1.35:
        return "superior"
    if ratio >= 0.75:
        return "equivalent"
    if ratio >= 0.45:
        return "inferior"
    return "pathetic"


def galaxy_summary(state: GameState, focus_empire_id: Optional[str] = None) -> Dict[str, Any]:
    focus_id = focus_empire_id or state.player_id or ""
    owned_systems = [s for s in state.systems.values() if s.owner_id == focus_id]
    chokepoints = [
        {"id": s.id, "name": s.name, "owner_id": s.owner_id, "border_neighbors": s.border_neighbors, "fleets": len(s.fleet_ids)}
        for s in state.systems.values()
        if s.is_chokepoint and (s.owner_id == focus_id or focus_id in s.border_neighbors)
    ]
    border_neighbors: Set[str] = set()
    for s in owned_systems:
        border_neighbors.update(s.border_neighbors)
    return {
        "total_systems": len(state.systems),
        "owned_systems": len(owned_systems),
        "total_chokepoints": sum(1 for s in state.systems.values() if s.is_chokepoint),
        "empire_chokepoints": chokepoints[:25],
        "border_neighbor_ids": sorted(border_neighbors),
        "border_neighbor_names": [
            state.empires[nid].name if nid in state.empires else nid for nid in sorted(border_neighbors)
        ],
        "wars": list(state.wars),
    }
