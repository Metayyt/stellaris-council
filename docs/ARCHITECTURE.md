# Architecture

## The core bet

Most "LLM plays Stellaris" projects collapse two very different problems into
one prompt:

1. **Judgment**: what should this empire do, who should it trust, what kind of
   world does it want, what is it willing to trade?
2. **Routine execution**: which building, which district, how many, when, and
   did the action actually succeed?

An LLM is useful for the first. The second is a rules engine problem. Sending
every colony decision through a large model is slow, expensive, and less
reliable than a small deterministic governor.

Stellaris Council therefore uses two loops:

- **Slow loop** — event-driven or turn-based. One strategic agent per empire.
  It may call an LLM. It writes prose, goals, and high-level directives.
- **Fast loop** — deterministic. Planet governors consume directives and produce
  validated game actions. No LLM calls.

## Components

### `models.py`

Plain dataclasses:

- `Persona` — stable identity, archetype, voice, values.
- `Empire` — id, persona, planets, resources.
- `Planet` — designation, buildings, districts, stability, housing, jobs.
- `DiplomaticMessage` — an in-character message between two empires.
- `PlanetDirective` — the high-level request: "make this a research world".
- `Action` — a concrete game operation with a rationale and actor.
- `ActionResult` — a receipt, including whether the bridge accepted the action.
- `GameState` — a snapshot of the world at one turn.

The current model is intentionally small. It will grow as bridges expose more
of the game state, but every field should have a clear owner.

### `agents.py`

`StrategicAgent` is a protocol:

```python
class StrategicAgent(Protocol):
    empire_id: str
    persona: Persona

    def decide(self, state: GameState, inbox: List[DiplomaticMessage]) -> AgentDecision: ...
```

A strategic agent receives a read-only snapshot and its inbox. It returns:

- `messages` — diplomatic messages to deliver;
- `directives` — high-level planet goals;
- `notes` — optional audit notes.

It does **not** receive the bridge and cannot execute actions.

`TemplateAgent` is the dependency-free demo implementation. It proves the
interface and lets the test suite run without an API key.

The first LLM implementation should live behind the same protocol. A likely
shape is:

- build a compact briefing from `GameState`;
- include the agent's persona, prior plan, and inbox;
- require a structured JSON response with `messages` and `directives`;
- validate the response before accepting it.

### `governor.py`

`PlanetGovernor` owns the routine economy layer. It maps a directive to a
`DesignationPlan` and then to actions:

```text
research_world
  -> set_designation research_world
  -> queue_building research_lab
  -> queue_building holo_theatre (supporting)
  -> queue_district city
```

It also enforces hard prerequisites that should never depend on model memory:

- stability below 40 → restore amenities first;
- fewer than two free housing slots → add a city district;
- duplicate building or district requests are collapsed.

The rule table is deliberately small and explicit. It is the seed for a larger
policy engine and for integration with existing colony-automation mods.

### `council.py`

`Council` owns the turn loop:

1. `bridge.observe()`.
2. Deliver previous-turn messages to each agent's inbox.
3. Call each agent's `decide`.
4. Collect messages into `transcript`.
5. Pass each directive to `PlanetGovernor.decide`.
6. Execute the resulting actions through the bridge.
7. Record an audit event and call `bridge.advance_turn()`.

The council is deterministic given deterministic agents, bridges, and
governors. That makes multi-agent behavior testable.

### `bridge.py`

`GameBridge` is the only component allowed to touch the game:

```python
class GameBridge(Protocol):
    def observe(self) -> GameState: ...
    def execute(self, action: Action) -> ActionResult: ...
    def advance_turn(self) -> None: ...
```

`MockBridge` is an in-memory world. It validates ownership and records an audit
trail, but it is not a game simulator.

Planned implementations:

- `SaveBridge` — read-only, parses `.sav`/`game.log`, no `execute`.
- `ConsoleBridge` — writes commands to `ai_commands.txt`; a human runs them.
- `NativeBridge` — macOS dylib + main-thread hook + Unix socket IPC.
- `WindowsBridge` — optional adapter for an existing Windows bridge.

## Multi-agent design

Each empire has exactly one strategic agent in the current implementation.
Later, an empire may have:

- a `RulerAgent` (LLM): identity, grand strategy, diplomacy;
- department agents (LLM or model-free): economy, research, fleet, diplomacy;
- `PlanetGovernor`s (deterministic): one per planet or sector;
- a `DiplomatAgent` (LLM, event-driven): messages, treaties, proposals.

The council should schedule agents, not let them call each other directly.
That keeps messages visible in the transcript and prevents hidden state.

The intended message and action path is:

```text
LLM sets intent
   -> directive
   -> governor expands to actions
   -> bridge validates/executes
   -> receipt
   -> next observation
   -> LLM sees whether the plan worked
```

## Safety and authority

The current demo is harmless, but the real bridge will not be. The architecture
reserves explicit boundaries:

- **Single-player only** by default. Multiplayer should be a separate,
  explicitly enabled mode.
- **No direct world-state mutation** from an LLM. Only whitelisted actions
  through the bridge.
- **Action receipts** for every mutation. The bridge should report accepted,
  rejected, and unknown outcomes.
- **Version gates.** A native bridge must verify the game build and refuse to
  patch an unknown binary.
- **Backups.** Any real-game integration must make the save path and backup
  policy visible.
- **Budgets.** Token and action budgets per empire and per turn.
- **Approval modes.** "Advise", "ask before executing", and "delegate" should be
  distinct, with irreversible events always requiring approval.

## Non-goals for v0.1

- No save-game editing.
- No memory scanning.
- No DLL/dylib injection.
- No LLM provider integration.
- No multiplayer or Ironman support.
- No attempt to replace every native AI empire.
