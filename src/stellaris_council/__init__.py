"""Stellaris Council: a two-speed, multi-agent governance layer for Stellaris."""

from .bridge import GameBridge, MockBridge
from .council import Council
from .governor import PlanetGovernor
from .models import (
    Action,
    ActionResult,
    AgentDecision,
    DiplomaticMessage,
    Empire,
    GameState,
    Persona,
    Planet,
    PlanetDirective,
)
from .probe import probe_install, probe_save
from .savefile import SaveFile, read_save

__all__ = [
    "Action",
    "ActionResult",
    "AgentDecision",
    "Council",
    "DiplomaticMessage",
    "Empire",
    "GameBridge",
    "GameState",
    "MockBridge",
    "Persona",
    "Planet",
    "PlanetDirective",
    "PlanetGovernor",
    "SaveFile",
    "probe_install",
    "probe_save",
    "read_save",
]

__version__ = "0.1.0"
