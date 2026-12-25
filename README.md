# Stellaris Council

**A macOS-first, two-speed multi-agent governance and role-play layer for Stellaris.**

> Status: developer preview. Supports native macOS `arm64` runtime injection,
> strict Fog-of-War anti-cheat masking, an official Paradox Launcher wrapper,
> a daylight Web Console + native `Stellaris Council.app`, and MCP v0.2.0
> (read-only by default, optional guarded control mode). Back up important
> saves before enabling live mutations.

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
- A **native macOS `arm64` injected bridge** (`native/macos_bridge/libstellaris_bridge.dylib`)
  built from automated Mach-O SDK dumping (`tools/dump_macos_sdk.py`), loaded via
  `DYLD_INSERT_LIBRARIES` without touching or re-signing `stellaris.app`, using
  Unix-domain-socket JSON-RPC and zero `__TEXT` patches (coexists cleanly with
  `TrueMultiThreadingStellaris`).
- Strict `LC_UUID` version gate + single-player safety + atomic single-frame
  empire switching to direct **both player and AI empires**.
- Fast Stellaris `4.6.2` save parser (`read_save_fast`), multi-language
  parameterized localisation (`simp_chinese` + `english` fallback), galaxy
  hyperlane map & chokepoint analyzer (`galaxy.py`), and AI empire behavioral
  profiler.
- **Native C++17 fast save parser** (`native/fast_parser/libstellaris_fastparse.dylib`)
  + lazy `ClausewitzBlock` indexing + disk caches for localisation & local game
  scripts (~19x faster end-to-end loading on 54 MB Stellaris 4.6.2 saves).
- **Strict 1:1 Player–LLM–MCP Parity & Fog-of-War** (`fog_of_war.py`,
  `projection.py`) hiding unexplored systems, uncontacted empires, uncontacted
  wars/relations, hidden timers, AI stockpiles/tech, and exact power floats
  below `intel 90`, while exposing the exact player-visible **Schedule & Council
  Agenda** view (`council_agenda`, `situations`, `current_research`,
  `incoming_actions`, `build_queues`, `first_contacts`, `focus_cards`,
  `policy_cooldowns`, `trade_deal_schedule`).
- **Native player-legal engine commands** (73/73 dumped factories including
  `CPauseGame`, `CSetPolicyCommand`, `CResearchTechnologyCommand`,
  `CCancelResearchTechnologyCommand`, `CAutoResearchTechnologyCommand`,
  `CSetColonyTypeCommand`, `CSetCouncilAgendaCommand`, `CFinishAgendaCommand`,
  `CEarlyFinishAgendaCommand`, `CAddEdictCommand`, `CRemoveEdictCommand`,
  `CCountryActivateTraditionCommand`, `CCountryActivateAscensionPerkCommand`,
  `CActivateRelicCommand`, `CIncreasePlanetaryAscensionTierCommand`,
  `CSetSituationApproachCommand`, `CEnactDecisionCommand`,
  `CAddBuildableToQueueCommand` + `CBuildable*`, market trades, Galactic
  Community resolutions, diplomacy, claims, fleets, leaders, and vassals) with
  real localized `IsValid(&reason)` dry-run/refusal strings and verified
  4.6.2 DB globals (`player_legal_only=True` refuses console cheat fallbacks
  for the player empire; unverified live event-window pointers remain safely
  gated with `supported: false`).
- **Live Attention Loop, `run_until`, Event Risk Tiering & SQLite Campaign
  Journal** (`attention.py`, `journal.py`, `knowledge.py`): polls live status
  and pending alerts with drill-down links, injects `[attention]` notes into
  advisor/MCP responses, pauses & escalates high-risk/unknown modded events
  even in `full_auto` mode, tracks 12 campaign delta types in SQLite, and
  persists sanitized intent-only advisor memory.
- **Galactic Community, Federations, Vassals, Fleets & Starbases**
  (`models.py`, `save_adapter.py`, `fog_of_war.py`, `projection.py`,
  `stellaris_fastparse.cpp`): strict Fog-of-War isolation, `kb_v5_` catalogs
  (resolutions, war goals, buildings, districts), new Military tab
  (`tab-military`), and `resolve_4x_script_id` governor mapping (~**1.86s**
  end-to-end load + full projection on 54 MB Stellaris 4.6.2 saves).
