# Testing and development against a real Stellaris installation

## Short answer

**The game does not need to be running for the read-only milestones.**
Parsing a `.sav`, probing the installation, and exercising the council with a
mock state all work while Stellaris is closed.

The game **does** need to be running for:

- console-bridge tests (`ai_commands.txt` + `run`);
- native dylib injection tests;
- native AI-empire takeover tests;
- any test that checks UI behavior.

## What was found on the current machine

- Installation:
  `/Users/yuyuetao/Library/Application Support/Steam/steamapps/common/Stellaris`
- Version: `Corona Borealis v4.6.2 (9281)`
- Binary: universal `x86_64 arm64`
- arm64 UUID: `7187791D-5227-3B7C-A4D1-E39760ED1DA2`
- Signature: ad-hoc, linker-signed (`flags=0x20002`), no team identifier
- User data: `~/Documents/Paradox Interactive/Stellaris` does not exist yet
- Save folder: not created yet, zero saves
- Bundled save: `curated_save_games/tutorial.sav` (version `Libra v3.4.0 Dev`)

The old bundled save is enough to develop the text parser. It is not enough to
prove 4.6.2 compatibility. A current save is needed for that.

The arm64 UUID matches the UUID used by TrueMultiThreadingStellaris, and the
binary is ad-hoc signed without a hardened-runtime flag. That is consistent
with the existing `DYLD_INSERT_LIBRARIES` macOS performance mod and means a
dylib bridge is plausible, though the hook offsets still need to be researched.

## Test levels

| Level | Needs game process? | Needs a save? | Purpose |
|---|---|---|---|
| Unit tests | No | No | models, governor, council, parser |
| Install probe | No | No | version, binary architecture, signatures, paths |
| Save parser | No | Yes | read-only state extraction |
| Console bridge | Yes | Yes | generate `ai_commands.txt`, run it manually |
| Native dylib | Yes | Yes | main-thread hook, IPC, real actions |
| AI takeover | Yes | Yes | replace native AI for selected empires |

## Commands

```bash
cd /Users/yuyuetao/Documents/game/stellaris-council

PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m stellaris_council probe-install
PYTHONPATH=src python3 -m stellaris_council probe-save
```

`probe-save` defaults to the bundled tutorial save. To inspect a real save:

```bash
PYTHONPATH=src python3 -m stellaris_council probe-save \
  --save "$HOME/Documents/Paradox Interactive/Stellaris/save games/<name>.sav"
```

Use a copy of the save, not the live file, if the game is running.

## Getting a 4.6.2 save

1. Launch Stellaris from Steam.
2. Start a normal single-player game (not Ironman).
3. Save once.
4. Close the game.
5. Run `probe-save --save <that file>`.

The first save also creates the user-data directory and lets us verify the
current 4.6.2 format. Do not use a campaign you care about for write tests.

## Development loop

### Read-only loop

```text
real or bundled save
  -> savefile.py parser
  -> GameState adapter (next milestone)
  -> strategic agents / MCP
```

This loop is safe, repeatable, and works while the game is closed. It should be
the first real integration target.

### Console loop

Generate a command file, then run it in the game:

```text
LLM plan
  -> command list
  -> ai_commands.txt
  -> human opens console and runs `run ai_commands.txt`
  -> next save confirms the result
```

Console commands may disable achievements and can bypass game rules. Use them
only in throwaway single-player saves.

### Native loop

```text
agent
  -> bridge protocol
  -> libstellaris_bridge.dylib
  -> game main thread
  -> game command pipeline
  -> receipt
  -> next observation
```

A native bridge must:

- check the game version/UUID before installing any hook;
- refuse unknown builds;
- never expose a network listener by default;
- keep a log of every action;
- run only on a throwaway save during development.

## CI vs local tests

- CI runs unit tests, parser tests, and the demo on Linux and macOS without the
  game.
- Installed-game probes are skipped automatically when the game directory is
  absent.
- Local macOS tests additionally parse the bundled tutorial save and inspect
  the installed binary.

## Current limitations

- The parser is a generic full-text parser. The 16 MB bundled save takes about
  four seconds on the development machine. A very large modern save may be
  slower; a streaming/selected-block parser is a likely optimization.
- No 4.6.2 save has been tested yet because no save exists in the user-data
  directory.
- The native bridge is not implemented.
