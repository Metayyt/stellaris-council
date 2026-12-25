"""Adapter from a parsed ``.sav`` file (3.4+ and 4.6.2+) to ``GameState``."""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Optional, Set

from .localisation import Localisation
from .models import Empire, FleetInfo, GameState, Persona, Planet, StarSystem, TradeDeal
from .savefile import ClausewitzBlock, SaveFile

RESOURCE_KEYS = {
    "energy",
    "minerals",
    "food",
    "influence",
    "unity",
    "consumer_goods",
    "alloys",
    "physics_research",
    "society_research",
    "engineering_research",
    "trade",
    "volatile_motes",
    "exotic_gases",
    "rare_crystals",
    "living_metal",
    "zro",
    "dark_matter",
    "sr_dark_matter",
    "sr_living_metal",
    "sr_zro",
    "nanites",
    "minor_artifacts",
    "astral_threads",
}

DESIGNATION_ALIASES = {
    "col_capital": "capital",
    "col_research": "research_world",
    "col_generator": "generator_world",
    "col_mining": "mining_world",
    "col_farming": "agricultural_world",
    "col_foundry": "industrial_world",
    "col_industrial": "industrial_world",
    "col_city": "trade_world",
    "col_bureau": "unity_world",
    "col_fortress": "fortress_world",
    "col_ecu_research": "research_world",
    "col_ecu_industrial": "industrial_world",
    "col_ecu_factory": "industrial_world",
    "col_ecu_foundry": "industrial_world",
    "col_ring_research": "research_world",
    "col_ring_generator": "generator_world",
    "col_ring_farming": "agricultural_world",
    "col_ring_trade": "trade_world",
    "col_habitat_research": "research_world",
    "col_habitat_energy": "generator_world",
    "col_habitat_mining": "mining_world",
    "col_habitat_farming": "agricultural_world",
    "col_habitat_industrial": "industrial_world",
    "col_habitat_trade": "trade_world",
}


def _float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _int(value: Any, default: int = 0) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _resolve_name(
    name_block: Optional[ClausewitzBlock],
    localisation: Optional[Localisation],
    fallback: str,
) -> str:
    if name_block is None:
        return fallback
    if localisation is not None:
        resolved = localisation.resolve_name_block(name_block, fallback)
        if resolved:
            return resolved
    key = name_block.scalar("key")
    return key if key else fallback


def _aggregate_resources(block: Optional[ClausewitzBlock]) -> Dict[str, float]:
    totals: Dict[str, float] = {}

    def walk(current: ClausewitzBlock) -> None:
        for key, value in current.entries:
            if isinstance(value, ClausewitzBlock):
                walk(value)
            elif key in RESOURCE_KEYS:
                totals[key] = totals.get(key, 0.0) + _float(value)

    if block is not None:
        walk(block)
    return totals


def _flat_resources(block: Optional[ClausewitzBlock]) -> Dict[str, float]:
    totals: Dict[str, float] = {}
    if block is None:
        return totals
    for key, value in block.entries:
        if key in RESOURCE_KEYS and isinstance(value, str):
            totals[key] = totals.get(key, 0.0) + _float(value)
    return totals


def _relations(country: ClausewitzBlock) -> List[Dict[str, Any]]:
    manager = country.get_block("relations_manager")
    if manager is None:
        return []
    result: List[Dict[str, Any]] = []
    for relation in manager.get_all("relation"):
        if not isinstance(relation, ClausewitzBlock):
            continue
        opinion_raw = relation.get("opinion")
        opinion_val = None
        if isinstance(opinion_raw, str):
            opinion_val = _float(opinion_raw)
        elif isinstance(opinion_raw, ClausewitzBlock):
            opinion_val = _float(opinion_raw.scalar("value"))
        trust_val = _float(relation.scalar("trust")) if relation.scalar("trust") is not None else None
        result.append(
            {
                "country": relation.scalar("country"),
                "owner": relation.scalar("owner"),
                "contact": relation.scalar("contact") == "yes",
                "communications": relation.scalar("communications") == "yes",
                "trust": trust_val,
                "opinion": opinion_val,
            }
        )
    return result


def _extract_ethics(country: ClausewitzBlock) -> List[str]:
    ethos = country.get_block("ethos")
    if ethos is None:
        return []
    ethics: List[str] = []
    for key, value in ethos.entries:
        if key == "ethic" and isinstance(value, str):
            ethics.append(value)
        elif key == "ethics" and isinstance(value, ClausewitzBlock):
            for _, item in value.entries:
                if isinstance(item, str):
                    ethics.append(item)
    return ethics


def _extract_policies_and_cooldowns(country: ClausewitzBlock) -> tuple[Dict[str, str], Dict[str, str]]:
    result: Dict[str, str] = {}
    cooldowns: Dict[str, str] = {}
    ap = country.get_block("active_policies")
    if ap is None:
        return result, cooldowns
    for item in ap.anonymous_blocks():
        policy = item.scalar("policy")
        selected = item.scalar("selected")
        if policy and selected:
            result[policy] = selected
            dt = item.scalar("date")
            if dt:
                cooldowns[policy] = dt
    return result, cooldowns


def _extract_council_agenda(
    country: ClausewitzBlock,
    government: ClausewitzBlock,
    council_positions_db: Optional[ClausewitzBlock],
) -> Dict[str, Any]:
    agenda = government.scalar("council_agenda") or ""
    progress = _float(government.scalar("council_agenda_progress"))
    next_election = country.scalar("next_election") or ""

    cooldowns: Dict[str, str] = {}
    cd_blk = government.get_block("council_agenda_cooldowns")
    if cd_blk is not None:
        # 4.6.2 writes repeated `council_agenda="..."` or nested pairs
        pending_ag: Optional[str] = None
        for k, v in cd_blk.entries:
            if k == "council_agenda" and isinstance(v, str):
                pending_ag = v
                cooldowns[pending_ag] = ""
            elif k in ("date", "days", "cooldown") and isinstance(v, str) and pending_ag:
                cooldowns[pending_ag] = v
                pending_ag = None
            elif isinstance(v, ClausewitzBlock) and k:
                cooldowns[k] = v.scalar("date") or v.scalar("days") or ""
            elif k is None and isinstance(v, ClausewitzBlock):
                ag = v.scalar("council_agenda") or v.scalar("agenda")
                if ag:
                    cooldowns[ag] = v.scalar("date") or v.scalar("days") or ""

    positions: List[Dict[str, Any]] = []
    pos_blk = government.get_block("council_positions")
    if pos_blk is not None:
        for _, pid in pos_blk.entries:
            if not isinstance(pid, str):
                continue
            pobj = council_positions_db.get_block(pid) if council_positions_db else None
            if pobj is not None:
                positions.append(
                    {
                        "id": pid,
                        "type": pobj.scalar("type") or "",
                        "leader": pobj.scalar("leader") or "",
                    }
                )
            else:
                positions.append({"id": pid, "type": "", "leader": ""})

    return {
        "agenda": agenda,
        "progress": progress,
        "cooldowns": cooldowns,
        "next_election": next_election,
        "positions": positions,
    }


