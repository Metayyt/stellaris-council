"""Adapter from a parsed ``.sav`` file to the council's read-only model."""

from __future__ import annotations

from collections import Counter
from typing import Any, Dict, List, Optional

from .localisation import Localisation
from .models import Empire, GameState, Persona, Planet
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
    if name_block is not None:
        key = name_block.scalar("key")
        if key:
            return (localisation.resolve(key, key) if localisation else key) or key
    return fallback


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


def _relations(country: ClausewitzBlock) -> List[Dict[str, Any]]:
    manager = country.get_block("relations_manager")
    if manager is None:
        return []
    result: List[Dict[str, Any]] = []
    for relation in manager.get_all("relation"):
        if not isinstance(relation, ClausewitzBlock):
            continue
        result.append(
            {
                "country": relation.scalar("country"),
                "owner": relation.scalar("owner"),
                "contact": relation.scalar("contact") == "yes",
                "communications": relation.scalar("communications") == "yes",
                "trust": relation.scalar("trust"),
                "opinion": relation.scalar("opinion"),
            }
        )
    return result


def _planet_from_save(
    planet_id: str,
    planet_block: ClausewitzBlock,
    owner_id: str,
    buildings: Optional[ClausewitzBlock],
    localisation: Optional[Localisation],
) -> Planet:
    designation_key = planet_block.scalar("final_designation") or "unassigned"
    designation = DESIGNATION_ALIASES.get(designation_key, designation_key)

    building_ids = [
        value
        for _, value in planet_block.get_block("buildings").entries
        if isinstance(value, str)
    ] if planet_block.get_block("buildings") else []
    building_types: List[str] = []
    for building_id in building_ids:
        building = buildings.get_block(building_id) if buildings else None
        if building is not None:
            building_type = building.scalar("type")
            if building_type:
                building_types.append(building_type)

    district_counts = Counter(
        value
        for value in planet_block.get_all("district")
        if isinstance(value, str)
    )

    num_pops = _int(planet_block.get("num_sapient_pops"))
    employable = _int(planet_block.get("employable_pops"))
    return Planet(
        id=planet_id,
        name=_resolve_name(
            planet_block.get_block("name"),
            localisation,
            f"planet_{planet_id}",
        ),
        owner_id=owner_id,
        designation=designation,
        buildings=building_types,
        districts=dict(district_counts),
        stability=_float(planet_block.get("stability"), 0.0),
        open_jobs=max(0, employable - num_pops),
        free_housing=_int(planet_block.get("free_housing")),
        planet_class=planet_block.scalar("planet_class") or "",
        size=_int(planet_block.get("planet_size")),
        crime=_float(planet_block.get("crime")),
        amenities=_float(planet_block.get("amenities")),
        free_amenities=_float(planet_block.get("free_amenities")),
        total_housing=_int(planet_block.get("total_housing")),
        num_pops=num_pops,
        employable_pops=employable,
        automated_development=planet_block.scalar("automated_development") == "yes",
        notes=[f"raw_designation={designation_key}"]
        + ([f"build_queue={planet_block.get('build_queue')}"] if planet_block.get("build_queue") else []),
    )


def game_state_from_save(
    save: SaveFile,
    localisation: Optional[Localisation] = None,
) -> GameState:
    root = save.gamestate
    version = root.get("version") or save.meta.get("version") or ""
    date = root.get("date") or save.meta.get("date") or ""
    tick = _int(root.get("tick"))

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
    buildings = root.get_block("buildings") or ClausewitzBlock()

    empires: Dict[str, Empire] = {}
    for country_id, country in countries.entries:
        if country_id is None or not isinstance(country, ClausewitzBlock):
            continue

        name = _resolve_name(
            country.get_block("name"),
            localisation,
            f"empire_{country_id}",
        )
        government = country.get_block("government") or ClausewitzBlock()
        ethics = [
            value
            for key, value in (country.get_block("ethos") or ClausewitzBlock()).entries
            if key == "ethic" and isinstance(value, str)
        ]
        personality = country.scalar("personality") or ""

        owned_planets: Dict[str, Planet] = {}
        owned_block = country.get_block("owned_planets")
        if owned_block is not None:
            for key, value in owned_block.entries:
                if key is None and isinstance(value, str):
                    planet_id = value
                elif key is not None and isinstance(value, str):
                    planet_id = value
                else:
                    continue
                planet_block = planet_map.get_block(planet_id)
                if planet_block is None:
                    continue
                owned_planets[planet_id] = _planet_from_save(
                    planet_id,
                    planet_block,
                    country_id,
                    buildings,
                    localisation,
                )

        budget = country.get_block("budget") or ClausewitzBlock()
        current = budget.get_block("current_month") or budget.get_block("last_month") or ClausewitzBlock()
        resources = _aggregate_resources(current.get_block("balance"))

        metrics = {
            "fleet_size": _float(country.get("fleet_size")),
            "used_naval_capacity": _float(country.get("used_naval_capacity")),
            "empire_size": _float(country.get("empire_size")),
            "military_power": _float(country.get("military_power")),
            "economy_power": _float(country.get("economy_power")),
            "tech_power": _float(country.get("tech_power")),
            "victory_rank": _float(country.get("victory_rank")),
            "victory_score": _float(country.get("victory_score")),
        }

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
            resources=resources,
            ethics=ethics,
            government=government.scalar("type") or "",
            authority=government.scalar("authority") or "",
            personality=personality,
            capital_planet_id=country.scalar("capital"),
            metrics=metrics,
            relations=_relations(country),
        )

    return GameState(
        turn=0,
        empires=empires,
        date=date,
        tick=tick,
        player_id=player_country,
        game_version=str(version),
    )
