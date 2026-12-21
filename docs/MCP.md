# Read-only MCP server

The `mcp` command exposes the save snapshot as a Model Context Protocol server
over stdio. It is **read-only**: no tool in this server can execute a game
action.

## Start it

```bash
cd /Users/yuyuetao/Documents/game/stellaris-council
PYTHONPATH=src python3 -m stellaris_council mcp --save "/path/to/save.sav"
```

If `--save` is omitted, the server resolves a save in this order:

1. `STELLARIS_SAVE`
2. the newest `.sav` in the game's user save directory
3. the bundled `curated_save_games/tutorial.sav`

Useful environment variables:

| Variable | Meaning |
|---|---|
| `STELLARIS_GAME_DIR` | Stellaris installation directory |
| `STELLARIS_SAVE` | Explicit `.sav` path |
| `STELLARIS_LANGUAGE` | Localisation language, default `english` |

## MCP client configuration

For a development checkout:

```json
{
  "mcpServers": {
    "stellaris-council": {
      "command": "/usr/bin/python3",
      "args": [
        "-m",
        "stellaris_council",
        "mcp",
        "--save",
        "/Users/you/Documents/Paradox Interactive/Stellaris/save games/latest.sav"
      ],
      "env": {
        "PYTHONPATH": "/Users/you/Documents/game/stellaris-council/src"
      }
    }
  }
}
```

If the package is installed with `pip install -e .`, use
`stellaris-council mcp --save ...` as the command instead.

## Tools

| Tool | Arguments | Result |
|---|---|---|
| `get_state` | `include_empires`, `include_planets` | Date, version, player id, empire/planet counts |
| `list_empires` | none | All empire ids, names, planet counts |
| `get_player` | `include_planets` | Player empire |
| `get_empire` | `empire_id`, `include_planets` | One empire; defaults to player |
| `get_planets` | `empire_id` | All planets owned by an empire |
| `get_planet` | `planet_id` | One planet |
| `get_relations` | `empire_id` | Relation records |
| `reload_state` | none | Re-read the save and replace the cache |

The state is loaded lazily on the first tool call and cached. Call
`reload_state` after the save changes.

## Protocol

- JSON-RPC 2.0 over newline-delimited stdio.
- `initialize` negotiates a protocol version from the client's request.
- `tools/list` and `tools/call` are implemented.
- Notifications receive no response.
- No write tools, no prompts, and no MCP resources yet.

## Example session

```text
initialize
tools/list
tools/call get_state {"include_empires": true}
tools/call get_player {"include_planets": true}
tools/call get_planet {"planet_id": "3"}
```

Tool errors (for example an unknown empire id) are returned as tool results
with `isError: true`, not as protocol errors.