def _extract_situations_by_country(
    root: ClausewitzBlock,
    localisation: Optional[Localisation],
) -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {}
    top = root.get_block("situations")
    if top is None:
        return out
    sub = top.get_block("situations") or top
    for sid, sblk in sub.entries:
        if sid is None or not isinstance(sblk, ClausewitzBlock):
            continue
        cid = sblk.scalar("country")
        if not cid:
            continue
        stype = sblk.scalar("type") or ""
        label = localisation.resolve(stype, stype) if localisation else stype
        vars_blk = sblk.get_block("variables")
        elapsed = _int(vars_blk.scalar("elapsed_months")) if vars_blk else 0
        out.setdefault(cid, []).append(
            {
                "id": sid,
                "type": stype,
                "label": label or stype,
                "progress": round(_float(sblk.scalar("progress")), 1),
                "last_month_progress": round(_float(sblk.scalar("last_month_progress")), 2),
                "approach": sblk.scalar("approach") or "",
                "stage": _int(sblk.scalar("stage")),
                "elapsed_months": elapsed,
            }
        )
    return out


def _extract_focus_cards(
    country: ClausewitzBlock,
    focus_db: Optional[ClausewitzBlock],
    localisation: Optional[Localisation],
) -> List[Dict[str, Any]]:
    fblk = country.get_block("focus")
    if fblk is None:
        return []
    active = fblk.get_block("active")
    if active is None:
        return []
    cards: List[Dict[str, Any]] = []
    for _, cid in active.entries:
        if not isinstance(cid, str):
            continue
        cobj = focus_db.get_block(cid) if focus_db else None
        ctype = cobj.scalar("type") if cobj else cid
        status = _int(cobj.scalar("status")) if cobj else 0
        label = localisation.resolve(ctype or "", ctype or cid) if localisation else (ctype or cid)
        cards.append(
            {
                "id": cid,
                "type": ctype or "",
                "label": label or ctype or cid,
                "status": status,
            }
        )
    return cards


def _extract_incoming_actions(country: ClausewitzBlock) -> List[Dict[str, Any]]:
    blk = country.get_block("incoming_actions")
    if blk is None:
        return []
    items: List[Dict[str, Any]] = []
    for entry in blk.anonymous_blocks():
        for action_type, body in entry.entries:
            if not action_type or not isinstance(body, ClausewitzBlock):
                continue
            items.append(
                {
                    "action_type": action_type,
                    "type": body.scalar("type") or "",
                    "actor": body.scalar("actor") or "",
                    "recipient": body.scalar("recipient") or "",
                    "id": body.scalar("id") or "",
                    "timeout": body.scalar("timeout") or "",
                    "waiting_for_vote": body.scalar("waiting_for_vote") == "yes",
                }
            )
    return items


def _extract_first_contacts(
    country_id: str,
    country: ClausewitzBlock,
    fc_db: Optional[ClausewitzBlock],
    localisation: Optional[Localisation],
) -> List[Dict[str, Any]]:
    """Extract ONLY viewer's legal first-contact progress (never leaks target country ID)."""
    fc_blk = country.get_block("first_contact")
    if fc_blk is None or fc_db is None:
        return []
    contacts_blk = fc_blk.get_block("contacts")
    if contacts_blk is None:
        return []
    items: List[Dict[str, Any]] = []
    for _, cid in contacts_blk.entries:
        if not isinstance(cid, str):
            continue
        obj = fc_db.get_block(cid)
        if obj is None:
            continue
        if obj.scalar("owner") != country_id:
            continue
        code_name = _resolve_name(obj.get_block("name"), localisation, f"未知接触 #{cid}")
        items.append(
            {
                "id": cid,
                "code_name": code_name,
                "stage": obj.scalar("stage") or "",
                "days_left": _int(obj.scalar("days_left")),
                "clues": _int(obj.scalar("clues")),
                "difficulty": _int(obj.scalar("difficulty")),
                "location": obj.scalar("location") or "",
                "date": obj.scalar("date") or "",
            }
        )
    return items


def _extract_leaders_by_country(
    root: ClausewitzBlock,
    localisation: Optional[Localisation],
) -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {}
    ld_db = root.get_block("leaders")
    if ld_db is None:
        return out
    for lid, lblk in ld_db.entries:
        if lid is None or not isinstance(lblk, ClausewitzBlock):
            continue
        cid = lblk.scalar("country")
        if not cid:
            continue
        name_blk = lblk.get_block("name")
        full_blk = name_blk.get_block("full_names") if name_blk else None
        lname = _resolve_name(full_blk or name_blk, localisation, f"leader_{lid}")
        lclass = lblk.scalar("class") or lblk.scalar("leader_class") or ""
        level = _int(lblk.scalar("level"), 1)
        out.setdefault(cid, []).append(
            {
                "id": lid,
                "name": lname,
                "class": lclass,
                "level": level,
                "age": _int(lblk.scalar("age")),
            }
        )
    return out


def _extract_factions_by_country(
    root: ClausewitzBlock,
    localisation: Optional[Localisation],
) -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {}
    pf_db = root.get_block("pop_factions")
    if pf_db is None:
        return out
    for fid, fblk in pf_db.entries:
        if fid is None or not isinstance(fblk, ClausewitzBlock):
            continue
        cid = fblk.scalar("country")
        if not cid:
            continue
        fname = _resolve_name(fblk.get_block("name"), localisation, fblk.scalar("type") or f"faction_{fid}")
        out.setdefault(cid, []).append(
            {
                "id": fid,
                "type": fblk.scalar("type") or "",
                "name": fname,
                "support_percent": round(_float(fblk.scalar("support_percent")) * 100.0, 1),
                "approval": round(_float(fblk.scalar("faction_approval")) * 100.0, 1),
            }
        )
    return out


def _extract_market_trades_by_country(
    root: ClausewitzBlock,
) -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {}
    mkt = root.get_block("market")
    if mkt is None:
        return out
    mt = mkt.get_block("monthly_trades")
    if mt is None:
        return out
    for item in mt.anonymous_blocks():
        td = item.get_block("trade_data")
        if td is None:
            continue
        cid = td.scalar("country")
        if not cid:
            continue
        out.setdefault(cid, []).append(
            {
                "id": item.scalar("id") or "",
                "trade_type": td.scalar("trade_type") or "",
                "resource": td.scalar("resource") or "",
                "amount": _float(item.scalar("amount")),
                "price": _float(item.scalar("price")),
            }
        )
    return out


def _extract_build_queues_by_owner(
    root: ClausewitzBlock,
) -> Dict[str, List[Dict[str, Any]]]:
    out: Dict[str, List[Dict[str, Any]]] = {}
    con = root.get_block("construction")
    if con is None:
        return out
    qm = con.get_block("queue_mgr")
    queues = qm.get_block("queues") if qm is not None else None
    if queues is None:
        return out
    for qid, qblk in queues.entries:
        if qid is None or not isinstance(qblk, ClausewitzBlock):
            continue
        owner = qblk.scalar("owner")
        if not owner:
            continue
        items_blk = qblk.get_block("items")
        item_ids = [v for _, v in items_blk.entries if isinstance(v, str)] if items_blk else []
        if not item_ids:
            continue
        loc_blk = qblk.get_block("location")
        loc_type = loc_blk.scalar("type") if loc_blk else ""
        loc_id = loc_blk.scalar("id") if loc_blk else ""
        out.setdefault(owner, []).append(
            {
                "queue_id": qid,
                "type": qblk.scalar("type") or "",
                "location_type": loc_type or "",
                "location_id": loc_id or "",
                "item_count": len(item_ids),
                "items": item_ids[:8],
            }
        )
    return out


def _extract_edicts(country: ClausewitzBlock) -> List[str]:
    result: List[str] = []
    edicts = country.get_block("edicts")
    if edicts is None:
        return result
    for item in edicts.anonymous_blocks():
        edict = item.scalar("edict")
        if edict:
            result.append(edict)
    return result


