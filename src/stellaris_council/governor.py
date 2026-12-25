"""Deterministic planetary governance.

This is the "fast loop": no LLM calls, no token cost. It turns a strategic
directive such as "make this a research world" into a small, auditable queue of
game actions. The strategic agent decides *what kind of world*; this module
handles the repetitive parts.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List

from .models import Action, Planet, PlanetDirective


@dataclass(frozen=True)
class DesignationPlan:
    building: str
    district: str
    supporting_building: str = ""


PLAN_RULES: Dict[str, DesignationPlan] = {
    "research_world": DesignationPlan("research_lab", "city", "holo_theatre"),
    "industrial_world": DesignationPlan("foundry", "industrial"),
    "agricultural_world": DesignationPlan("food_processing", "agriculture"),
    "mining_world": DesignationPlan("mineral_purification", "mining"),
    "generator_world": DesignationPlan("energy_grid", "generator"),
    "trade_world": DesignationPlan("commercial_zone", "city"),
    "unity_world": DesignationPlan("holo_theatre", "city"),
    "fortress_world": DesignationPlan("stronghold", "fortress"),
}

STELLARIS_4X_SCRIPT_MAP: Dict[str, Dict[str, str]] = {
    "building": {
        "research_lab": "building_research_lab_1",
        "foundry": "building_foundry_1",
        "alloy_foundry": "building_foundry_1",
        "civilian_industry": "building_factory_1",
        "factory": "building_factory_1",
        "food_processing": "building_food_processing_facility",
        "mineral_purification": "building_mineral_purification_plant",
        "energy_grid": "building_energy_grid",
        "commercial_zone": "building_commercial_zone",
        "holo_theatre": "building_holo_theatres",
        "holo_theatres": "building_holo_theatres",
        "stronghold": "building_stronghold",
        "bureaucratic": "building_bureaucratic_1",
        "autochthon_monument": "building_autochthon_monument",
        "robot_assembly": "building_robot_assembly_plant",
        "gene_clinic": "building_clinic",
        "precinct_house": "building_precinct_house",
        "clone_vats": "building_clone_vats",
        "medical_worker": "building_clinic",
        "temple": "building_temple",
        "sensor_relay": "building_hyper_entertainment_forum",
    },
    "district": {
        "city": "district_city",
        "mining": "district_mining",
        "generator": "district_generator",
        "agriculture": "district_farming",
        "farming": "district_farming",
        "industrial": "district_industrial",
        "fortress": "district_city",
        "nexus": "district_nexus",
        "hive": "district_hive",
        "arcology_housing": "district_arcology_housing",
        "arcology_arms": "district_arcology_arms_industry",
        "arcology_civilian": "district_arcology_civilian_industry",
        "rw_city": "district_rw_city",
        "rw_science": "district_rw_science",
    },
}

_KIND_ALIASES: Dict[str, str] = {
    "queue_building": "building",
    "build_amenity": "building",
    "queue_district": "district",
    "building": "building",
    "district": "district",
}


def resolve_4x_script_id(kind: str, key: str) -> str:
    """Resolve an abstract governor ID (e.g. ``research_lab``) to a Stellaris 4.x script ID."""
    clean_key = (key or "").strip()
    if not clean_key:
        return ""
    norm_kind = _KIND_ALIASES.get((kind or "").strip().lower(), (kind or "").strip().lower())
    # Already a real Clausewitz script identifier.
    if clean_key.startswith(
        (
            "building_",
            "district_",
            "zone_",
            "d_",
            "sb_",
            "sm_",
            "decision_",
            "ship_",
            "starbase_",
        )
    ):
        return clean_key
    table = STELLARIS_4X_SCRIPT_MAP.get(norm_kind, {})
    if clean_key in table:
        return table[clean_key]
    if norm_kind == "building":
        return f"building_{clean_key}"
    if norm_kind == "district":
        return f"district_{clean_key}"
    return clean_key


class PlanetGovernor:
    """Translate one high-level directive into deterministic game actions."""

    def __init__(self, rules: Dict[str, DesignationPlan] | None = None) -> None:
        self.rules = rules or PLAN_RULES

    def decide(self, turn: int, planet: Planet, directive: PlanetDirective) -> List[Action]:
        if directive.empire_id != planet.owner_id:
            raise ValueError(
                f"directive for {directive.empire_id!r} cannot act on planet owned by {planet.owner_id!r}"
            )

        actions: List[Action] = []
        scheduled_buildings: set[str] = set()
        scheduled_districts: set[str] = set()

        def queue_building(name: str, rationale: str) -> None:
            if name in scheduled_buildings or planet.has_building(name):
                return
            scheduled_buildings.add(name)
            actions.append(
                Action(
                    turn=turn,
                    empire_id=planet.owner_id,
                    kind="queue_building",
                    planet_id=planet.id,
                    payload={"building": name},
                    rationale=rationale,
                    actor="governor",
                )
            )

        def queue_district(name: str, rationale: str) -> None:
            if name in scheduled_districts:
                return
            scheduled_districts.add(name)
            actions.append(
                Action(
                    turn=turn,
                    empire_id=planet.owner_id,
                    kind="queue_district",
                    planet_id=planet.id,
                    payload={"district": name},
                    rationale=rationale,
                    actor="governor",
                )
            )

        if planet.designation != directive.designation:
            actions.append(
                Action(
                    turn=turn,
                    empire_id=planet.owner_id,
                    kind="set_designation",
                    planet_id=planet.id,
                    payload={"designation": directive.designation},
                    rationale=directive.rationale,
                    actor="governor",
                )
            )

        # Stability comes before growth. An unstable colony produces nothing,
        # regardless of how good the designation plan is.
        if planet.stability < 40.0 and not planet.has_building("holo_theatre"):
            scheduled_buildings.add("holo_theatre")
            actions.append(
                Action(
                    turn=turn,
                    empire_id=planet.owner_id,
                    kind="build_amenity",
                    planet_id=planet.id,
                    payload={"building": "holo_theatre"},
                    rationale="stability below 40; restore amenities first",
                    actor="governor",
                )
            )

        # Housing is a hard prerequisite for pop growth. This is deliberately
        # a rule, not a prompt: it should never depend on the LLM remembering it.
        if planet.free_housing < 2 and planet.district_count("city") < 2:
            queue_district("city", "fewer than two free housing slots")

        plan = self.rules.get(directive.designation)
        if plan is not None:
            queue_building(plan.building, f"core building for {directive.designation}")

            if plan.supporting_building:
                queue_building(
                    plan.supporting_building,
                    f"supporting building for {directive.designation}",
                )

            # Grow the matching district a little, but do not blindly dump the
            # whole mineral stockpile into one planet. Three is enough for the
            # first development pass; the next strategic loop can raise it.
            if planet.district_count(plan.district) < 3:
                queue_district(
                    plan.district,
                    f"district capacity for {directive.designation}",
                )

        return actions
