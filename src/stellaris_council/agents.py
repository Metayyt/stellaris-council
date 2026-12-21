"""Strategic agents.

The real project will put an LLM behind this interface. The demo uses a small
template agent so the rest of the system is testable offline and for free.
"""

from __future__ import annotations

from typing import Dict, List, Protocol

from .models import AgentDecision, DiplomaticMessage, GameState, Persona, PlanetDirective


class StrategicAgent(Protocol):
    empire_id: str
    persona: Persona

    def decide(self, state: GameState, inbox: List[DiplomaticMessage]) -> AgentDecision:
        """Return messages and high-level directives for this turn."""


ARCHETYPE_DESIGNATIONS: Dict[str, str] = {
    "technocrat": "research_world",
    "merchant": "trade_world",
    "industrialist": "industrial_world",
    "agrarian": "agricultural_world",
    "miner": "mining_world",
    "militarist": "fortress_world",
    "spiritualist": "unity_world",
}


class TemplateAgent:
    """A deterministic stand-in for an LLM strategic agent.

    It proves the shape of the API: the agent only writes a directive, never a
    building queue. The deterministic governor owns the repetitive economy work.
    """

    def __init__(self, empire_id: str, persona: Persona) -> None:
        self.empire_id = empire_id
        self.persona = persona
        self._greeted = False
        self._replied_to: set[str] = set()

    def decide(self, state: GameState, inbox: List[DiplomaticMessage]) -> AgentDecision:
        decision = AgentDecision()
        empire = state.empires[self.empire_id]

        if not self._greeted:
            recipient = self._pick_recipient(state)
            if recipient is not None:
                decision.messages.append(
                    DiplomaticMessage(
                        turn=state.turn,
                        sender_id=self.empire_id,
                        recipient_id=recipient,
                        subject=self._greeting_subject(),
                        body=self._greeting_body(),
                        kind="letter",
                    )
                )
            self._greeted = True

        for message in inbox:
            if message.sender_id not in self._replied_to:
                decision.messages.append(
                    DiplomaticMessage(
                        turn=state.turn,
                        sender_id=self.empire_id,
                        recipient_id=message.sender_id,
                        subject=f"Re: {message.subject}",
                        body=f"{self.persona.greeting} We have read your message. "
                        f"Let us keep this channel open while our envoys compare terms.",
                        kind="letter",
                    )
                )
                self._replied_to.add(message.sender_id)

        designation = ARCHETYPE_DESIGNATIONS.get(self.persona.archetype, "trade_world")
        for planet in empire.planets.values():
            decision.directives.append(
                PlanetDirective(
                    empire_id=self.empire_id,
                    planet_id=planet.id,
                    designation=designation,
                    rationale=f"{self.persona.archetype} strategic preference",
                    priorities=["stability", "housing", "designation"],
                )
            )

        decision.notes.append(f"turn {state.turn}: prioritize {designation}")
        return decision

    def _pick_recipient(self, state: GameState) -> str | None:
        for empire_id in sorted(state.empires):
            if empire_id != self.empire_id:
                return empire_id
        return None

    def _greeting_subject(self) -> str:
        if self.persona.archetype == "merchant":
            return "A modest trade compact"
        if self.persona.archetype == "technocrat":
            return "An exchange of research notes"
        if self.persona.archetype == "militarist":
            return "A question of borders"
        return f"Greetings from {self.persona.name}"

    def _greeting_body(self) -> str:
        return (
            f"{self.persona.greeting} I am {self.persona.name}, speaking for our empire. "
            f"Our guiding concern is {', '.join(self.persona.values) or 'survival and prosperity'}. "
            "We would rather discover the terms of our neighbors before their fleets."
        )
