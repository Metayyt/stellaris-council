# Stellaris Council MCP Server

Stellaris Council exposes a standard **MCP (Model Context Protocol)** server over
both **stdio** and **HTTP JSON-RPC 2.0**, so you can plug it into Cursor, Codex,
Gemini CLI, Windsurf, or any MCP-compatible AI agent.

By default, **strict Fog-of-War masking** is enabled: uncontacted empires,
unexplored deep-space systems, AI stockpiles, hidden `delayed_event` timers, and
exact power numbers below `intel >= 90` are masked out so the agent cannot cheat
by reading spoilers from save files.

## Modes

| Mode | Command / Endpoint | Capabilities |
|---|---|---|
| Read-only (default) | `python3 -m stellaris_council mcp` | Fog-masked reads, galaxy topology, trade safety, event/Wiki lookup |
| Full Control (`--control`) | `python3 -m stellaris_council mcp --control` | All read tools + guarded writes (policies, edicts, research, colony directives, clock, Paradox Launcher) |
| Live HTTP MCP | `POST http://127.0.0.1:8765/mcp` | Available automatically whenever `Stellaris Council.app` or `stellaris-council ui` is open |

All control mutations pass through `EconomyAndTradeGuard` (preventing mid-month
trade-deal cancellation) and single-player safety checks.

## External Agent Configuration (`stdio` with full control)

```json
{
  "mcpServers": {
    "stellaris-council": {
      "command": "/usr/bin/python3",
      "args": [
        "-m",
        "stellaris_council",
        "mcp",
        "--control"
      ],
      "env": {
        "PYTHONPATH": "/Users/yuyuetao/Documents/game/stellaris-council/src"
      }
    }
  }
}
```

Pass `--no-fog` only if you intentionally want raw unmasked observer data.

## Read Tools (v0.3.0)

- `get_state`, `list_empires`, `get_player`, `get_empire`, `get_planets`, `get_planet`, `get_relations`, `reload_state`
- `get_galaxy_map`, `get_system`, `get_ai_empires`
- `get_trade_safety`, `get_policies_and_edicts`, `get_research_options`, `get_unity_and_relics`
- `get_attention`, `get_active_events`, `get_campaign_deltas`
- `get_galactic_community`, `get_diplomacy`, `get_fleets_wars`
- `lookup_event`, `lookup_mechanic`, `lookup_wiki`
- `get_bridge_status`, `get_governing_doctrine`, `get_strategy_playbooks`, `list_evolution_proposals`

## Control Tools (`--control` / `POST /mcp`)

- `set_governing_doctrine`, `set_strategy_playbooks`
- `apply_planet_directive`, `queue_planet_construction`, `queue_buildable`, `dry_run_action`, `enact_planet_decision`, `ascend_planet`
- `set_policy`, `toggle_edict`, `select_research`, `activate_tradition_or_perk`, `activate_relic`, `set_situation_approach`
- `select_event_option`, `run_until`, `control_game_clock` (`pause` / `resume` / `speed` / `sync`)
- `galcom_action`, `diplomacy_action`, `fleet_action`, `market_trade`
- `open_paradox_launcher`, `propose_self_evolution`
- `list_pending_actions`, `approve_pending_action`, `reject_pending_action`

## Resources & Prompts (v0.3.0)

- **Resources**: `stellaris://status`, `stellaris://schedule`, `stellaris://active-events`, `stellaris://attention`, `stellaris://deltas`
- **Prompts**: `strategic-briefing`, `event-triage`, `war-prep`
- **Attention middleware**: When open pop-up events or high-severity alerts await, `tools/call` appends a compact `[attention] ...` second content block (keeping `content[0]["text"]` pure JSON).