def _extract_str_list(block: Optional[ClausewitzBlock]) -> List[str]:
    if block is None:
        return []
    return [v for _, v in block.entries if isinstance(v, str)]


def _extract_events(country: ClausewitzBlock) -> List[Dict[str, Any]]:
    """Extract ONLY player-visible POIs / event chains.

    Hidden engine ``delayed_event`` timers are intentionally omitted so the AI
    cannot cheat by reading future un-triggered events from the save file.
    """
    items: List[Dict[str, Any]] = []
    events_blk = country.get_block("events")
    if events_blk is not None:
        poi_blk = events_blk.get_block("poi")
        if poi_blk is not None:
            for poi in poi_blk.anonymous_blocks():
                items.append(
                    {
                        "kind": "poi",
                        "id": poi.scalar("id") or "",
                        "name": poi.scalar("name") or "",
                        "desc": poi.scalar("desc") or "",
                        "event_chain": poi.scalar("event_chain") or "",
                    }
                )
    return items


def _extract_intel_map(country: ClausewitzBlock) -> Dict[str, float]:
    """Parse Stellaris 4.x ``intel_manager.intel`` entries."""
    result: Dict[str, float] = {}
    im = country.get_block("intel_manager")
    if im is None:
        return result
    intel_blk = im.get_block("intel")
    if intel_blk is None:
        return result
    for entry in intel_blk.anonymous_blocks():
        cid: Optional[str] = None
        sub: Optional[ClausewitzBlock] = None
        for _k, v in entry.entries:
            if isinstance(v, str) and cid is None:
                cid = v
            elif isinstance(v, ClausewitzBlock) and sub is None:
                sub = v
        if cid is not None and sub is not None:
            val = sub.scalar("intel")
            if val is not None:
                result[cid] = _float(val)
    return result


def _extract_tech_state(country: ClausewitzBlock) -> tuple[List[str], Dict[str, List[str]], Dict[str, Any]]:
    ts = country.get_block("tech_status")
    if ts is None:
        return [], {}, {}
    researched = [v for v in ts.get_all("technology") if isinstance(v, str)]
    alternatives: Dict[str, List[str]] = {}
    alt_blk = ts.get_block("alternatives")
    if alt_blk is not None:
        for area in ("physics", "society", "engineering"):
            ab = alt_blk.get_block(area)
            if ab is not None:
                alternatives[area] = _extract_str_list(ab)
    current: Dict[str, Any] = {}
    for area in ("physics_queue", "society_queue", "engineering_queue"):
        qb = ts.get_block(area)
        if qb is not None:
            anons = qb.anonymous_blocks()
            if anons:
                current[area.replace("_queue", "")] = {
                    "technology": anons[0].scalar("technology") or "",
                    "progress": _float(anons[0].scalar("progress")),
                }
    return researched, alternatives, current


def _extract_planet_4x_or_3x(
    planet_id: str,
    planet_block: ClausewitzBlock,
    owner_id: str,
    colony_block: Optional[ClausewitzBlock],
    colony_id: Optional[str],
    buildings_db: Optional[ClausewitzBlock],
    districts_db: Optional[ClausewitzBlock],
    zones_db: Optional[ClausewitzBlock],
    localisation: Optional[Localisation],
) -> Planet:
    coord = planet_block.get_block("coordinate")
    system_id = coord.scalar("origin") if coord is not None else None
    if system_id == "4294967295":
        system_id = None

    src = colony_block if colony_block is not None else planet_block

    designation_key = (
        src.scalar("final_designation")
        or src.scalar("designation")
        or planet_block.scalar("final_designation")
        or "unassigned"
    )
    designation = DESIGNATION_ALIASES.get(designation_key, designation_key)

    # Buildings: 3.x stores building IDs directly on planet; 4.x stores them in colony.buildings_cache
    # (and optionally inside inline zone_slots/zones for older or synthetic saves).
    building_types: List[str] = []
    seen_bldg_ids: Set[str] = set()

    def _collect_bldg_ids(blk: Optional[ClausewitzBlock]) -> None:
        if blk is None:
            return
        for _, v in blk.entries:
            if isinstance(v, str) and v not in seen_bldg_ids:
                seen_bldg_ids.add(v)
                b_obj = buildings_db.get_block(v) if buildings_db else None
                if b_obj is not None:
                    b_type = b_obj.scalar("type")
                    if b_type:
                        building_types.append(b_type)

    _collect_bldg_ids(planet_block.get_block("buildings"))
    if colony_block is not None:
        _collect_bldg_ids(colony_block.get_block("buildings"))
        _collect_bldg_ids(colony_block.get_block("buildings_cache"))
        zs_blk = colony_block.get_block("zone_slots")
        if zs_blk is not None and zones_db is not None:
            for _, zid in zs_blk.entries:
                if isinstance(zid, str):
                    z_obj = zones_db.get_block(zid)
                    if z_obj is not None:
                        _collect_bldg_ids(z_obj.get_block("buildings"))

    # Districts: 3.x stores repeated `district="district_city"`; 4.x stores IDs in colony.districts={...}
    # where each districts.<id> entry has `type` and `level` (count).
    district_counts: Counter[str] = Counter()
    for val in planet_block.get_all("district"):
        if isinstance(val, str):
            district_counts[val] += 1

    if colony_block is not None and districts_db is not None:
        d_blk = colony_block.get_block("districts")
        if d_blk is not None:
            for _, did in d_blk.entries:
                if not isinstance(did, str):
                    continue
                d_obj = districts_db.get_block(did)
                if d_obj is None:
                    continue
                dtype = d_obj.scalar("type")
                if dtype:
                    level = max(1, _int(d_obj.scalar("level"), 1))
                    district_counts[dtype] += level
                z_blk = d_obj.get_block("zones")
                if z_blk is not None and zones_db is not None:
                    for _, zid in z_blk.entries:
                        if not isinstance(zid, str):
                            continue
                        z_obj = zones_db.get_block(zid)
                        if z_obj is not None:
                            _collect_bldg_ids(z_obj.get_block("buildings"))

    num_pops = _int(src.get("num_sapient_pops") or src.get("num_pops"))
    employable = _int(src.get("employable_pops"))
    auto_blk = colony_block.get_block("automation") if colony_block is not None else None
    automated = (
        auto_blk.scalar("enabled") == "yes"
        if auto_blk is not None
        else planet_block.scalar("automated_development") == "yes"
    )

    produces = _flat_resources(src.get_block("produces")) if colony_block is not None else {}
    upkeep = _flat_resources(src.get_block("upkeep")) if colony_block is not None else {}

    notes = [f"raw_designation={designation_key}"]
    bq = planet_block.get("build_queue")
    if bq:
        notes.append(f"build_queue={bq}")
    last_b = colony_block.scalar("last_building_changed") if colony_block is not None else None
    if last_b:
        notes.append(f"last_building={last_b}")

    return Planet(
        id=planet_id,
        name=_resolve_name(planet_block.get_block("name"), localisation, f"planet_{planet_id}"),
        owner_id=owner_id,
        designation=designation,
        buildings=building_types,
        districts=dict(district_counts),
        stability=_float(src.get("stability"), 0.0),
        open_jobs=max(0, employable - num_pops),
        free_housing=_int(src.get("free_housing")),
        planet_class=planet_block.scalar("planet_class") or "",
        size=_int(planet_block.get("planet_size")),
        crime=_float(src.get("crime")),
        amenities=_float(src.get("amenities")),
        free_amenities=_float(src.get("free_amenities")),
        total_housing=_int(src.get("total_housing")),
        num_pops=num_pops,
        employable_pops=employable,
        automated_development=automated,
        notes=notes,
        system_id=system_id,
        colony_id=colony_id,
        produces=produces,
        upkeep=upkeep,
        ascension_tier=_int(src.get("ascension_tier")),
    )


