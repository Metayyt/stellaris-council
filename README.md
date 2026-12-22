# Stellaris Council

**A macOS-first, two-speed multi-agent governance and role-play layer for Stellaris.**

> Status: pre-alpha / developer preview. The repository can read a save file
> and expose a read-only MCP server, and runs a deterministic offline
> simulation. It does **not** execute actions in a running game yet. Do not
> point it at a save you care about.

Stellaris Council explores a simple design rule:

> **LLMs should decide what an empire wants. Deterministic governors should
> handle what an empire needs.**

Diplomacy, identity, factional goals, war aims, and "what kind of empire are
we?" are good work for an LLM. Building the third research lab, fixing housing,
and deciding whether a planet has enough amenities are rules. Those should not
cost tokens or depend on a model remembering them.

The long-term goal is a council of agents that can:

- govern one player empire with an AI assistant and per-planet governors;
- replace selected native AI empires with LLM-driven rulers;
- let several LLM empires trade, negotiate, propose resolutions, and form
  rivalries with each other;
- run on macOS without requiring a Windows VM.

The project is not affiliated with Paradox Interactive. Stellaris is a
trademark of Paradox Interactive AB.

## What works today

- A dependency-free Python simulation (`src/stellaris_council/`).
- A turn loop with three scripted agent personas.
- A deterministic `PlanetGovernor` that turns a directive such as
  `research_world` into auditable actions.
- A `GameBridge` boundary with an in-memory `MockBridge`.
- A read-only Clausewitz save parser, GameState adapter, localisation loader,
  and installation probe.
- A read-only MCP server (`get_state`, `get_player`, `get_empire`, `get_planets`,
  `get_planet`, `get_relations`, `reload_state`).
- Twenty-one tests, three of which are opt-in installed-game probes, and a local
  demo.
- No network calls, no LLM API key, and no running game are needed.

```bash
PYTHONPATH=src python3 -m stellaris_council demo --turns 2
PYTHONPATH=src python3 -m stellaris_council probe-install
PYTHONPATH=src python3 -m stellaris_council probe-save
PYTHONPATH=src python3 -m stellaris_council snapshot --all
PYTHONPATH=src python3 -m stellaris_council mcp --save "/path/to/save.sav"
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

Python 3.9+ is supported. There are no third-party Python dependencies.

MCP client configuration: [docs/MCP.md](docs/MCP.md).
macOS performance notes: [docs/MAC_PERFORMANCE.md](docs/MAC_PERFORMANCE.md).

## Design at a glance

```text
             slow loop: judgment, persona, diplomacy
┌──────────────────────────────────────────────────────────┐
│  Strategic agents / LLM rulers                           │
│  write: messages, goals, planet directives               │
└───────────────────────────┬──────────────────────────────┘
                            │ directives
┌───────────────────────────▼──────────────────────────────┐
│  Planet governors / economy routines                     │
│  write: set_designation, queue_building, queue_district │
└───────────────────────────┬──────────────────────────────┘
                            │ actions
┌───────────────────────────▼──────────────────────────────┐
│  Game bridge                                             │
│  mock now; save/console/native macOS dylib later         │
└──────────────────────────────────────────────────────────┘
```

Strategic agents never call `bridge.execute`. They only produce
`DiplomaticMessage` and `PlanetDirective` objects. The governor is the only
component that turns a directive into concrete actions.

## Repository layout

```text
src/stellaris_council/
  models.py      dataclasses for empires, planets, messages, actions
  agents.py      StrategicAgent protocol + TemplateAgent (LLM stand-in)
  governor.py    deterministic planet/colony rules
  council.py     the turn loop
  bridge.py      GameBridge protocol + MockBridge
  savefile.py    read-only Clausewitz .sav parser
  save_adapter.py parsed save -> read-only GameState
  localisation.py game localisation key resolver
  probe.py       installation and save probes
  views.py       JSON-friendly snapshot views
  mcp_server.py  read-only MCP stdio server
  demo.py        offline three-empire campaign
  cli.py         demo, probe, snapshot, and mcp commands
docs/
  ARCHITECTURE.md
  ECOSYSTEM.md   existing projects and mods worth reusing
  MAC_BRIDGE.md  the macOS native-bridge plan
  MAC_PERFORMANCE.md macOS CPU tuning and the multithread plugin
  MCP.md         MCP tool and client configuration
  ROADMAP.md
  TESTING.md     testing with and without a running game
tests/
```

## Why not fork an existing project?

The existing tools are useful, but each stops at a different layer:

- [OGAS](https://github.com/V2t-Nostalgia/OGAS) has the closest governance
  model, but its native runtime is closed-source and Windows-only.
- [Yidhar/stellaris-mcp](https://github.com/Yidhar/stellaris-mcp) is the best
  execution-layer base for a macOS port, but has no multi-agent governor layer.
- [Stellaris AI Player](https://github.com/WDRSJ/stellaris-ai-player) is a
  complete but very new Windows-only stack.
- [Stellaris Companion](https://github.com/gitmaan/stellaris-companion) is
  read-only and available on macOS today.

See [docs/ECOSYSTEM.md](docs/ECOSYSTEM.md) for the full comparison and
candidate mods. Licenses matter: this repository is MIT + NO CLAUDE. Copying GPL
code from OGAS or SLLM into this project would impose GPL obligations on the
combined work.

## Roadmap

1. **Read-only macOS bridge** — parse saves, expose an MCP server, never write.
2. **Console bridge** — generate `ai_commands.txt` and let a human run it.
3. **Native macOS bridge** — `DYLD_INSERT_LIBRARIES` + main-thread hook +
   Unix-socket IPC, based on the MIT-licensed Yidhar bridge.
4. **LLM strategic agents** — provider-neutral tool calling, persona prompts,
   memory, budgets, and approvals.
5. **Multi-empire council** — turn scheduling, messages, treaties, and
   native-AI takeover for selected empires.
6. **Mod integration** — deterministic colony automation plans, AI
   personalities, and performance mods.

Details: [docs/ROADMAP.md](docs/ROADMAP.md).

## License

**MIT + NO CLAUDE.** See [LICENSE](LICENSE).

This is not the standard MIT License and is not an OSI-approved license. The
MIT permissions are subject to an additional restriction: the Software may not
be used by Claude, Anthropic PBC, or their AI products and services without
prior written permission. Third-party components remain under their own
licenses.
