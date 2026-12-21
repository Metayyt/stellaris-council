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
from .localisation import Localisation
from .mcp_server import McpServer, StateStore
from .probe import probe_install, probe_save
from .save_adapter import game_state_from_save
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
    "Localisation",
    "McpServer",
    "Persona",
    "Planet",
    "PlanetDirective",
    "PlanetGovernor",
    "SaveFile",
    "StateStore",
    "probe_install",
    "probe_save",
    "game_state_from_save",
    "read_save",
]

__version__ = "0.1.0"