def _extract_trade_deals(root: ClausewitzBlock) -> Dict[str, TradeDeal]:
    td_root = root.get_block("trade_deal")
    if td_root is None:
        return {}
    deals: Dict[str, TradeDeal] = {}
    for deal_id, deal_blk in td_root.entries:
        if deal_id is None or not isinstance(deal_blk, ClausewitzBlock):
            continue
        first = deal_blk.get_block("first") or ClausewitzBlock()
        second = deal_blk.get_block("second") or ClausewitzBlock()
        c1 = first.scalar("country") or ""
        c2 = second.scalar("country") or ""
        if not c1 or not c2:
            continue
        deals[deal_id] = TradeDeal(
            id=deal_id,
            first_country=c1,
            second_country=c2,
            first_monthly=_flat_resources(first.get_block("monthly_resources")),
            second_monthly=_flat_resources(second.get_block("monthly_resources")),
            first_instant=_flat_resources(first.get_block("instant_resources")),
            second_instant=_flat_resources(second.get_block("instant_resources")),
            date=deal_blk.scalar("date") or "",
            length=_int(deal_blk.scalar("length")),
        )
    return deals


def _extract_systems(
    root: ClausewitzBlock,
    localisation: Optional[Localisation],
) -> Dict[str, StarSystem]:
    go_root = root.get_block("galactic_object")
    if go_root is None:
        return {}

    starbase_owner_by_sys: Dict[str, str] = {}
    sb_mgr = root.get_block("starbase_mgr")
    if sb_mgr is not None:
        sbs = sb_mgr.get_block("starbases")
        if sbs is not None:
            for _, sb in sbs.entries:
                if not isinstance(sb, ClausewitzBlock):
                    continue
                sys_id = sb.scalar("system")
                owner = sb.scalar("owner")
                if sys_id and owner:
                    starbase_owner_by_sys[sys_id] = owner

    # Stellaris 4.x also maps system ownership via galactic_object.<id>.starbase -> starbase_mgr.starbases.<sb_id>
    sbs_block = sb_mgr.get_block("starbases") if sb_mgr is not None else None
    planet_map = (root.get_block("planets") or ClausewitzBlock()).get_block("planet") or ClausewitzBlock()

    systems: Dict[str, StarSystem] = {}
    for sys_id, sys_blk in go_root.entries:
        if sys_id is None or not isinstance(sys_blk, ClausewitzBlock):
            continue
        coord = sys_blk.get_block("coordinate") or ClausewitzBlock()
        hl_blk = sys_blk.get_block("hyperlane")
        hyperlanes: List[str] = []
        if hl_blk is not None:
            for h in hl_blk.anonymous_blocks():
                to = h.scalar("to")
                if to is not None:
                    hyperlanes.append(to)
        bypasses = _extract_str_list(sys_blk.get_block("bypasses"))
        planet_ids = [v for v in sys_blk.get_all("planet") if isinstance(v, str)]
        flags_blk = sys_blk.get_block("flags")
        flags = list(flags_blk.keys()) if flags_blk is not None else []
        claims: List[Dict[str, Any]] = []
        claims_blk = sys_blk.get_block("claims")
        if claims_blk is not None:
            for cl in claims_blk.anonymous_blocks():
                owner_cl = cl.scalar("owner")
                if owner_cl:
                    claims.append(
                        {
                            "owner": owner_cl,
                            "date": cl.scalar("date") or "",
                            "claims": _int(cl.scalar("claims"), 1),
                        }
                    )
        owner = starbase_owner_by_sys.get(sys_id)
        if not owner and sbs_block is not None:
            sb_id = sys_blk.scalar("starbase")
            if not sb_id or sb_id == "4294967295":
                sbs_list = sys_blk.get_block("starbases")
                if sbs_list is not None:
                    for _, cand in sbs_list.entries:
                        if isinstance(cand, str) and cand != "4294967295":
                            sb_id = cand
                            break
            if sb_id and sb_id != "4294967295":
                sb_obj = sbs_block.get_block(sb_id)
                if sb_obj is not None:
                    owner = sb_obj.scalar("owner")
        if not owner and planet_ids:
            # In 4.x, primary star's controller matches the system starbase owner
            star_blk = planet_map.get_block(planet_ids[0])
            if star_blk is not None:
                ctrl = star_blk.scalar("controller") or star_blk.scalar("owner")
                if ctrl and ctrl != "4294967295":
                    owner = ctrl
        systems[sys_id] = StarSystem(
            id=sys_id,
            name=_resolve_name(sys_blk.get_block("name"), localisation, f"system_{sys_id}"),
            x=_float(coord.scalar("x")),
            y=_float(coord.scalar("y")),
            star_class=sys_blk.scalar("star_class") or "",
            owner_id=owner,
            hyperlanes=hyperlanes,
            bypasses=bypasses,
            planet_ids=planet_ids,
            flags=flags,
            claims=claims,
        )
    return systems


def _extract_fleets(
    root: ClausewitzBlock,
    localisation: Optional[Localisation],
) -> Dict[str, FleetInfo]:
    fl_root = root.get_block("fleet")
    if fl_root is None:
        return {}
    fleets: Dict[str, FleetInfo] = {}
    for fid, fblk in fl_root.entries:
        if fid is None or not isinstance(fblk, ClausewitzBlock):
            continue
        ships_blk = fblk.get_block("ships")
        ship_count = len(ships_blk.entries) if ships_blk is not None else 0
        movement = fblk.get_block("movement_manager")
        sys_id = None
        if movement is not None:
            coord = movement.get_block("coordinate")
            if coord is not None:
                o = coord.scalar("origin")
                if o and o != "4294967295":
                    sys_id = o
        if sys_id is None:
            combat = fblk.get_block("combat")
            if combat is not None:
                coord = combat.get_block("coordinate")
                if coord is not None:
                    o = coord.scalar("origin")
                    if o and o != "4294967295":
                        sys_id = o
        fleets[fid] = FleetInfo(
            id=fid,
            name=_resolve_name(fblk.get_block("name"), localisation, f"fleet_{fid}"),
            owner_id=fblk.scalar("owner") or "",
            system_id=sys_id,
            ship_count=ship_count,
            military_power=_float(fblk.scalar("military_power")),
            is_civilian=fblk.scalar("civilian") == "yes",
            stance=fblk.scalar("fleet_stance") or "",
            ground_support_stance=fblk.scalar("ground_support_stance") or "",
            ship_class=fblk.scalar("ship_class") or "",
        )
    return fleets


