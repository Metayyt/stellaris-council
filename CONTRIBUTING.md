# Contributing

This is an early-stage project. Small, well-scoped pull requests are easier to
review than large rewrites.

## Development

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m stellaris_council demo --turns 2
```

Python 3.9+ is required. Keep the core dependency-free unless there is a clear
reason to add a package.

This project is licensed under **MIT + NO CLAUDE** (see `LICENSE`), not the
standard MIT License. Contributions are accepted under the same terms.
Third-party code remains subject to its original license.

## Ground rules

1. Do not commit save files, API keys, game binaries, or local logs.
2. Do not add a bridge action without a corresponding model, validation, and
   audit path.
3. Keep the strategic layer free of direct game mutation. It writes messages
   and directives; the governor writes actions; the bridge executes.
4. Do not copy code from projects with incompatible licenses:
   - MIT: Yidhar's bridge, Stellaris Companion, TrueMultiThreadingStellaris.
   - GPL: OGAS, SLLM, ClauseWizard. Reference only unless the combined work is
     intentionally GPL.
   - No license: Austin6868's MCP, megidragon's interface. Do not copy.
5. New game-facing behavior must be tested on a throwaway save. Back up first.
6. Single-player only by default. Multiplayer is a separate consenting mode.

## Commit style

Short imperative subject. Example:

```text
Add a deterministic housing rule
Document the macOS named-pipe replacement
Reject directives for unowned planets
```

## Issues

Useful issue reports include:

- the game version and checksum;
- macOS version and CPU architecture;
- whether the save is modded;
- whether the issue is read-only, console, or native-bridge related;
- a minimal reproduction, if possible.
