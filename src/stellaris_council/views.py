"""JSON-friendly views of the read-only GameState."""

from __future__ import annotations

from typing import Any, Dict, List

from .models import Empire, GameState, Planet


def planet_view(planet: Planet) -> Dict[str, Any]:
    return {
        "id": planet.id,
        "name": planet.name,
        "owner_id": planet.owner_id,
        "designation": planet.designation,
        "planet_class": planet.planet_class,
        "size": planet.size,
        "buildings": list(planet.buildings),
        "districts": dict(planet.districts),
        "stability": planet.stability,
        "crime": planet.crime,
        "amenities": planet.amenities,
        "free_amenities": planet.free_amenities,
        "free_housing": planet.free_housing,
        "total_housing": planet.total_housing,
        "num_pops": planet.num_pops,
        "employable_pops": planet.employable_pops,
        "open_jobs": planet.open_jobs,
        "automated_development": planet.automated_development,
        "notes": list(planet.notes),
    }


def empire_view(empire: Empire, include_planets: bool = False) -> Dict[str, Any]:
    view: Dict[str, Any] = {
        "id": empire.id,
        "name": empire.name,
        "government": empire.government,
        "authority": empire.authority,
        "personality": empire.personality,
        "ethics": list(empire.ethics),
        "capital_planet_id": empire.capital_planet_id,
        "resources": dict(empire.resources),
        "metrics": dict(empire.metrics),
        "relations": list(empire.relations),
        "planet_ids": sorted(empire.planets),
    }
    if include_planets:
        view["planets"] = [planet_view(empire.planets[pid]) for pid in sorted(empire.planets)]
    return view


def state_view(
    state: GameState,
    include_empires: bool = False,
    include_planets: bool = False,
) -> Dict[str, Any]:
    view: Dict[str, Any] = {
        "date": state.date,
        "tick": state.tick,
        "turn": state.turn,
        "game_version": state.game_version,
        "player_id": state.player_id,
        "empire_count": len(state.empires),
    }
    if include_empires:
        view["empires"] = [
            empire_view(state.empires[empire_id], include_planets=include_planets)
            for empire_id in sorted(state.empires)
        ]
    return view


def player_empire(state: GameState) -> Empire | None:
    if state.player_id is None:
        return None
    return state.empires.get(state.player_id)


def player_view(state: GameState, include_planets: bool = True) -> Dict[str, Any]:
    player = player_empire(state)
    if player is None:
        return {}
    return empire_view(player, include_planets=include_planets)
