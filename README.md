<div align="center">

# Stellaris Council

**English** · [简体中文](README.zh-CN.md)

*An AI Grand Council for Stellaris — native to macOS Apple Silicon, allergic to cheating, and wired straight into the engine.*

![Platform](https://img.shields.io/badge/platform-macOS%20arm64-1b2b48)
![Stellaris](https://img.shields.io/badge/Stellaris-v4.6.2%20(9281)-1d5bd6)
![Python](https://img.shields.io/badge/python-3.9%2B%20zero--deps-0d7a5f)
![MCP](https://img.shields.io/badge/MCP-v0.3.0-b45309)
![License](https://img.shields.io/badge/license-MIT%20%2B%20NO%20CLAUDE-52627a)

</div>

---

## Why build this?

Every grand-strategy AI project hits the same wall: either you hand an LLM raw save files (congrats, it just read every Fallen Empire's fleet power and ruined the fog of war), or you make it micromanage every single holo-theatre (congrats, you just burned 50,000 tokens to fix amenities on a colony of 4 pops).

And worse — almost every open-source Stellaris bridge on the internet is **Windows-only**.

**Stellaris Council** flips that script on native macOS `arm64`:

> **LLMs decide what an empire wants. Deterministic governors handle what an empire needs.**

You talk (or speak!) to a Grand Council with a standing Governing Doctrine (*"play tall, tech-rush, never break our trade pact"*). It sees **only** what a real player sees, checks the exact monthly-tick trade math before spending a single mineral, researches real local Clausewitz scripts + the Paradox Wiki when weird anomalies fire, and executes **legal player UI commands** straight inside Stellaris — all from a sleek **Orch-style freely draggable workbench**, a floating macOS HUD, or **any MCP agent** you plug in.

---

## How It Works (Under the Hood)

No black boxes, no Windows VM, no editing `stellaris.app`. Here is every trick powering it:

### 1. Zero-Patch macOS `arm64` Native Injection (`native/macos_bridge/`)
- **Pure-Python Mach-O SDK Dumper (`tools/dump_macos_sdk.py`)**: Scans the installed universal Stellaris binary's `arm64` slice, parses Itanium RTTI vtables and `WriteMembers` (slot 21), and auto-generates `stellaris_macos_sdk.hpp` + `sdk_v462_arm64.json` — resolving **73/73 native `C*Command` factories** (out of 321 RTTI classes) and **12 verified `CDatabase` global pointers** (buildings, districts, zones, strategic resources, starbases, resolutions, relics, diplo actions, war goals, federation laws).
- **Safe Runtime Attachment**: Loaded via `DYLD_INSERT_LIBRARIES` with **zero `__TEXT` binary patches**, so it coexists peacefully with `TrueMultiThreadingStellaris`.
- **Strict Safety Gates**: Verifies the exact `LC_UUID` (`7187791D-5227-3B7C-A4D1-E39760ED1DA2`), uses `mach_vm_read_overwrite` for safe reads, enforces single-player lock (`num_players <= 1`), and pumps every mutation on the main thread via `NSOpenGLContext::flushBuffer` + `CFRunLoopTimer` only when `in_mid_tick == 0`.
- **Real Engine Refusal Strings**: Passes a stack `PdxString40` into `IsValid(&reason)` instead of `nullptr`, returning Stellaris's own localized refusal text (and powering zero-guesswork `dry_run_command` probing!).
- **Polymorphic `CBuildable*` Queue Safety**: Allocates buildables through the engine's `OperatorNew`, validates vtable slots 3 & 4 before posting `CAddBuildableToQueueCommand`, and cleanly gates still-unverified live pointers (`supported: false`) rather than risking a crash.

### 2. Official Paradox Launcher Sandbox (`pdx_launcher.py`)
- Launches the real Paradox Launcher with `--pdxlGameDir` pointed at a read-only symlink profile under `runtime/pdxl_profile/`.
- Keeps **100% of your Mods, Playsets, DLC, and Paradox account login**, injects `libstellaris_bridge.dylib` (and `libstellaris_mt.dylib` if installed) when you hit Play, and leaves `stellaris.app` completely untouched.

### 3. 22x+ Faster C++17 Save Parsing (`native/fast_parser/`)
- Stellaris 4.6.2 saves easily hit **54 MB** of Clausewitz text. Pure-Python regex slicing took `130.6s`.
- A tiny zero-dependency C++17 streaming parser (`libstellaris_fastparse.dylib`) with section whitelists + lazy `ClausewitzBlock` indexing + persistent `kb_v5_` script caches drops **full load + localisation + Fog-of-War + all projections** down to **`1.86s`** on a real 2214 save (including Galactic Community, Federations, Starbases, 60 fleets, 13 archaeological sites, and 13 indexed `common/` catalogs).

### 4. Strict Fog-of-War & Monthly Trade-Deal Guard
- **Anti-Cheat Visibility (`fog_of_war.py`)**: Masks unexplored deep-space systems, uncontacted empires, non-player starbases/fleets/traditions/relics/leaders/factions, hidden `delayed_event` timers, and exact power floats below `intel 90`.
- **1:1 Player–LLM–MCP Parity (`projection.py`)**: The Web Console, built-in strategist, and external MCP agents all read from the exact same projected truth.
- **No More Accidental Broken Deals (`economy_guard.py`)**: Tracks active monthly `trade_deal` commitments plus mid-month unrefreshed spends (`UnrefreshedSpendLedger`) so neither the LLM nor a quick click accidentally zeroes out a mineral/energy pact.
- **Attention Loop, Risk Tiering & SQLite Journal (`attention.py`, `journal.py`)**: Surfaces idle research/agendas/offers with clickable drill-down links, hard-pauses and escalates high-risk or unknown/modded events even in `full_auto` mode, diffs 12 campaign delta types in SQLite, and sanitizes past AI replies so volatile old numbers never get hallucinated back.

### 5. Orch-Style Spatial Workbench, Voice Input & Native macOS HUD
- **Freely Movable Workbench (`ui/`)**: Daylight Chancellery light theme (Prussian indigo reserved strictly for the star map canvas!) with:
  - **4 Layout Presets**: `Standard`, **`Free Canvas (Orch)`** (freely draggable, corner-resizable, collapsible, maximizable floating module windows with a bottom Module Dock!), `Map Focus`, and `War Room`.
  - **Resizable Split Pane** + collapsible Council drawer (`Cmd+\`), drag-to-reorder `.card` blocks, **Pop-Out (`⤢`)** buttons, and `localStorage` persistence (`sc_workbench_v1`).
  - **Spotlight Command Palette (`Cmd+K`)** for instant fuzzy jumps across tabs, layouts, fleets, and live game clock controls (`Space` pause/resume, `1`–`5` speed).
  - **Floating Always-On-Top macOS `NSPanel` HUD (`Cmd+Shift+H`)**: Stays floating over borderless-windowed Stellaris with **continuous multi-segment on-device `SFSpeechRecognizer` dictation** (auto-rotating before Apple's 60s limit, voice history recovery `↺`, resizable composer), routed cleanly to whichever window pressed the mic.
- **Pre-Injected Strategic Briefing & Dual-Mode Council (`briefing.py`, `advisor.py`)**: Front-loads a cached ~1.6K-token empire + spatial dossier (including visited **megastructures/ringworlds**, nearest uncolonized habitable planets with exact cardinal directions, economy/trade safety, and fixed agenda percentages) so offline **`Review Mode`** answers questions in **0–1 tool calls** with anti-thrashing circuit breakers and guaranteed final synthesis — automatically switching to **`Live Command Mode`** when the game is running.
- **Hierarchical Streaming Deep-Thinking & Markdown Chat (`llm_client.py`, `ui/markdown.js`)**: Streams live reasoning tokens and tool timelines via `POST /api/chat/stream` (SSE) inside a collapsible **Deep Thinking** disclosure with spinning ring + elapsed timer (auto-collapsing on completion), renders **unboxed** editorial Markdown replies (GFM tables, headings, task lists, fenced code blocks with 1-click Copy) opposite **boxed** user prompts, and supports **Stop Generating**, **Smart Scroll Lock (`↓`)**, **Regenerate**, and **Edit & Resend**.
- **True Stellaris 2D Map Orientation**: Verified `+X = West, +Y = South` projection (`flipX=true, flipY=false`) with Flip/Rotate controls and a **Lasso Region Select** tool to tell the AI exactly which cluster to fortify or invade.
- **16 Toggleable Community Strategy Playbooks (`playbooks.py`)** across 6 categories, **Bilingual UI (`zh-CN` / `en-US`)** with 100% key parity, and **Repo-Sandboxed Self-Evolution (`self_evolve.py`)** — letting the LLM inspect console code, pause the game, propose a unified diff, and (only after your approval!) auto-backup, run `py_compile` + `unittest`, and **auto-rollback on failure**.

### 6. Native Multi-Provider LLM & Universal MCP v0.3.0
- Zero-dependency REST client (`llm_client.py`) with one-click presets for **Google Gemini**, **OpenAI GPT**, **DeepSeek**, **Qwen**, **OpenRouter**, **local Ollama**, and custom endpoints — complete with live connectivity tests, model listing, and **full Gemini `thoughtSignature` preservation + parallel tool-response coalescing** (no more HTTP 400 on thinking models!).
- **MCP v0.3.0 (`mcp_server.py`)**: Read-only `stdio` by default, guarded `--control` mode, and live `POST http://127.0.0.1:8765/mcp` exposing **Tools**, **Resources** (`stellaris://status`, `schedule`, `active-events`, `attention`, `deltas`), **Prompts** (`strategic-briefing`, `event-triage`, `war-prep`), and `[attention]` middleware blocks.

```text
          Slow Loop: doctrine, diplomacy, role-play, wiki & event triage
  ┌─────────────────────────────────────────────────────────────────────┐
  │  Built-in LLM Council / Voice / External MCP v0.3.0 Agents         │
  │  (Gemini · OpenAI · DeepSeek · Qwen · OpenRouter · Ollama)         │
  └───────────────────────────────┬─────────────────────────────────────┘
                                  │ directives & guarded intents
  ┌───────────────────────────────▼─────────────────────────────────────┐
  │  PlanetGovernor + EconomyAndTradeGuard + Attention + SQLite Journal │
  └───────────────────────────────┬─────────────────────────────────────┘
                                  │ player-legal C*Command + IsValid()
  ┌───────────────────────────────▼─────────────────────────────────────┐
  │  libstellaris_bridge.dylib (macOS arm64, Unix JSON-RPC, zero patch) │
  └───────────────────────────────┬─────────────────────────────────────┘
                                  │ DYLD_INSERT_LIBRARIES
                          [ Stellaris v4.6.2 ]
```

---

## Quick Start (3 Steps)

```bash
# 1. Build native macOS arm64 bridge, C++ fast parser & desktop app
PYTHONPATH=src python3 -m stellaris_council build-bridge
bash native/fast_parser/build_fastparse.sh
make app

# 2. Launch the official Paradox Launcher with the bridge mounted
PYTHONPATH=src python3 -m stellaris_council open-launcher

# 3. Open the Console (also starts HTTP MCP at http://127.0.0.1:8765/mcp)
open "Stellaris Council.app"
# Or run in your browser:
PYTHONPATH=src python3 -m stellaris_council ui --open
```

> **Requirements**: Python 3.9+, macOS Apple Silicon (`arm64`) for the native bridge/app (offline simulation, save parser & MCP work everywhere). **Zero third-party Python dependencies.**

### Handy Commands

```bash
PYTHONPATH=src python3 -m stellaris_council mcp                      # read-only stdio MCP
PYTHONPATH=src python3 -m stellaris_council mcp --control            # guarded control stdio MCP
PYTHONPATH=src python3 -m stellaris_council demo --turns 2           # offline 3-empire demo
PYTHONPATH=src python3 -m stellaris_council probe-install            # inspect installed Stellaris
PYTHONPATH=src python3 -m unittest discover -s tests -v              # 50+ unit tests
STELLARIS_RUN_INTEGRATION=1 PYTHONPATH=src python3 -m unittest discover -s tests -v
```

### Workbench Shortcuts

| Shortcut | Action |
|---|---|
| `Cmd+K` / `Ctrl+K` | Open Spotlight Command Palette |
| `Cmd+\` / `Ctrl+\` | Toggle Council sidebar |
| `Cmd+Shift+H` | Toggle floating always-on-top `NSPanel` HUD (`Stellaris Council.app`) |
| `Space` | Pause / Resume game |
| `1` – `5` | Set game speed `1x` – `5x` |
| Double-click divider | Reset Council sidebar width |
| Double-click panel header | Shade / collapse floating Orch panel |

---

## Live Status Matrix (Honest Preview)

| Capability | Status |
|---|---|
| Save parsing (`4.6.2` 54 MB) + strict Fog-of-War + 13 `kb_v5_` catalogs | Verified live (`1.86s` end-to-end) |
| Native command factories (`73/73`) + 12 DB globals + `IsValid(&reason)` | Verified via Mach-O dump & dummy-host selftest |
| Policies, edicts (filtered), research (+cancel/auto), agendas, traditions, perks, relics, situations, decisions, market, GalCom, diplo, fleets, claims | Wired & unit-tested |
| `queue_buildable` (`building` / `district` / `zone` / `starbase_*`) | Wired & vtable-checked (`ship` & `blocker` safely gated) |
| Live RAM `CEventWindow` enumeration & `PostEventOptionSelection` | Safely gated (`supported: false`) pending live in-game offset capture |
| Orch workbench UI, `Cmd+K` palette, `NSPanel` HUD, on-device voice, bilingual `zh-CN`/`en-US` | Verified & built (`arm64` codesigned) |
| Self-Evolution (unified diff, approval gate, auto-test, auto-rollback) | Verified & unit-tested |
| MCP v0.3.0 (Tools + Resources + Prompts + `[attention]` blocks) | Verified & unit-tested |

---

## Repository Layout

```text
src/stellaris_council/
  advisor.py           LLM strategist loop, doctrine, escalation & self-evolution tools
  attention.py         Live attention snapshot, [attention] notes & run_until stepper
  bridge.py            GameBridge protocol + MockBridge
  economy_guard.py     Monthly-tick trade-deal safety guard & unrefreshed spend ledger
  fog_of_war.py        Strict Fog-of-War & Intel-tiered anti-cheat masking
  galaxy.py            Hyperlane map, chokepoints & AI empire profiler
  governor.py          Deterministic planet governor + Stellaris 4.x script ID mapping
  journal.py           SQLite campaign delta detector + intent-only sanitized memory
  knowledge.py         Read-only Clausewitz script indexer (kb_v5_) + risk tiering + Wiki
  llm_client.py        Zero-dep OpenAI-compatible & Gemini client (full thoughtSignature)
  localisation.py      Multi-language parameterized localisation resolver
  mcp_server.py        MCP v0.3.0 server (Tools, Resources, Prompts, stdio & HTTP /mcp)
  models.py            Empire, planet, system, fleet, starbase, GalCom, federation dataclasses
  native_bridge.py     Unix JSON-RPC client, idempotency receipts & 47 wired native cmds
  pdx_launcher.py      Official Paradox Launcher --pdxlGameDir symlink sandbox
  playbooks.py         16 toggleable bilingual Stellaris 4.x community strategy modules
  projection.py        1:1 Player–LLM–MCP view layer (empire, schedule, GalCom, diplo, fleets)
  save_adapter.py      Fast parsed save -> GameState (Stellaris 4.6.2)
  savefile.py          Clausewitz parser wrapper backed by libstellaris_fastparse.dylib
  self_evolve.py       Repo-sandboxed diff proposal engine with auto-backup & auto-rollback
  web_ui.py            Daylight Chancellery HTTP server & API routes
  ui/                  Orch-style draggable workbench, Cmd+K palette, star chart & i18n.js
native/
  fast_parser/         Zero-dep C++17 streaming save parser
  macos_bridge/        arm64 dylib injected via DYLD_INSERT_LIBRARIES
  macos_app/           Native Cocoa + WKWebView + NSPanel HUD + SFSpeechRecognizer app
tools/
  dump_macos_sdk.py    Pure-Python Mach-O arm64 RTTI & command factory dumper
docs/
  ARCHITECTURE.md  ECOSYSTEM.md  MAC_BRIDGE.md  MAC_PERFORMANCE.md  MCP.md  ROADMAP.md  TESTING.md
```

## Ecosystem Comparison

- [OGAS](https://github.com/V2t-Nostalgia/OGAS) — Closest governance concept, Windows-only & closed native runtime (GPL-3.0; benchmark only, zero code copied).
- [Yidhar/stellaris-mcp](https://github.com/Yidhar/stellaris-mcp) — Best Windows execution-layer reference (MIT).
- [WDRSJ/stellaris-ai-player](https://github.com/WDRSJ/stellaris-ai-player) — Broad Windows command coverage (MIT).
- [gitmaan/stellaris-companion](https://github.com/gitmaan/stellaris-companion) — Great read-only macOS companion & UX inspiration (MIT).

See [docs/ECOSYSTEM.md](docs/ECOSYSTEM.md) and [docs/MCP.md](docs/MCP.md) for deeper notes.

---

## License

**MIT + NO CLAUDE.** See [LICENSE](LICENSE).

This is not the standard MIT License and is not an OSI-approved license. The MIT permissions are subject to an additional restriction: the Software may not be used by Claude, Anthropic PBC, or their AI products and services without prior written permission. Third-party components remain under their own licenses.

*Not affiliated with Paradox Interactive. Stellaris is a trademark of Paradox Interactive AB.*
