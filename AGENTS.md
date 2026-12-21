# Agent instructions

This file is for coding agents working in this repository.

## Commands

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m stellaris_council demo --turns 2
```

## Invariants

- The core package has no third-party dependencies and supports Python 3.9+.
- `StrategicAgent` returns `AgentDecision`; it must not call the bridge.
- `PlanetGovernor` is deterministic. Do not add LLM calls to it.
- `GameBridge.execute` is the only mutation path.
- Every action must carry an `actor` and a `rationale`.
- Tests must pass without a game installation, an API key, or network access.
- Do not copy GPL or unlicensed code. See `docs/ECOSYSTEM.md`.

## Where to change things

- New state fields: `src/stellaris_council/models.py`.
- New planet rules: `src/stellaris_council/governor.py`.
- New agent behavior: `src/stellaris_council/agents.py`.
- New execution backend: `src/stellaris_council/bridge.py`.
- Turn scheduling / multi-agent coordination: `src/stellaris_council/council.py`.
- Design notes: `docs/`.
