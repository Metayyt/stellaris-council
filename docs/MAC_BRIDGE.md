# macOS bridge plan

This document is a plan, not a claim that the bridge is implemented.

## Goal

Give the council a native macOS path from `PlanetDirective` to real in-game
actions, without requiring a Windows VM. The first usable version may be
read-only or semi-automatic; full command execution is a later milestone.

## What we know

- Stellaris 4.5+ ships as a universal (arm64 + x86_64) macOS binary.
- TrueMultiThreadingStellaris already loads a native `arm64` dylib into the
  running game with `DYLD_INSERT_LIBRARIES`.
- Yidhar's Windows bridge uses:
  - a C++ DLL;
  - MinHook;
  - a hook on `IDXGISwapChain::Present`;
  - a Windows named pipe;
  - a TypeScript MCP server.
- OGAS's Windows runtime hooks `CGameIdler::Idle` and
  `CCountryAI::Update` to dispatch commands on the game's main thread and to
  take over an AI empire.
- The macOS build does not have DXGI. Any hook on the render path must be
  re-researched for the Mach-O game binary.

## Recommended path

### Stage 0: read-only

Build a bridge that only reads. It should never call `execute`.

Options:

1. Parse `.sav` files with a mature parser (`jomini` or Companion's Rust
   parser).
2. Parse the game's log output if a script mod is installed.
3. Expose the result through an MCP server or a local HTTP API.

Why start here:

- no injection;
- no risk of corrupting a save;
- gives the LLM a useful state snapshot;
- lets the governor and role-play layers be developed in parallel.

### Stage 1: console bridge

The LLM/agent writes a list of console commands. A human opens the console and
runs `run ai_commands.txt`.

Pros:

- no native code;
- works for tests and authoring;
- useful for validating the quality of LLM decisions.

Cons:

- not autonomous;
- console commands can bypass game rules and disable achievements;
- `run` is not a real-time API.

This is the shortest path to testing the "AI governor" experience, even though
it is not the final product.

### Stage 2: native bridge

Take the MIT-licensed Yidhar bridge as the base and replace the Windows-specific
parts:

| Windows piece | macOS replacement |
|---|---|
| `stellaris_bridge.dll` | `libstellaris_bridge.dylib` |
| DLL injection / plugin launcher | `DYLD_INSERT_LIBRARIES` or a small launcher wrapper |
| MinHook | a Mach-O inline-hook library or custom trampolines |
| `IDXGISwapChain::Present` | a main-thread render/idle hook, re-researched on the Mac binary |
| Windows named pipe | Unix domain socket or localhost TCP |
| PE timestamp / build check | Mach-O `LC_UUID` and/or code-signature hash check |
| `.NET`/Windows launcher setup | a `.command` script or a native launcher |

Do not assume class names and offsets are identical to Windows. Use the Mac
binary, its symbols (if present), and signature scanning. Gate every hook on an
exact build check. If the build is unknown, load with zero hooks and expose only
read-only behavior.

Candidate hook areas to investigate:

- main thread idle / game loop (`CGameIdler::Idle` was used on Windows);
- render/present path;
- a stable command-dispatch function used by the game's own UI.

The hook must execute game mutations on the game's main thread, not on the IPC
thread. This is the same rule Yidhar and OGAS follow on Windows.

### Stage 3: native AI empire takeover

To replace a native AI empire, the bridge must:

1. identify the `CCountryAI` (or equivalent) object for that empire;
2. stop or bypass its decision update;
3. block its outgoing commands;
4. send only council-approved commands;
5. release the empire cleanly when the player takes it back.

This is the most invasive part. Keep it off by default and require explicit
consent per campaign.

## IPC shape

A minimal protocol:

```json
{"id": 1, "op": "observe"}
{"id": 1, "ok": true, "result": {"turn": 42, "empires": []}}
{"id": 2, "op": "execute", "action": {"kind": "queue_building", "planet_id": "p1", "payload": {"building": "research_lab"}}}
{"id": 2, "ok": true, "result": {"detail": "queued research_lab"}}
```

Use a version field, request ids, timeouts, and a single-writer queue. The MCP
server should be a client of this protocol, not a second writer.

## Testing

- Unit tests against a mock bridge.
- Golden tests for action generation.
- Read-only tests against real saves.
- Manual tests in a throwaway single-player campaign.
- Version-mismatch tests: unknown build must refuse to hook.
- Save backup/restore around every manual test.
- No multiplayer or Ironman tests until the single-player path is stable.

## Distribution

For personal use, an unsigned dylib is enough. For public distribution:

- sign and notarize the dylib and launcher;
- publish source and build instructions;
- publish the supported game builds;
- make uninstall a single documented step;
- warn about antivirus false positives and Gatekeeper quarantine.

## Non-goals

- No bypassing DRM or unlocking DLC.
- No memory editing to grant resources.
- No silent installation into the game bundle.
- No support for a game build that has not been explicitly verified.