def _extract_galactic_community(root: ClausewitzBlock) -> Dict[str, Any]:
    gc = root.get_block("galactic_community")
    if gc is None:
        return {}
    members = _extract_str_list(gc.get_block("members"))
    council = _extract_str_list(gc.get_block("council"))
    passed: List[str] = []
    for key in ("passed_resolutions", "resolution_passed"):
        blk = gc.get_block(key)
        if blk is not None:
            passed.extend(_extract_str_list(blk))
    proposed: List[Dict[str, Any]] = []
    prop_blk = gc.get_block("proposed_resolutions") or gc.get_block("resolutions")
    if prop_blk is not None:
        for _, item in prop_blk.entries:
            if isinstance(item, ClausewitzBlock):
                rtype = item.scalar("type") or item.scalar("resolution") or ""
                if not rtype:
                    continue
                proposed.append(
                    {
                        "type": rtype,
                        "proposer": item.scalar("proposer") or item.scalar("country") or "",
                        "target": item.scalar("target") or "",
                        "supporters": _extract_str_list(item.get_block("supporters")),
                        "opposers": _extract_str_list(item.get_block("opposers")),
                    }
                )
    senate_floor = gc.get_block("senate_floor")
    floor_info: Dict[str, Any] = {}
    if senate_floor is not None:
        floor_info = {
            "type": senate_floor.scalar("type") or "",
            "proposer": senate_floor.scalar("proposer") or "",
            "days_left": _int(senate_floor.scalar("days_left") or senate_floor.scalar("timer")),
            "supporters": _extract_str_list(senate_floor.get_block("supporters")),
            "opposers": _extract_str_list(senate_floor.get_block("opposers")),
        }
    ef_blk = gc.get_block("emergency_fund")
    return {
        "formed": bool(members or gc.scalar("formed") == "yes" or passed or proposed),
        "election": _int(gc.scalar("election")),
        "could_end_senate_session": gc.scalar("could_end_senate_session") == "yes",
        "custodian": gc.scalar("custodian") or "",
        "emperor": gc.scalar("emperor") or "",
        "members": members,
        "council": council,
        "passed_resolutions": passed,
        "proposed_resolutions": proposed,
        "senate_floor": floor_info,
        "emergency_fund": (
            {
                "balance": _float(ef_blk.scalar("balance")),
                "contribution_rate": _float(ef_blk.scalar("contribution_rate")),
                "is_active": ef_blk.scalar("is_active") == "yes",
            }
            if ef_blk is not None
            else {}
        ),
    }


def _extract_federations(
    root: ClausewitzBlock,
    localisation: Optional[Localisation],
) -> Dict[str, Dict[str, Any]]:
    fed_root = root.get_block("federation")
    if fed_root is None:
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for fid, fblk in fed_root.entries:
        if fid is None or not isinstance(fblk, ClausewitzBlock):
            continue
        prog = fblk.get_block("federation_progression") or ClausewitzBlock()
        laws_blk = prog.get_block("laws")
        laws = (
            {k: v for k, v in laws_blk.entries if k and isinstance(v, str)}
            if laws_blk is not None
            else {}
        )
        perks: List[str] = []
        perks_blk = prog.get_block("perks")
        if perks_blk is not None:
            for item in perks_blk.anonymous_blocks():
                pt = item.scalar("type")
                if pt:
                    perks.append(pt)
        members = _extract_str_list(fblk.get_block("members"))
        associates = _extract_str_list(fblk.get_block("associates"))
        out[fid] = {
            "id": fid,
            "name": _resolve_name(fblk.get_block("name"), localisation, f"federation_{fid}"),
            "type": prog.scalar("federation_type") or fblk.scalar("federation_type") or "",
            "level": _int(prog.scalar("levels"), 1),
            "experience": _float(prog.scalar("experience")),
            "cohesion": _float(prog.scalar("cohesion")),
            "leader": fblk.scalar("leader") or "",
            "members": members,
            "associates": associates,
            "laws": laws,
            "perks": perks,
            "succession_type": prog.scalar("succession_type") or "",
            "succession_term": prog.scalar("succession_term") or "",
            "start_date": fblk.scalar("start_date") or "",
        }
    return out


def _extract_agreements(root: ClausewitzBlock) -> List[Dict[str, Any]]:
    top = root.get_block("agreements")
    if top is None:
        return []
    sub = top.get_block("agreements") or top
    out: List[Dict[str, Any]] = []
    for aid, ablk in sub.entries:
        if aid is None or not isinstance(ablk, ClausewitzBlock):
            continue
        owner = ablk.scalar("owner") or ""
        target = ablk.scalar("target") or ""
        if not owner and not target:
            continue
        term_blk = ablk.get_block("term_data") or ClausewitzBlock()
        discrete = term_blk.get_block("discrete_terms")
        terms: Dict[str, str] = {}
        if discrete is not None:
            for item in discrete.anonymous_blocks():
                tk = item.scalar("key")
                tv = item.scalar("value")
                if tk and tv:
                    terms[tk] = tv
        out.append(
            {
                "id": aid,
                "owner": owner,
                "target": target,
                "preset": ablk.scalar("preset") or "",
                "loyalty": _float(ablk.scalar("loyalty")),
                "start_date": ablk.scalar("start_date") or "",
                "terms": terms,
            }
        )
    return out


def _extract_starbases(
    root: ClausewitzBlock,
    all_fleets: Dict[str, FleetInfo],
    fleet_owner_by_id: Dict[str, str],
    systems: Dict[str, StarSystem],
) -> Dict[str, List[Dict[str, Any]]]:
    sb_mgr = root.get_block("starbase_mgr")
    sbs = sb_mgr.get_block("starbases") if sb_mgr is not None else None
    if sbs is None:
        return {}

    # Build reverse map from galactic_object.<sys_id>.starbases
    sb_to_sys: Dict[str, str] = {}
    go_root = root.get_block("galactic_object")
    if go_root is not None:
        for sys_id, sys_blk in go_root.entries:
            if sys_id is None or not isinstance(sys_blk, ClausewitzBlock):
                continue
            sb_single = sys_blk.scalar("starbase")
            if sb_single and sb_single != "4294967295":
                sb_to_sys[sb_single] = sys_id
            sb_list = sys_blk.get_block("starbases")
            if sb_list is not None:
                for _, cand in sb_list.entries:
                    if isinstance(cand, str) and cand != "4294967295":
                        sb_to_sys[cand] = sys_id

    by_owner: Dict[str, List[Dict[str, Any]]] = {}
    for sb_id, sb_blk in sbs.entries:
        if sb_id is None or not isinstance(sb_blk, ClausewitzBlock):
            continue
        station_id = sb_blk.scalar("station") or ""
        fleet = all_fleets.get(station_id) if station_id else None
        sys_id = (
            sb_blk.scalar("system")
            or sb_to_sys.get(sb_id)
            or (fleet.system_id if fleet else None)
            or ""
        )
        owner = (
            sb_blk.scalar("owner")
            or (fleet_owner_by_id.get(station_id) if station_id else "")
            or (fleet.owner_id if fleet else "")
            or (systems[sys_id].owner_id if sys_id in systems and systems[sys_id].owner_id else "")
        )
        if sys_id in systems and owner and not systems[sys_id].owner_id:
            systems[sys_id].owner_id = owner
        mods_blk = sb_blk.get_block("modules")
        modules = [v for _, v in mods_blk.entries if isinstance(v, str)] if mods_blk else []
        bld_blk = sb_blk.get_block("buildings")
        buildings = [v for _, v in bld_blk.entries if isinstance(v, str)] if bld_blk else []
        row = {
            "id": sb_id,
            "system_id": sys_id,
            "system_name": systems[sys_id].name if sys_id in systems else "",
            "owner_id": owner,
            "level": sb_blk.scalar("level") or "",
            "type": sb_blk.scalar("type") or "",
            "modules": modules,
            "buildings": buildings,
            "build_queue": sb_blk.scalar("build_queue") or "",
            "shipyard_build_queue": sb_blk.scalar("shipyard_build_queue") or "",
            "station_fleet_id": station_id,
        }
        if owner:
            by_owner.setdefault(owner, []).append(row)
    return by_owner