- **Floating Always-On-Top Compact `NSPanel` HUD** (`StellarisCouncilApp.mm`,
  `?compact=1`): toggle with `Cmd+Shift+H` or topbar button; stays over
  borderless-windowed Stellaris with shared native voice routing.
- **Accurate Edict eligibility, Active Research & Unity/Relics progression**
  (`knowledge.py`, `projection.py`, `save_adapter.py`): splits active+eligible
  edicts from locked edicts with unsatisfied reasons (trigger evaluation across
  ethics, civics, origin, gestalt/nomad, tech prerequisites including `OR`,
  traditions, strategic resources, and GalCom/modifier gates), shows currently
  researching technologies alongside alternatives with Cancel/Auto-Research,
  and surfaces Traditions, Ascension Perks, Relics, Planetary Ascension, Leaders
  (with Paradox Chinese metadata cleanup), Factions, Monthly Market Orders, and
  localized eligible Council Agendas.
- **Galaxy Map orientation fix & Region Lasso** (`ui/app.js`): defaults to
  Stellaris's true in-game 2D projection (`+X = West`, `+Y = South` ->
  `flipX=true, flipY=false`) with persistent Flip X/Y, Rotate 90°, and Reset
  controls, plus a **Select Region (`框选星域`)** lasso tool to pass target
  star clusters directly to the LLM.
- **16 toggleable bilingual Community Strategy Playbooks** (`playbooks.py`):
  curated Stellaris 4.x gameplay modules across 6 categories injected straight
  into the LLM system prompt & Governing Doctrine.
- **Controlled Self-Evolution Console** (`self_evolve.py`): repo-sandboxed
  code inspection/search, optional live game pause, unified-diff patch
  proposals, explicit human approval gate, automatic backup + `py_compile` +
  `unittest` verification with **auto-rollback on failure**, and 1-click manual
  rollback.
- **Bilingual UI (`zh-CN` / `en-US`)** (`ui/i18n.js`): extensible language
  registry synced with voice recognition locale, game localisation, playbooks,
  and LLM response language, with clean Fog-of-War copy free of spoiler
  parentheticals.
- **Native macOS Desktop App** (`Stellaris Council.app`, built via `make app`
  or `stellaris-council build-app`) with Daylight Chancellery UI, **native
  macOS `SFSpeechRecognizer` voice input** (`AVAudioEngine`, preferring
  on-device recognition), a voice/natural-language steering bar on **every**
  sub-window, live process diagnostics (`process_inspector.py`), and a new
  **「议程与日程」** tab.
- **Native LLM binding presets & live connectivity tester** (`llm_client.py`):
  one-click cards for **Google Gemini**, **OpenAI GPT**, **DeepSeek**,
  **通义千问 Qwen**, **OpenRouter**, **本地 Ollama**, and custom endpoints —
  just paste an API Key, refresh models, and click **测试连通性**.
- **Official Paradox Launcher integration** (`pdx_launcher.py`,
  `open-launcher` via `--pdxlGameDir`) staging a read-only symlink profile
  under `runtime/pdxl_profile/` without touching `stellaris.app`, preserving
  full Mods, Playsets, DLC, and Paradox account login while injecting
  `libstellaris_bridge.dylib` (and `libstellaris_mt.dylib` if installed).
- **Monthly-tick trade-deal safety guard** (`economy_guard.py`) tracking active
  `trade_deal` commitments and mid-month unrefreshed spends.
- Read-only local Clausewitz script indexer (`common/policies`, `common/edicts`,
  `common/technology`, `events/*.txt`) + online **Stellaris Paradox Wiki** API
  search (`knowledge.py`).
- Provider-neutral LLM strategist (`llm_client.py`, `advisor.py`: OpenAI-compatible
  endpoints such as DeepSeek / OpenAI / Qwen / OpenRouter / local Ollama, plus
  Google Gemini) with standing Governing Doctrine (`执政方针`) and approval modes
  (`advise` / `semi_auto` / `full_auto`).
