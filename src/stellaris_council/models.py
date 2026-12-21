"""Core data structures for the Stellaris Council simulation.

The types here are deliberately plain dataclasses so the governance layer can be
tested without a running game, an LLM provider, or third-party dependencies.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class Persona:
    """A stable role-play profile for one strategic agent."""

    name: str
    archetype: str
    voice: str
    values: List[str] = field(default_factory=list)
    greeting: str = "Greetings."


@dataclass
class Planet:
    id: str
    name: str
    owner_id: str
    designation: str = "unassigned"
    buildings: List[str] = field(default_factory=list)
    districts: Dict[str, int] = field(default_factory=dict)
    stability: float = 60.0
    open_jobs: int = 0
    free_housing: int = 2
    planet_class: str = ""
    size: int = 0
    crime: float = 0.0
    amenities: float = 0.0
    free_amenities: float = 0.0
    total_housing: int = 0
    num_pops: int = 0
    employable_pops: int = 0
    automated_development: bool = False
    notes: List[str] = field(default_factory=list)

    def has_building(self, building: str) -> bool:
        return building in self.buildings

    def district_count(self, district: str) -> int:
        return self.districts.get(district, 0)


@dataclass
class Empire:
    id: str
    name: str
    persona: Persona
    planets: Dict[str, Planet] = field(default_factory=dict)
    resources: Dict[str, float] = field(default_factory=dict)
    ethics: List[str] = field(default_factory=list)
    government: str = ""
    authority: str = ""
    personality: str = ""
    capital_planet_id: Optional[str] = None
    metrics: Dict[str, float] = field(default_factory=dict)
    relations: List[Dict[str, Any]] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)

    def planet(self, planet_id: str) -> Planet:
        if planet_id not in self.planets:
            raise KeyError(f"unknown planet {planet_id!r} for empire {self.id!r}")
        return self.planets[planet_id]


@dataclass
class DiplomaticMessage:
    turn: int
    sender_id: str
    recipient_id: str
    subject: str
    body: str
    kind: str = "letter"


@dataclass
class PlanetDirective:
    """A high-level instruction. An LLM may write this; a governor executes it."""

    empire_id: str
    planet_id: str
    designation: str
    rationale: str = ""
    priorities: List[str] = field(default_factory=list)


@dataclass
class Action:
    turn: int
    empire_id: str
    kind: str
    planet_id: Optional[str] = None
    payload: Dict[str, Any] = field(default_factory=dict)
    rationale: str = ""
    actor: str = "governor"


@dataclass
class ActionResult:
    ok: bool
    action: Action
    detail: str = ""
    turn: int = 0


@dataclass
class AgentDecision:
    messages: List[DiplomaticMessage] = field(default_factory=list)
    directives: List[PlanetDirective] = field(default_factory=list)
    notes: List[str] = field(default_factory=list)


@dataclass
class GameState:
    turn: int = 0
    empires: Dict[str, Empire] = field(default_factory=dict)
    messages: List[DiplomaticMessage] = field(default_factory=list)
    audit: List[Dict[str, Any]] = field(default_factory=list)
    date: str = ""
    tick: int = 0
    player_id: Optional[str] = None
    game_version: str = ""

    def planet(self, planet_id: str) -> Planet:
        for empire in self.empires.values():
            if planet_id in empire.planets:
                return empire.planets[planet_id]
        raise KeyError(f"unknown planet {planet_id!r}")

    def add_message(self, message: DiplomaticMessage) -> None:
        self.messages.append(message)

    def add_audit(self, event: Dict[str, Any]) -> None:
        self.audit.append(event)