def _extract_fleet_templates(
    root: ClausewitzBlock,
    all_fleets: Dict[str, FleetInfo],
    fleet_owner_by_id: Dict[str, str],
) -> Dict[str, List[Dict[str, Any]]]:
    ft_root = root.get_block("fleet_template")
    if ft_root is None:
        return {}
    by_owner: Dict[str, List[Dict[str, Any]]] = {}
    for tid, tblk in ft_root.entries:
        if tid is None or not isinstance(tblk, ClausewitzBlock):
            continue
        fid = tblk.scalar("fleet") or ""
        owner = fleet_owner_by_id.get(fid, "") or (all_fleets[fid].owner_id if fid in all_fleets else "")
        if not owner:
            continue
        designs: List[Dict[str, Any]] = []
        ftd = tblk.get_block("fleet_template_design")
        if ftd is not None:
            for item in ftd.anonymous_blocks():
                impl = item.get_block("ship_design_implementation")
                designs.append(
                    {
                        "design": impl.scalar("design") if impl else "",
                        "upgrade": impl.scalar("upgrade") if impl else "",
                        "count": _int(item.scalar("count"), 1),
                    }
                )
        hb = tblk.get_block("home_base")
        orb = hb.get_block("orbitable") if hb else None
        home_sb = orb.scalar("starbase") if orb else ""
        all_q = tblk.get_block("all_queued")
        queued_count = len(all_q.entries) if all_q else 0
        by_owner.setdefault(owner, []).append(
            {
                "id": tid,
                "fleet_id": fid,
                "fleet_name": all_fleets[fid].name if fid in all_fleets else "",
                "home_starbase_id": home_sb or "",
                "fleet_size": _int(tblk.scalar("fleet_size")),
                "queued_count": queued_count,
                "designs": designs,
            }
        )
    return by_owner


def _extract_archaeological_sites(
    root: ClausewitzBlock,
    planet_map: ClausewitzBlock,
    systems: Dict[str, StarSystem],
    localisation: Optional[Localisation],
) -> List[Dict[str, Any]]:
    top = root.get_block("archaeological_sites")
    if top is None:
        return []
    sites_blk = top.get_block("sites") or top
    out: List[Dict[str, Any]] = []
    for sid, sblk in sites_blk.entries:
        if sid is None or not isinstance(sblk, ClausewitzBlock):
            continue
        loc = sblk.get_block("location")
        loc_id = loc.scalar("id") if loc else ""
        sys_id = ""
        if loc_id:
            pblk = planet_map.get_block(loc_id)
            if pblk is not None:
                coord = pblk.get_block("coordinate")
                if coord is not None:
                    origin = coord.scalar("origin") or ""
                    if origin and origin != "4294967295":
                        sys_id = origin
        stype = sblk.scalar("type") or ""
        label = localisation.resolve(stype, stype) if localisation else stype
        last_exc = sblk.scalar("last_excavator_country") or ""
        if last_exc == "4294967295":
            last_exc = ""
        exc_fleet = sblk.scalar("excavator_fleet") or ""
        if exc_fleet == "4294967295":
            exc_fleet = ""
        out.append(
            {
                "id": sid,
                "type": stype,
                "label": label or stype,
                "location_planet_id": loc_id or "",
                "system_id": sys_id,
                "system_name": systems[sys_id].name if sys_id in systems else "",
                "index": _int(sblk.scalar("index")),
                "clues": _int(sblk.scalar("clues")),
                "days_left": _int(sblk.scalar("days_left")),
                "difficulty": _int(sblk.scalar("difficulty")),
                "last_excavator_country": last_exc,
                "excavator_fleet": exc_fleet,
                "visible_to": _extract_str_list(sblk.get_block("visible_to")),
            }
        )
    return out


def _extract_astral_rifts(
    root: ClausewitzBlock,
    systems: Dict[str, StarSystem],
    localisation: Optional[Localisation],
) -> List[Dict[str, Any]]:
    top = root.get_block("astral_rifts")
    if top is None:
        return []
    rifts_blk = top.get_block("rifts")
    if rifts_blk is None:
        return []
    out: List[Dict[str, Any]] = []
    for rid, rblk in rifts_blk.entries:
        if rid is None or not isinstance(rblk, ClausewitzBlock):
            continue
        loc = rblk.get_block("location") or rblk.get_block("coordinate")
        sys_id = (loc.scalar("origin") or loc.scalar("system") or "") if loc else ""
        if sys_id == "4294967295":
            sys_id = ""
        rtype = rblk.scalar("type") or rblk.scalar("event_pool") or ""
        label = localisation.resolve(rtype, rtype) if localisation else rtype
        owner = rblk.scalar("owner") or rblk.scalar("explorer_country") or ""
        if owner == "4294967295":
            owner = ""
        out.append(
            {
                "id": rid,
                "type": rtype,
                "label": label or rtype,
                "system_id": sys_id,
                "system_name": systems[sys_id].name if sys_id in systems else "",
                "owner": owner,
                "stage": _int(rblk.scalar("stage") or rblk.scalar("index")),
                "difficulty": _int(rblk.scalar("difficulty")),
                "visible_to": _extract_str_list(rblk.get_block("visible_to")),
            }
        )
    return out


def _extract_wars(root: ClausewitzBlock, localisation: Optional[Localisation]) -> List[Dict[str, Any]]:
    war_root = root.get_block("war")
    if war_root is None:
        return []
    wars: List[Dict[str, Any]] = []
    for wid, wblk in war_root.entries:
        if wid is None or not isinstance(wblk, ClausewitzBlock):
            continue
        attackers: List[str] = []
        atk_blk = wblk.get_block("attackers")
        if atk_blk is not None:
            for item in atk_blk.anonymous_blocks():
                cid = item.scalar("country")
                if cid:
                    attackers.append(cid)
        defenders: List[str] = []
        def_blk = wblk.get_block("defenders")
        if def_blk is not None:
            for item in def_blk.anonymous_blocks():
                cid = item.scalar("country")
                if cid:
                    defenders.append(cid)
        wars.append(
            {
                "id": wid,
                "name": _resolve_name(wblk.get_block("name"), localisation, f"war_{wid}"),
                "start_date": wblk.scalar("start_date") or "",
                "attacker_war_exhaustion": _float(wblk.scalar("attacker_war_exhaustion")),
                "defender_war_exhaustion": _float(wblk.scalar("defender_war_exhaustion")),
                "attackers": attackers,
                "defenders": defenders,
            }
        )
    return wars