- Interactive local **Web Console** (`stellaris-council ui` at `http://127.0.0.1:8765`).
- **Full MCP v0.3.0 server** (`mcp_server.py`): default read-only `stdio`,
  guarded control over `stdio` (`stellaris-council mcp --control`), and live
  HTTP JSON-RPC (`POST http://127.0.0.1:8765/mcp`) exposing Tools, Resources
  (`stellaris://status`, `schedule`, `active-events`, `attention`, `deltas`),
  Prompts (`strategic-briefing`, `event-triage`, `war-prep`), and `[attention]`
  notes so any external MCP-compatible agent can inspect and govern your empire.

```bash
# Build native macOS arm64 bridge dylib & desktop app
PYTHONPATH=src python3 -m stellaris_council build-bridge
make app   # or: PYTHONPATH=src python3 -m stellaris_council build-app

# Open official Paradox Launcher with bridge injected (preserves Mods/DLC/account)
PYTHONPATH=src python3 -m stellaris_council open-launcher
PYTHONPATH=src python3 -m stellaris_council open-launcher --dry-run

# Launch Stellaris directly with the bridge injected (auto-chains Stellaris_MT if installed)
bash scripts/run_stellaris_bridge_macos.command

# Open the interactive Web Console (also exposes POST http://127.0.0.1:8765/mcp)
PYTHONPATH=src python3 -m stellaris_council ui --open

# MCP server over stdio (read-only by default; add --control for guarded mutations)
PYTHONPATH=src python3 -m stellaris_council mcp --save "/path/to/save.sav"
PYTHONPATH=src python3 -m stellaris_council mcp --control

# CLI tools & tests
PYTHONPATH=src python3 -m stellaris_council demo --turns 2
PYTHONPATH=src python3 -m stellaris_council probe-install
PYTHONPATH=src python3 -m stellaris_council snapshot --all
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
  models.py            dataclasses for empires, planets, systems, deals, actions
  agents.py            StrategicAgent protocol + TemplateAgent (LLM stand-in)
  advisor.py           EmpireStrategist LLM loop + Governing Doctrine & approvals
  llm_client.py        stdlib OpenAI-compatible & Gemini client
  governor.py          deterministic planet/colony rules
  economy_guard.py     monthly-tick trade-deal safety guard
  fog_of_war.py        strict Fog-of-War & Intel anti-cheat filter
  playbooks.py         16 toggleable bilingual Stellaris 4.x strategy playbooks
  self_evolve.py       sandboxed diff-preview self-evolution with auto-rollback
  galaxy.py            hyperlane map, chokepoints & AI empire profiler
  knowledge.py         local Clausewitz script indexer + Paradox Wiki search
  council.py           the turn loop
  bridge.py            GameBridge protocol + MockBridge
  native_bridge.py     Unix-socket client & NativeMacBridge
  pdx_launcher.py      Paradox Launcher --pdxlGameDir read-only profile wrapper
  process_inspector.py live macOS process & injection diagnostics
  savefile.py          read-only Clausewitz .sav parser (with fast slicer)
  save_adapter.py      parsed save -> GameState (4.6.2 + fog telemetry)
  localisation.py      multi-language parameterized localisation resolver
  probe.py             installation and save probes
  views.py             JSON-friendly snapshot views
  mcp_server.py        MCP v0.2.0 server (stdio read-only/--control & HTTP /mcp)
  web_ui.py            Daylight Chancellery local Web Console + HTTP APIs
  ui/                  HTML, CSS, and canvas star-chart frontend
  demo.py              offline three-empire campaign
  cli.py               demo, probe, snapshot, ui, mcp, build-app, open-launcher
native/
  macos_bridge/        arm64 dylib injected via DYLD_INSERT_LIBRARIES
  macos_app/           native Cocoa + WKWebView wrapper (Stellaris Council.app)
tools/
  dump_macos_sdk.py    pure-Python Mach-O arm64 SDK dumper
scripts/
  run_stellaris_bridge_macos.command
docs/
  ARCHITECTURE.md
  ECOSYSTEM.md         existing projects and mods worth reusing
  MAC_BRIDGE.md        the macOS native-bridge plan
  MAC_PERFORMANCE.md   macOS CPU tuning and the multithread plugin
  MCP.md               MCP tool and client configuration
  ROADMAP.md
  TESTING.md           testing with and without a running game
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
