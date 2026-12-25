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
class TradeDeal:
    """A monthly recurring diplomatic trade deal between two empires."""

    id: str
    first_country: str
    second_country: str
    first_monthly: Dict[str, float] = field(default_factory=dict)
    second_monthly: Dict[str, float] = field(default_factory=dict)
    date: str = ""
    length: int = 0
    first_instant: Dict[str, float] = field(default_factory=dict)
    second_instant: Dict[str, float] = field(default_factory=dict)

    def outflow_for(self, empire_id: str) -> Dict[str, float]:
        if empire_id == self.first_country:
            return dict(self.first_monthly)
        if empire_id == self.second_country:
            return dict(self.second_monthly)
        return {}

    def inflow_for(self, empire_id: str) -> Dict[str, float]:
        if empire_id == self.first_country:
            return dict(self.second_monthly)
        if empire_id == self.second_country:
            return dict(self.first_monthly)
        return {}

    def counterparty_for(self, empire_id: str) -> Optional[str]:
        if empire_id == self.first_country:
            return self.second_country
        if empire_id == self.second_country:
            return self.first_country
        return None


@dataclass
class StarSystem:
    """One star system node in the galaxy hyperlane graph."""

    id: str
    name: str
    x: float = 0.0
    y: float = 0.0
    star_class: str = ""
    owner_id: Optional[str] = None
    hyperlanes: List[str] = field(default_factory=list)
    bypasses: List[str] = field(default_factory=list)
    planet_ids: List[str] = field(default_factory=list)
    fleet_ids: List[str] = field(default_factory=list)
    is_chokepoint: bool = False
    border_neighbors: List[str] = field(default_factory=list)
    flags: List[str] = field(default_factory=list)
    claims: List[Dict[str, Any]] = field(default_factory=list)
    megastructures: List[Dict[str, Any]] = field(default_factory=list)
    habitable_planets: List[Dict[str, Any]] = field(default_factory=list)
    visibility: str = "full"  # "full" | "sensor_fringe"


@dataclass
class FleetInfo:
    """Compact telemetry for one fleet."""

    id: str
    name: str
    owner_id: str
    system_id: Optional[str] = None
    ship_count: int = 0
    military_power: float = 0.0
    is_civilian: bool = False
    stance: str = ""
    ground_support_stance: str = ""
    ship_class: str = ""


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
    # Stellaris 4.x extended telemetry
    system_id: Optional[str] = None
    colony_id: Optional[str] = None
    produces: Dict[str, float] = field(default_factory=dict)
    upkeep: Dict[str, float] = field(default_factory=dict)
    ascension_tier: int = 0
    build_queue_summary: List[str] = field(default_factory=list)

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
    # Stellaris 4.x extended empire telemetry
    stockpiles: Dict[str, float] = field(default_factory=dict)
    monthly_income: Dict[str, float] = field(default_factory=dict)
    monthly_expenses: Dict[str, float] = field(default_factory=dict)
    monthly_balance: Dict[str, float] = field(default_factory=dict)
    civics: List[str] = field(default_factory=list)
    origin: str = ""
    active_policies: Dict[str, str] = field(default_factory=dict)
    policy_flags: List[str] = field(default_factory=list)
    edicts: List[str] = field(default_factory=list)
    traditions: List[str] = field(default_factory=list)
    ascension_perks: List[str] = field(default_factory=list)
    researched_techs: List[str] = field(default_factory=list)
    tech_alternatives: Dict[str, List[str]] = field(default_factory=dict)
    current_research: Dict[str, Any] = field(default_factory=dict)
    active_events: List[Dict[str, Any]] = field(default_factory=list)
    situations: List[Dict[str, Any]] = field(default_factory=list)
    fleets: Dict[str, FleetInfo] = field(default_factory=dict)
    trade_deal_ids: List[str] = field(default_factory=list)
    rivals: List[str] = field(default_factory=list)
    agreements: List[Dict[str, Any]] = field(default_factory=list)
    casus_belli: List[Dict[str, Any]] = field(default_factory=list)
    is_ai: bool = True
    country_type: str = "default"
    starbase_capacity: int = 0
    starbase_capacity_used: int = 0
    # Fog-of-war & intel telemetry
    visited_systems: List[str] = field(default_factory=list)
    known_hyperlane_systems: List[str] = field(default_factory=list)
    visible_fleet_ids: List[str] = field(default_factory=list)
    intel_by_country: Dict[str, float] = field(default_factory=dict)
    first_contact_count: int = 0
    # Stellaris 4.6.2 schedule, agenda & queue telemetry (strictly private to owner)
    council_agenda: Dict[str, Any] = field(default_factory=dict)
    policy_cooldowns: Dict[str, str] = field(default_factory=dict)
    focus_cards: List[Dict[str, Any]] = field(default_factory=list)
    incoming_actions: List[Dict[str, Any]] = field(default_factory=list)
    first_contacts: List[Dict[str, Any]] = field(default_factory=list)
    build_queues: List[Dict[str, Any]] = field(default_factory=list)
    # Unity, Relics, Leaders, Factions & Market Orders (strictly private to owner)
    tradition_categories: List[str] = field(default_factory=list)
    relics: List[str] = field(default_factory=list)
    leaders: List[Dict[str, Any]] = field(default_factory=list)
    factions: List[Dict[str, Any]] = field(default_factory=list)
    monthly_market_trades: List[Dict[str, Any]] = field(default_factory=list)
    # P0-P2 extended telemetry (federations, starbases, fleet templates, claims, digs, rifts)
    federation_id: Optional[str] = None
    diplomatic_weight: float = 0.0
    starbases: List[Dict[str, Any]] = field(default_factory=list)
    fleet_templates: List[Dict[str, Any]] = field(default_factory=list)
    archaeological_sites: List[Dict[str, Any]] = field(default_factory=list)
    astral_rifts: List[Dict[str, Any]] = field(default_factory=list)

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
    # Galaxy & campaign-level state
    systems: Dict[str, StarSystem] = field(default_factory=dict)
    trade_deals: Dict[str, TradeDeal] = field(default_factory=dict)
    wars: List[Dict[str, Any]] = field(default_factory=list)
    galactic_community: Dict[str, Any] = field(default_factory=dict)
    federations: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    agreements: List[Dict[str, Any]] = field(default_factory=list)
    archaeological_sites: List[Dict[str, Any]] = field(default_factory=list)
    astral_rifts: List[Dict[str, Any]] = field(default_factory=list)
    paused: Optional[bool] = None
    speed: Optional[int] = None
    cheated_on_save: bool = False

    def planet(self, planet_id: str) -> Planet:
        for empire in self.empires.values():
            if planet_id in empire.planets:
                return empire.planets[planet_id]
        raise KeyError(f"unknown planet {planet_id!r}")

    def add_message(self, message: DiplomaticMessage) -> None:
        self.messages.append(message)

    def add_audit(self, event: Dict[str, Any]) -> None:
        self.audit.append(event)
