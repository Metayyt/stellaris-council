# Roadmap

## Phase 0 — scaffold (done)

- dependency-free Python package;
- deterministic mock campaign;
- strategic-agent / governor / bridge split;
- unit tests and CI;
- ecosystem survey.

## Phase 1 — read-only macOS bridge

Progress: a Clausewitz parser, `.sav` probe, installation probe, save-to-
`GameState` adapter, localisation loader, snapshot CLI, and read-only MCP server
are in the repository. The parser and adapter have been exercised against the
bundled tutorial save. Still missing: a current 4.6.2 save test and a manual
test on a player-created 4.6.2 save.

Deliverables:

- save snapshot model that can be filled from a real `.sav`;
- parser adapter from the dependency-free Clausewitz parser (done);
- MCP server exposing `get_state`, `get_player`, `get_empire`, `get_planets`,
  `get_planet`, `get_relations`, and `reload_state` (done);
- no write tools (done);
- a manual test against a throwaway 4.6.2 save on Apple Silicon.

Acceptance:

- load a real save;
- list the player empire and its planets;
- list at least one AI empire and its relations;
- never modify the save.

## Phase 2 — LLM strategic loop

Deliverables:

- provider abstraction for OpenAI-compatible endpoints, Anthropic, and local
  models;
- prompt templates that include persona, state, inbox, and the previous plan;
- structured JSON output with validation and repair;
- token/action budgets;
- transcript and audit log.

Acceptance:

- an LLM can produce a valid `AgentDecision` for one empire;
- invalid actions are rejected, not executed;
- two scripted or LLM agents can exchange a message over multiple turns.

## Phase 3 — semi-automatic console bridge

Deliverables:

- `ConsoleBridge` that writes commands to a file;
- optional AppleScript/UI automation experiment, clearly marked as fragile;
- an approval workflow before any console command is written.

Acceptance:

- a human can run the generated command file in-game;
- the next read-only snapshot shows the expected change.

## Phase 4 — native macOS bridge

Deliverables:

- dylib injection and version gate;
- Unix-socket IPC;
- main-thread hook;
- core tools: pause/speed, resolve event, select research, queue building,
  queue district;
- receipts and error reporting.

Acceptance:

- one real single-player campaign can be advanced and governed through the
  dylib without touching the game's files;
- unknown builds refuse to hook;
- the game still launches and loads a save normally after removing the bridge.

## Phase 5 — native AI takeover and multi-empire council

Deliverables:

- take over selected AI empires;
- per-empire policy and budget;
- messages, proposals, treaties, and trade;
- scheduled turns and pause semantics;
- explicit release/hand-back flow.

Acceptance:

- three empires can be governed by three agents in one single-player game;
- a takeover can be released and native AI resumes;
- no native-AI commands leak from a taken-over empire.

## Phase 6 — governor depth and mod integration

Deliverables:

- richer governor rules: jobs, amenities, crime, housing, stability, deficits;
- adapters for colony-automation mods;
- economy plan grammar that an LLM can write without micromanaging;
- compatibility checks for modded games.

## Phase 7 — packaging and distribution

Deliverables:

- signed and notarized dylib and launcher;
- install/uninstall scripts;
- supported-version matrix;
- documentation and security notes.
