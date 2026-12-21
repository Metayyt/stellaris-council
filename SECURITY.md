# Security

This project is pre-alpha. Do not attach it to a running game or a save you
care about yet.

Report a vulnerability privately through GitHub's security advisory feature for
this repository. Do not open a public issue for an exploitable bridge or
injection problem.

The eventual native bridge will load code into a game process. That makes the
following security properties mandatory:

- the bridge must refuse unknown game builds;
- the bridge must not expose a network listener by default;
- the bridge must not programmatically install itself into the game bundle;
- the bridge must not download or execute updates;
- every game action must be logged with an actor and a rationale.

Please see [docs/MAC_BRIDGE.md](docs/MAC_BRIDGE.md) for the planned trust
boundaries.