def game_state_from_save(
    save: SaveFile,
    localisation: Optional[Localisation] = None,
) -> GameState:
    root = save.gamestate
    version = root.get("version") or save.meta.get("version") or ""
    date = root.get("date") or save.meta.get("date") or ""
    tick = _int(root.get("tick"))
    cheated = root.scalar("cheated_on_save") == "yes"

    player_country: Optional[str] = None
    player = root.get_block("player")
    if player is not None:
        anonymous = player.anonymous_blocks()
        if anonymous:
            player_country = anonymous[0].scalar("country")
        else:
            player_country = player.scalar("country")

    countries = root.get_block("country") or ClausewitzBlock()
    planet_map = (root.get_block("planets") or ClausewitzBlock()).get_block("planet") or ClausewitzBlock()
    colony_map = root.get_block("colony") or ClausewitzBlock()
    buildings_db = root.get_block("buildings") or ClausewitzBlock()
    districts_db = root.get_block("districts") or ClausewitzBlock()
    zones_db = root.get_block("zones") or ClausewitzBlock()
    council_pos_top = root.get_block("council_positions")
    council_positions_db = (
        (council_pos_top.get_block("council_positions") or council_pos_top)
        if council_pos_top is not None
        else None
    )
    focus_db = root.get_block("focus_cards")
    fc_top = root.get_block("first_contacts")
    fc_db = (fc_top.get_block("contacts") or fc_top) if fc_top is not None else None

    # Pre-index fleet ownership from country.fleets_manager.owned_fleets (4.6.2 omits fleet.owner).
    fleet_owner_by_id: Dict[str, str] = {}
    for cid, cblk in countries.entries:
        if cid is None or not isinstance(cblk, ClausewitzBlock):
            continue
        fm = cblk.get_block("fleets_manager")
        of = fm.get_block("owned_fleets") if fm is not None else None
        if of is None:
            continue
        for entry in of.anonymous_blocks():
            fid = entry.scalar("fleet")
            if fid:
                fleet_owner_by_id[fid] = cid

    systems = _extract_systems(root, localisation)

    # Extract megastructures & habitable planets (colonized + uncolonized) per system
    habitable_classes = {
        "pc_continental", "pc_ocean", "pc_tropical",
        "pc_desert", "pc_arid", "pc_savannah",
        "pc_tundra", "pc_arctic", "pc_alpine",
        "pc_gaia", "pc_relic", "pc_ringworld_habitable",
        "pc_habitat", "pc_city", "pc_nuked",
        "pc_hive", "pc_machine", "pc_ocean_paradise",
    }
    mega_blk = root.get_block("megastructures")
    if mega_blk is not None:
        for mid, mobj in mega_blk.entries:
            if mid is None or not isinstance(mobj, ClausewitzBlock):
                continue
            mtype = mobj.scalar("type") or ""
            if not mtype:
                continue
            coord = mobj.get_block("coordinate")
            origin_sid = coord.scalar("origin") if coord is not None else None
            if origin_sid and origin_sid in systems:
                mowner = mobj.scalar("owner") or ""
                if mowner == "4294967295":
                    mowner = ""
                label = localisation.resolve(mtype, mtype) if localisation else mtype
                systems[origin_sid].megastructures.append(
                    {
                        "id": mid,
                        "type": mtype,
                        "label": label or mtype,
                        "owner_id": mowner,
                        "planet_id": (mobj.scalar("planet") or "") if mobj.scalar("planet") != "4294967295" else "",
                    }
                )
    for sys_obj in systems.values():
        for pid in sys_obj.planet_ids:
            pobj = planet_map.get_block(pid)
            if pobj is None:
                continue
            pclass = pobj.scalar("planet_class") or ""
            if pclass not in habitable_classes:
                continue
            col_id = pobj.scalar("colony") or ""
            if col_id == "4294967295":
                col_id = ""
            powner = pobj.scalar("owner") or pobj.scalar("controller") or ""
            if powner == "4294967295":
                powner = ""
            is_colonized = bool(col_id and col_id in colony_map)
            pname = _resolve_name(pobj.get_block("name"), localisation, f"planet_{pid}")
            plabel = localisation.resolve(pclass, pclass) if localisation else pclass
            sys_obj.habitable_planets.append(
                {
                    "id": pid,
                    "name": pname,
                    "planet_class": pclass,
                    "planet_class_label": plabel or pclass,
                    "size": _int(pobj.scalar("planet_size")),
                    "colonized": is_colonized,
                    "owner_id": powner if is_colonized else "",
                }
            )

    trade_deals = _extract_trade_deals(root)
    all_fleets = _extract_fleets(root, localisation)
    for fid, fobj in all_fleets.items():
        if not fobj.owner_id and fid in fleet_owner_by_id:
            fobj.owner_id = fleet_owner_by_id[fid]
    wars = _extract_wars(root, localisation)
    galactic_community = _extract_galactic_community(root)
    federations = _extract_federations(root, localisation)
    agreements = _extract_agreements(root)
    starbases_by_owner = _extract_starbases(root, all_fleets, fleet_owner_by_id, systems)
    fleet_templates_by_owner = _extract_fleet_templates(root, all_fleets, fleet_owner_by_id)
    archaeological_sites = _extract_archaeological_sites(root, planet_map, systems, localisation)
    astral_rifts = _extract_astral_rifts(root, systems, localisation)
    situations_by_country = _extract_situations_by_country(root, localisation)
    queues_by_owner = _extract_build_queues_by_owner(root)
    leaders_by_country = _extract_leaders_by_country(root, localisation)
    factions_by_country = _extract_factions_by_country(root, localisation)
    market_by_country = _extract_market_trades_by_country(root)

    # Index owned fleets by country from country.fleets_manager.owned_fleets or fleet.owner
    # and attach fleets to star systems.
    for fleet in all_fleets.values():
        if fleet.system_id and fleet.system_id in systems:
            systems[fleet.system_id].fleet_ids.append(fleet.id)

    empires: Dict[str, Empire] = {}
    for country_id, country in countries.entries:
        if country_id is None or not isinstance(country, ClausewitzBlock):
            continue

        name = _resolve_name(country.get_block("name"), localisation, f"empire_{country_id}")
        government = country.get_block("government") or ClausewitzBlock()
        ethics = _extract_ethics(country)
        civics = _extract_str_list(government.get_block("civics"))
        origin = government.scalar("origin") or ""
        personality = country.scalar("personality") or ""
        country_type = country.scalar("type") or "default"

        owned_planets: Dict[str, Planet] = {}
        owned_block = country.get_block("owned_planets")
        if owned_block is not None:
            for key, value in owned_block.entries:
                if not isinstance(value, str):
                    continue
                raw_id = value
                # In Stellaris 4.x, country.owned_planets holds colony IDs whose
                # carrier.reference points to the real planets.planet.<id>.
                colony_block = colony_map.get_block(raw_id)
                colony_id: Optional[str] = None
                real_planet_id = raw_id
                if colony_block is not None:
                    colony_id = raw_id
                    carrier = colony_block.get_block("carrier")
                    if carrier is not None:
                        ref = carrier.scalar("reference")
                        if ref:
                            real_planet_id = ref
                planet_block = planet_map.get_block(real_planet_id)
                if planet_block is None:
                    continue
                if colony_block is None:
                    linked_col = planet_block.scalar("colony")
                    if linked_col:
                        cand_col = colony_map.get_block(linked_col)
                        if cand_col is not None:
                            colony_block = cand_col
                            colony_id = linked_col
                p = _extract_planet_4x_or_3x(
                    real_planet_id,
                    planet_block,
                    country_id,
                    colony_block,
                    colony_id,
                    buildings_db,
                    districts_db,
                    zones_db,
                    localisation,
                )
                owned_planets[real_planet_id] = p
                # Infer system ownership from owned colonies when starbase_mgr is absent
                if p.system_id and p.system_id in systems and not systems[p.system_id].owner_id:
                    systems[p.system_id].owner_id = country_id

        capital_raw = country.scalar("capital")
        capital_planet_id = capital_raw
        if capital_raw:
            cap_col = colony_map.get_block(capital_raw)
            if cap_col is not None:
                cap_carrier = cap_col.get_block("carrier")
                if cap_carrier is not None and cap_carrier.scalar("reference"):
                    capital_planet_id = cap_carrier.scalar("reference")

        budget = country.get_block("budget") or ClausewitzBlock()
        current = budget.get_block("current_month") or budget.get_block("last_month") or ClausewitzBlock()
        monthly_balance = _aggregate_resources(current.get_block("balance"))
        monthly_income = _aggregate_resources(current.get_block("income"))
        monthly_expenses = _aggregate_resources(current.get_block("expenses"))

        modules = country.get_block("modules") or ClausewitzBlock()
        econ_mod = modules.get_block("standard_economy_module") or ClausewitzBlock()
        stockpiles = _flat_resources(econ_mod.get_block("resources"))

        diplo_mod = modules.get_block("standard_diplomacy_module") or ClausewitzBlock()
        rivals = _extract_str_list(diplo_mod.get_block("rivals"))
        casus_belli: List[Dict[str, Any]] = []
        cb_blk = diplo_mod.get_block("casus_belli")
        if cb_blk is not None:
            for cb in cb_blk.anonymous_blocks():
                casus_belli.append(
                    {
                        "type": cb.scalar("type") or "",
                        "owner": cb.scalar("owner") or "",
                        "country": cb.scalar("country") or "",
                    }
                )

        # Fleets belonging to this country
        empire_fleets: Dict[str, FleetInfo] = {}
        fm = country.get_block("fleets_manager")
        if fm is not None:
            of = fm.get_block("owned_fleets")
            if of is not None:
                for entry in of.anonymous_blocks():
                    fid = entry.scalar("fleet")
                    if fid and fid in all_fleets:
                        fl = all_fleets[fid]
                        if not fl.owner_id:
                            fl.owner_id = country_id
                        empire_fleets[fid] = fl

        trade_deal_ids: List[str] = []
        td_blk = country.get_block("trade_deals")
        if td_blk is not None:
            for entry in td_blk.anonymous_blocks():
                td_id = entry.scalar("trade_deal")
                if td_id and td_id in trade_deals:
                    trade_deal_ids.append(td_id)

        researched_techs, tech_alts, current_research = _extract_tech_state(country)

        metrics = {
            "fleet_size": _float(country.get("fleet_size")),
            "used_naval_capacity": _float(country.get("used_naval_capacity")),
            "empire_size": _float(country.get("empire_size")),
            "military_power": _float(country.get("military_power")),
            "economy_power": _float(country.get("economy_power")),
            "tech_power": _float(country.get("tech_power")),
            "victory_rank": _float(country.get("victory_rank")),
            "victory_score": _float(country.get("victory_score")),
            "num_sapient_pops": _float(country.get("num_sapient_pops") or country.get("num_pops")),
        }

        visited_systems = _extract_str_list(country.get_block("visited_objects"))
        known_hyperlanes = _extract_str_list(country.get_block("hyperlane_systems"))
        visible_fleets = _extract_str_list(country.get_block("sensor_range_fleets"))
        intel_map = _extract_intel_map(country)
        fc_blk = country.get_block("first_contact")
        fc_contacts = fc_blk.get_block("contacts") if fc_blk is not None else None
        fc_count = len(fc_contacts.entries) if fc_contacts is not None else 0

        active_policies, policy_cooldowns = _extract_policies_and_cooldowns(country)
        council_agenda = _extract_council_agenda(country, government, council_positions_db)
        country_situations = situations_by_country.get(country_id, [])
        country_focus = _extract_focus_cards(country, focus_db, localisation)
        incoming_actions = _extract_incoming_actions(country)
        first_contacts = _extract_first_contacts(country_id, country, fc_db, localisation)
        build_queues = queues_by_owner.get(country_id, [])
        ruler_id = country.scalar("ruler") or ""
        c_leaders = []
        for ld in leaders_by_country.get(country_id, []):
            c_leaders.append({**ld, "is_ruler": bool(ruler_id and ld["id"] == ruler_id)})
        c_factions = factions_by_country.get(country_id, [])
        c_market = market_by_country.get(country_id, [])
        trad_cats = _extract_str_list(country.get_block("tradition_categories"))
        c_relics = _extract_str_list(country.get_block("relics"))
        fed_raw = country.scalar("federation")
        fed_id = fed_raw if (fed_raw and fed_raw != "4294967295") else None
        diplo_weight = _float(country.get("diplo_weight") or country.get("diplomatic_weight"))
        c_starbases = starbases_by_owner.get(country_id, [])
        c_templates = fleet_templates_by_owner.get(country_id, [])
        c_agreements = [
            ag for ag in agreements if ag.get("owner") == country_id or ag.get("target") == country_id
        ]
        c_arch_sites = [
            s for s in archaeological_sites
            if country_id in (s.get("visible_to") or [])
            or s.get("last_excavator_country") == country_id
        ]
        c_rifts = [
            r for r in astral_rifts
            if country_id in (r.get("visible_to") or [])
            or r.get("owner") == country_id
        ]

        # Attach active planet build queues onto owned Planet objects
        for bq in build_queues:
            if bq.get("type") == "planet":
                pid = str(bq.get("location_id") or "")
                if pid in owned_planets:
                    owned_planets[pid].build_queue_summary.append(
                        f"建造队列：{bq['item_count']} 项进行中"
                    )

        empires[country_id] = Empire(
            id=country_id,
            name=name,
            persona=Persona(
                name=name,
                archetype=personality or "unknown",
                voice="save snapshot",
                values=ethics,
            ),
            planets=owned_planets,
            resources=monthly_balance,
            ethics=ethics,
            government=government.scalar("type") or "",
            authority=government.scalar("authority") or "",
            personality=personality,
            capital_planet_id=capital_planet_id,
            metrics=metrics,
            relations=_relations(country),
            stockpiles=stockpiles,
            monthly_income=monthly_income,
            monthly_expenses=monthly_expenses,
            monthly_balance=monthly_balance,
            civics=civics,
            origin=origin,
            active_policies=active_policies,
            policy_flags=_extract_str_list(country.get_block("policy_flags")),
            edicts=_extract_edicts(country),
            traditions=_extract_str_list(country.get_block("traditions")),
            ascension_perks=_extract_str_list(country.get_block("ascension_perks")),
            researched_techs=researched_techs,
            tech_alternatives=tech_alts,
            current_research=current_research,
            active_events=_extract_events(country),
            situations=country_situations,
            fleets=empire_fleets,
            trade_deal_ids=trade_deal_ids,
            rivals=rivals,
            agreements=c_agreements,
            casus_belli=casus_belli,
            is_ai=(country_id != player_country),
            country_type=country_type,
            starbase_capacity=_int(country.get("starbase_capacity")),
            starbase_capacity_used=_int(country.get("starbase_capacity_used")),
            visited_systems=visited_systems,
            known_hyperlane_systems=known_hyperlanes,
            visible_fleet_ids=visible_fleets,
            intel_by_country=intel_map,
            first_contact_count=fc_count,
            council_agenda=council_agenda,
            policy_cooldowns=policy_cooldowns,
            focus_cards=country_focus,
            incoming_actions=incoming_actions,
            first_contacts=first_contacts,
            build_queues=build_queues,
            tradition_categories=trad_cats,
            relics=c_relics,
            leaders=c_leaders,
            factions=c_factions,
            monthly_market_trades=c_market,
            federation_id=fed_id,
            diplomatic_weight=diplo_weight,
            starbases=c_starbases,
            fleet_templates=c_templates,
            archaeological_sites=c_arch_sites,
            astral_rifts=c_rifts,
        )

    # Mark chokepoints on systems graph
    from .galaxy import annotate_galaxy_topology

    annotate_galaxy_topology(systems)

    return GameState(
        turn=0,
        empires=empires,
        date=date,
        tick=tick,
        player_id=player_country,
        game_version=str(version),
        systems=systems,
        trade_deals=trade_deals,
        wars=wars,
        galactic_community=galactic_community,
        federations=federations,
        agreements=agreements,
        archaeological_sites=archaeological_sites,
        astral_rifts=astral_rifts,
        cheated_on_save=cheated,
    )
