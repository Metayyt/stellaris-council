"""Game bridge boundary.

A bridge is the only component that is allowed to read game state or execute an
action. The first implementation is an in-memory mock; later bridges will write
console files or talk to a native macOS dylib.
"""

from __future__ import annotations

import copy
from typing import Protocol, runtime_checkable

from .models import Action, ActionResult, GameState


@runtime_checkable
class GameBridge(Protocol):
    def observe(self) -> GameState:
        """Return a snapshot that callers may mutate without affecting the bridge."""

    def execute(self, action: Action) -> ActionResult:
        """Apply one action and return a receipt."""

    def advance_turn(self) -> None:
        """Finish the current turn."""


class MockBridge:
    """A tiny, deterministic world used by tests and the local demo."""

    def __init__(self, state: GameState) -> None:
        self._state = state

    def observe(self) -> GameState:
        return copy.deepcopy(self._state)

    def execute(self, action: Action) -> ActionResult:
        state = self._state
        state.add_audit(
            {
                "turn": state.turn,
                "kind": action.kind,
                "empire_id": action.empire_id,
                "planet_id": action.planet_id,
                "actor": action.actor,
                "rationale": action.rationale,
            }
        )

        if action.planet_id is None:
            return ActionResult(
                ok=False,
                action=action,
                detail="actions must target a planet in the mock bridge",
                turn=state.turn,
            )

        try:
            planet = state.planet(action.planet_id)
        except KeyError as exc:
            return ActionResult(ok=False, action=action, detail=str(exc), turn=state.turn)

        if planet.owner_id != action.empire_id:
            return ActionResult(
                ok=False,
                action=action,
                detail="planet is not owned by the acting empire",
                turn=state.turn,
            )

        if action.kind == "set_designation":
            designation = str(action.payload.get("designation", "unassigned"))
            planet.designation = designation
            return ActionResult(
                ok=True,
                action=action,
                detail=f"{planet.name} designated as {designation}",
                turn=state.turn,
            )

        if action.kind == "queue_building":
            building = str(action.payload.get("building", ""))
            if not building:
                return ActionResult(ok=False, action=action, detail="missing building", turn=state.turn)
            if building in planet.buildings:
                return ActionResult(
                    ok=True,
                    action=action,
                    detail=f"{building} already present on {planet.name}",
                    turn=state.turn,
                )
            planet.buildings.append(building)
            planet.open_jobs += 4
            return ActionResult(
                ok=True,
                action=action,
                detail=f"queued {building} on {planet.name}",
                turn=state.turn,
            )

        if action.kind == "queue_district":
            district = str(action.payload.get("district", ""))
            if not district:
                return ActionResult(ok=False, action=action, detail="missing district", turn=state.turn)
            planet.districts[district] = planet.districts.get(district, 0) + 1
            planet.open_jobs += 2
            planet.free_housing = max(0, planet.free_housing - 1)
            return ActionResult(
                ok=True,
                action=action,
                detail=f"queued {district} district on {planet.name}",
                turn=state.turn,
            )

        if action.kind == "build_amenity":
            if "holo_theatre" in planet.buildings:
                return ActionResult(
                    ok=True,
                    action=action,
                    detail="amenities already covered",
                    turn=state.turn,
                )
            planet.buildings.append("holo_theatre")
            planet.stability = min(100.0, planet.stability + 10.0)
            return ActionResult(
                ok=True,
                action=action,
                detail=f"built holo_theatre on {planet.name}",
                turn=state.turn,
            )

        return ActionResult(
            ok=False,
            action=action,
            detail=f"unsupported action kind {action.kind!r}",
            turn=state.turn,
        )

    def advance_turn(self) -> None:
        self._state.turn += 1
