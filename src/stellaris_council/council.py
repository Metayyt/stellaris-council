"""The council turn loop.

One turn is deliberately simple:

1. observe a snapshot;
2. every strategic agent reads the snapshot and its inbox;
3. strategic agents write only messages and high-level directives;
4. the deterministic governor turns directives into concrete actions;
5. the bridge executes and receipts them;
6. the turn advances.

No strategic agent is allowed to call ``bridge.execute`` directly.
"""

from __future__ import annotations

from dataclasses import asdict
from typing import Dict, Iterable, List

from .agents import StrategicAgent
from .bridge import GameBridge
from .governor import PlanetGovernor
from .models import ActionResult, AgentDecision, DiplomaticMessage, GameState


class Council:
    def __init__(
        self,
        bridge: GameBridge,
        agents: Iterable[StrategicAgent],
        governor: PlanetGovernor | None = None,
    ) -> None:
        self.bridge = bridge
        self.agents: Dict[str, StrategicAgent] = {}
        for agent in agents:
            if agent.empire_id in self.agents:
                raise ValueError(f"multiple agents for empire {agent.empire_id!r}")
            self.agents[agent.empire_id] = agent
        self.governor = governor or PlanetGovernor()
        self.transcript: List[DiplomaticMessage] = []
        self.history: List[dict] = []

    def run(self, turns: int) -> List[dict]:
        for _ in range(turns):
            self.step()
        return self.history

    def step(self) -> dict:
        state = self.bridge.observe()
        turn = state.turn

        decisions: Dict[str, AgentDecision] = {}
        new_messages: List[DiplomaticMessage] = []
        for empire_id in sorted(self.agents):
            decision = self.agents[empire_id].decide(
                state,
                inbox=self._inbox_for(empire_id, turn),
            )
            decisions[empire_id] = decision
            new_messages.extend(decision.messages)

        self.transcript.extend(new_messages)

        actions = []
        results: List[ActionResult] = []
        for decision in decisions.values():
            for directive in decision.directives:
                planet = state.planet(directive.planet_id)
                for action in self.governor.decide(turn, planet, directive):
                    actions.append(action)
                    results.append(self.bridge.execute(action))

        event = {
            "turn": turn,
            "messages": [asdict(message) for message in new_messages],
            "directives": [
                asdict(directive)
                for decision in decisions.values()
                for directive in decision.directives
            ],
            "actions": [asdict(action) for action in actions],
            "results": [
                {
                    "ok": result.ok,
                    "kind": result.action.kind,
                    "planet_id": result.action.planet_id,
                    "detail": result.detail,
                }
                for result in results
            ],
            "notes": [
                f"{empire_id}: {note}"
                for empire_id in sorted(decisions)
                for note in decisions[empire_id].notes
            ],
        }
        self.history.append(event)
        self.bridge.advance_turn()
        return event

    def _inbox_for(self, empire_id: str, turn: int) -> List[DiplomaticMessage]:
        return [
            message
            for message in self.transcript
            if message.recipient_id == empire_id and message.turn < turn
        ]

    def current_state(self) -> GameState:
        return self.bridge.observe()
