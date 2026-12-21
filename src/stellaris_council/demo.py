"""A small offline campaign used by the CLI and tests."""

from __future__ import annotations

from typing import List

from .agents import TemplateAgent
from .bridge import MockBridge
from .council import Council
from .models import Empire, GameState, Persona, Planet


def build_demo_state() -> GameState:
    state = GameState(turn=0)

    technocracy = Empire(
        id="technocracy",
        name="Solaris Technocracy",
        persona=Persona(
            name="Archivist Prime",
            archetype="technocrat",
            voice="measured, curious, precise",
            values=["knowledge", "stability", "long horizons"],
            greeting="Greetings, colleague.",
        ),
        planets={
            "solaris_prime": Planet(
                id="solaris_prime",
                name="Solaris Prime",
                owner_id="technocracy",
                stability=58.0,
                free_housing=1,
            )
        },
        resources={"energy": 800.0, "minerals": 600.0, "research": 120.0},
    )

    mercantile = Empire(
        id="mercantile",
        name="Veyra Trade League",
        persona=Persona(
            name="Factor Veyra",
            archetype="merchant",
            voice="warm, calculating, fond of ledgers",
            values=["profit", "open lanes", "reputation"],
            greeting="Good day to you.",
        ),
        planets={
            "veyra_landing": Planet(
                id="veyra_landing",
                name="Veyra Landing",
                owner_id="mercantile",
                stability=62.0,
                free_housing=2,
            )
        },
        resources={"energy": 950.0, "minerals": 450.0, "trade": 180.0},
    )

    forge = Empire(
        id="forge",
        name="Korrox Assembly",
        persona=Persona(
            name="Forgemaster Korrox",
            archetype="industrialist",
            voice="blunt, patient, proud of output",
            values=["industry", "self-reliance", "secure borders"],
            greeting="The forges greet you.",
        ),
        planets={
            "korrox_forge": Planet(
                id="korrox_forge",
                name="Korrox Forge",
                owner_id="forge",
                stability=46.0,
                free_housing=1,
            )
        },
        resources={"energy": 700.0, "minerals": 900.0, "alloys": 220.0},
    )

    state.empires = {
        technocracy.id: technocracy,
        mercantile.id: mercantile,
        forge.id: forge,
    }
    return state


def build_demo_council() -> Council:
    state = build_demo_state()
    bridge = MockBridge(state)
    agents = [
        TemplateAgent(empire.id, empire.persona)
        for empire in state.empires.values()
    ]
    return Council(bridge, agents)


def format_history(history: List[dict]) -> str:
    lines: List[str] = []
    for event in history:
        lines.append(f"Turn {event['turn']}")
        if event["messages"]:
            for message in event["messages"]:
                lines.append(
                    f"  letter  {message['sender_id']} -> {message['recipient_id']}: "
                    f"{message['subject']}"
                )
        for directive in event["directives"]:
            lines.append(
                f"  order   {directive['empire_id']}/{directive['planet_id']} -> "
                f"{directive['designation']} ({directive['rationale']})"
            )
        for result in event["results"]:
            marker = "ok" if result["ok"] else "FAIL"
            lines.append(f"  [{marker}] {result['kind']}: {result['detail']}")
    return "\n".join(lines)


def format_planets(state: GameState) -> str:
    lines: List[str] = []
    for empire_id in sorted(state.empires):
        empire = state.empires[empire_id]
        for planet in empire.planets.values():
            lines.append(
                f"  {planet.name}: designation={planet.designation}, "
                f"buildings={planet.buildings}, districts={planet.districts}, "
                f"stability={planet.stability:.0f}"
            )
    return "\n".join(lines)
