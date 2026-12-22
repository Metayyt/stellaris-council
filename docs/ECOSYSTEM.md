# Ecosystem notes

Last reviewed: 2026-12-21. Stellaris versions and mod compatibility move fast;
treat every "works on 4.6" claim as unverified unless it is tested in this
repository.

## Execution-layer bridges

These are the projects that can actually turn an LLM decision into a game
command.

| Project | License | Platform | What it gives us | Use in this project |
|---|---|---|---|---|
| [Yidhar/stellaris-mcp](https://github.com/Yidhar/stellaris-mcp) | MIT | Windows x64 | C++ bridge, DXGI/Present hook, named-pipe IPC, TypeScript MCP server, 29 native tools | **Best macOS bridge base.** Reuse the MCP/tool layer; port the C++ bridge to a dylib + Unix socket. |
| [Stellaris AI Player](https://github.com/WDRSJ/stellaris-ai-player) | MIT | Windows x64 | End-to-end MCP + native bridge + minister/agent deployment | Reference for the strategic loop. Created 2026-12-21; very little community validation. |
| [OGAS](https://github.com/V2t-Nostalgia/OGAS) | GPL-3.0 | Windows x64 | Multi-department agents, persistent plans, execution broker, AI-empire takeover, optional Galaxy Meeting | **Design reference only.** Native runtime is not published as source, so it cannot be ported directly. GPL code would also change this project's license if copied. |
| [Austin6868/stellaris-mcp](https://github.com/Austin6868/stellaris-mcp) | None | Windows x64 | Python MCP + `version.dll` loader + core DLL | Do not copy without permission: no license means all rights reserved. |
| [TrueMultiThreadingStellaris](https://github.com/tom63001/TrueMultiThreadingStellaris) | MIT | Windows, macOS arm64 | `DYLD_INSERT_LIBRARIES`, Mach-O trampolines, Apple Silicon port | Proof that dylib injection is possible on macOS. Also a candidate performance dependency. |

Key details from Yidhar's README:

- The bridge is a C++ DLL built with MinHook.
- It hooks `IDXGISwapChain::Present`, runs requests on the game's main thread,
  and uses a Windows named pipe for IPC.
- The MCP server is TypeScript/Node, so it is already portable.
- The tool catalog includes state queries and native commands such as
  `stellaris_select_research`, `stellaris_resolve_event`, and
  `stellaris_reinforce_fleet`.

That split is exactly what a macOS port wants: replace the native bridge, keep
the MCP server and the agent-facing contract.

## Save/state analysis

These tools are read-only but useful for the first macOS milestone.

| Project | License | Notes |
|---|---|---|
| [Stellaris Companion](https://github.com/gitmaan/stellaris-companion) | MIT | Explicit Windows/macOS/Linux support. Ships an Apple Silicon and Intel `.dmg`. Rust save parser built on `jomini`, SQLite history, MCP Relay for Claude/Codex/Cursor. **Read-only.** |
| [nickbabcock/jomini](https://github.com/nickbabcock/jomini) | MIT | Low-level parser for Paradox save/game files; TypeScript. |
| [ptmcg/ClauseWizard](https://github.com/ptmcg/ClauseWizard) | GPL-3.0 | Python parser for Clausewitz files. Useful as reference, but GPL; avoid mixing into this MIT + NO CLAUDE core. |
| [megidragon/stellaris-mcp-interface](https://github.com/megidragon/stellaris-mcp-interface) | No license | Script mod writes `game.log`; Node server parses saves; commands go to `ai_commands.txt` and need a human `run`. Designed for 4.3.1. Useful proof of the semi-automatic path, but stale. |

Companion is the easiest way to get real macOS save data into an LLM workflow
today. Its MCP Relay is read-only; it does not execute commands.

## Economy and colony automation mods

These are candidates for the deterministic governor layer. The point is not to
let a mod run the whole empire; it is to let the LLM choose a **plan** and let
the mod/script execute the routine.

| Mod | Steam Workshop | Status | Fit |
|---|---|---|---|
| **Better Colony Automation: Automation Overhaul** | [3358362085](https://steamcommunity.com/sharedfiles/filedetails/?id=3358362085) | Page currently says 4.5 | Very close to our governor: builds, demolishes, transitions, and respects resource/plan controls. Check 4.6.2 compatibility before relying on it. |
| **Better Performance & Utilities** | [2475302050](https://steamcommunity.com/sharedfiles/filedetails/?id=2475302050) | Page currently says 4.5 | Script-only, Mac-friendly. Performance reduction, automatic demotion, migration, AI construction limits. Good cleanup/performance layer. |
| **Improved Planet and Sector Automation** | [1764704051](https://steamcommunity.com/sharedfiles/filedetails/?id=1764704051) | Older | Historical design reference for planet/sector automation. Check current compatibility. |
| **Stellar AI** | [3610149307](https://steamcommunity.com/sharedfiles/filedetails/?id=3610149307) | Updated for 4.6.x, last page update 2026-12-21 | Current AI overhaul candidate: better economy, research, war decisions, intel, diplomacy, and resource trading. Pure script, so Mac-compatible. Not open source; other AI overhauls need patches. |
| **Stellar AI Ship Designs** | [3648445904](https://steamcommunity.com/sharedfiles/filedetails/?id=3648445904) | 4.6.x companion | Optional ship-design add-on for Stellar AI. Recommended with Stellar AI unless using a ship overhaul such as NSC3. |
| **More AI Personalities** | [701432146](https://steamcommunity.com/sharedfiles/filedetails/?id=701432146) | Page currently says 4.4 | Role-play/AI diversity. Useful if a native-AI empire should keep a stable personality while an LLM writes its goals. |
| **Expanded Espionage and Diplomacy** | [2574175110](https://steamcommunity.com/sharedfiles/filedetails/?id=2574175110) | Page currently says 4.4 | More diplomatic actions, resolutions, and opinion modifiers. Candidate for giving LLM diplomacy more legal verbs. |

Open-source AI mod reference:

- [Anbeeld/ACAI](https://github.com/Anbeeld/ACAI) — pure Clausewitz-script AI
  overhaul. The repository README currently targets Stellaris 2.1.3, so treat it
  as an architecture/scripting reference, not a 4.6 dependency.
- **StarNet AI** (1712760331) and **StarTech AI** (2494712590) are the famous
  older AI overhauls, but their Workshop pages were last updated in 2024. Do not
  assume they work on 4.6.2; prefer Stellar AI for the current patch.
- Do not run multiple AI overhauls together. Stellar AI's page explicitly says
  other AI overhauls need compatibility patches and that economy/personality/
  diplomacy overhauls can conflict.

## Role-play and dialogue

| Project | License | Notes |
|---|---|---|
| [SLLM / SteLLaris Missive](https://github.com/kissginaa/SLLM-Stellaris-Missive-) | GPL-3.0 | Electron app + Workshop mod + `command-bridge.dll`. AI conversations with in-game leaders, then writes results back. Windows x64, Stellaris 4.5.2/4.5.3 only. Best reference for "conversation becomes a real diplomatic action". |
| [Stellaris AI Player](https://github.com/WDRSJ/stellaris-ai-player) | MIT | Has a "minister" skill and a complete MCP loop. Reference for structured agent play. |
| [OGAS](https://github.com/V2t-Nostalgia/OGAS) | GPL-3.0 | Departments, plans, approvals, receipts, BYOA, Galaxy Meeting. Best reference for governance architecture. |

## Multi-agent orchestration reference

[kr4t0n/stellaris](https://github.com/kr4t0n/stellaris) is **not a Stellaris
game mod**. It is an independent MIT-licensed "society of autonomous CLI
agents" with a shared board, stable agent identities, memory, a scheduler,
runners, and MCP verbs. Despite the name collision, it is a useful reference for:

- a shared event log instead of hidden agent-to-agent state;
- an explicit scheduler that moves messages and enforces limits;
- per-agent memory that survives across campaigns;
- a board/runner split that works across machines.

Do not import it wholesale. Borrow the patterns that fit a game turn loop.

## Recommended reuse order

1. **MCP contract and tool schema** from Yidhar (MIT).
2. **Save parsing** from Companion's Rust parser or `jomini` (MIT).
3. **Injection pattern** from TrueMultiThreadingStellaris (MIT, macOS arm64).
4. **Governor rules** inspired by Better Colony Automation and the game's own
   colony automation scripts.
5. **Persona/diplomacy vocabulary** inspired by More AI Personalities,
   Expanded Espionage and Diplomacy, SLLM, and OGAS.
6. **Multi-agent scheduler** patterns from kr4t0n/stellaris.

## What not to do

- Do not vendor OGAS's native runtime; it is not published as source and is
  Windows-only.
- Do not copy Austin6868's code without a license.
- Do not copy SLLM's GPL code into this MIT + NO CLAUDE core unless you are
  willing to accept the resulting GPL obligations for the combined work.
- Do not assume a 4.5 mod works on 4.6.2. Test it in a throwaway save.
- Do not let an LLM directly call every game command. Keep a whitelist, budgets,
  and receipts.
