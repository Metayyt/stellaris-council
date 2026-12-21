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
