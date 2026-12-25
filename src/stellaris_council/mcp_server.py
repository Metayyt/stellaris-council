"""MCP (Model Context Protocol) server over stdio and HTTP JSON-RPC 2.0.

By default, ``McpServer(store)`` is **strictly read-only** and applies
``apply_fog_of_war`` so external agents cannot cheat with hidden save data.

When ``allow_control=True`` is explicitly enabled (via
``stellaris-council mcp --control`` or the local Web Console's ``POST /mcp``),
the server additionally exposes guarded governance tools (planet directives,
construction, policies, edicts, research, decisions, traditions/perks, game
clock, Paradox Launcher opening, and approval queue management). Every mutation
passes through ``EmpireStrategist`` / ``NativeMacBridge`` /
``EconomyAndTradeGuard``.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .attention import (
    build_attention_snapshot,
    format_attention_note,
    run_until as run_until_loop,
)
from .economy_guard import EconomyAndTradeGuard
from .fog_of_war import apply_fog_of_war
from .galaxy import analyze_ai_empires, galaxy_summary
from .journal import CampaignJournal, derive_campaign_id
from .knowledge import LocalGameKnowledge, WikiSearcher
from .localisation import Localisation
from .models import Action, PlanetDirective
from .pdx_launcher import launch_paradox_launcher
from .playbooks import list_playbooks
from .probe import detect_game_dir, probe_install
from .process_inspector import inspect_live_processes
from .projection import project_empire, project_schedule_and_agenda
from .save_adapter import game_state_from_save
from .savefile import find_bundled_save, read_save_fast
from .views import empire_view, player_view, planet_view, state_view

SERVER_NAME = "stellaris-council"
SERVER_VERSION = "0.3.0"

SUPPORTED_PROTOCOL_VERSIONS = (
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
    "2025-11-25",
)
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[-1]


class StateStore:
    """Lazy cache around a read-only save file (or live bridge snapshot)."""

    def __init__(
        self,
        save_path: Optional[Path] = None,
        language: str = "simp_chinese",
        game_dir: Optional[Path] = None,
        bridge: Any = None,
    ) -> None:
        env_save = os.environ.get("STELLARIS_SAVE")
        resolved_save = save_path or env_save
        self.save_path = Path(resolved_save).expanduser() if resolved_save else None
        self.language = os.environ.get("STELLARIS_LANGUAGE", language)
        self.game_dir = Path(game_dir).expanduser() if game_dir else detect_game_dir()
        self.bridge = bridge
        self._state = None
        self._loaded_path: Optional[Path] = None
        self._loaded_mtime: Optional[float] = None

    def resolve_save_path(self) -> Optional[Path]:
        if self.save_path is not None:
            return self.save_path
        if self.game_dir is not None:
            info = probe_install(self.game_dir)
            newest = info.get("newest_save")
            if newest:
                return Path(newest)
            bundled = find_bundled_save(self.game_dir)
            if bundled is not None:
                return bundled
        return None

    def refresh(self):
        if self.bridge is not None:
            self.bridge.sync_live_snapshot()
            self._state = self.bridge.observe()
            return self._state
        path = self.resolve_save_path()
        if path is None:
            raise FileNotFoundError("no Stellaris save found; pass --save or set STELLARIS_SAVE")
        save = read_save_fast(path)
        localisation = (
            Localisation.from_game_dir(self.game_dir, self.language)
            if self.game_dir is not None
            else None
        )
        state = game_state_from_save(save, localisation)
        self._state = state
        self._loaded_path = path
        self._loaded_mtime = path.stat().st_mtime
        return state

    def state(self):
        if self.bridge is not None:
            return self.bridge.observe()
        if self._state is None:
            return self.refresh()
        return self._state

    @property
    def loaded_path(self) -> Optional[Path]:
        return self._loaded_path


class McpServer:
    def __init__(
        self,
        store: StateStore,
        *,
        allow_control: bool = False,
        strict_fog: bool = True,
        strategist: Any = None,
        knowledge: Optional[LocalGameKnowledge] = None,
        guard: Optional[EconomyAndTradeGuard] = None,
    ) -> None:
        self.store = store
        self.allow_control = allow_control
        self.strict_fog = strict_fog
        self.strategist = strategist
        self.knowledge = knowledge or LocalGameKnowledge(
            getattr(store, "game_dir", None),
            getattr(store, "language", "simp_chinese"),
        )
        self.guard = guard or (getattr(strategist, "guard", None) if strategist else None) or EconomyAndTradeGuard()
        self.journal = getattr(strategist, "journal", None) if strategist else None
        self.tools = self._tool_definitions()

    def _masked_state(self):
        bridge = getattr(self.store, "bridge", None)
        fn = getattr(bridge, "observe_shared", None) if bridge is not None else None
        raw = fn() if callable(fn) else self.store.state()
        if self.strict_fog:
            return apply_fog_of_war(raw, raw.player_id)
        return raw

    def handle(self, message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        method = message.get("method")
        request_id = message.get("id")

        if not isinstance(method, str):
            if request_id is None:
                return None
            return self._error(request_id, -32600, "invalid request: missing method")

        if method.startswith("notifications/"):
            return None

        if method == "initialize":
            return self._ok(request_id, self._initialize(message.get("params") or {}))
        if method == "ping":
            return self._ok(request_id, {})
        if method == "tools/list":
            return self._ok(request_id, {"tools": self.tools})
        if method == "tools/call":
            return self._call_tool(request_id, message.get("params") or {})
        if method == "resources/list":
            return self._ok(request_id, {"resources": self._resource_definitions()})
        if method == "resources/read":
            return self._read_resource(request_id, message.get("params") or {})
        if method == "prompts/list":
            return self._ok(request_id, {"prompts": self._prompt_definitions()})
        if method == "prompts/get":
            return self._get_prompt(request_id, message.get("params") or {})
        return self._error(request_id, -32601, f"method not found: {method}")

    def _initialize(self, params: Dict[str, Any]) -> Dict[str, Any]:
        requested = params.get("protocolVersion")
        protocol_version = (
            requested if requested in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION
        )
        mode_note = (
            "Read+Control mode enabled (guarded by EconomyAndTradeGuard and strict Fog-of-War)."
            if self.allow_control
            else "Read-only mode with strict Fog-of-War anti-cheat masking."
        )
        return {
            "protocolVersion": protocol_version,
            "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": f"Stellaris Council MCP server. {mode_note}",
        }

    def _call_tool(self, request_id: Any, params: Dict[str, Any]) -> Dict[str, Any]:
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(name, str):
            return self._error(request_id, -32602, "tools/call requires a tool name")
        if not isinstance(arguments, dict):
            return self._error(request_id, -32602, "tools/call arguments must be an object")
        try:
            data = self._dispatch_tool(name, arguments)
        except Exception as exc:
            return self._ok(
                request_id,
                {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                },
            )
        content: List[Dict[str, str]] = [
            {
                "type": "text",
                "text": json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True),
            }
        ]
        # Append [attention] as a second content block so json.loads(content[0]["text"]) stays intact!
        if name not in ("get_attention", "get_active_events"):
            try:
                state = self._masked_state()
                bridge = getattr(self.store, "bridge", None)
                att = build_attention_snapshot(
                    state,
                    bridge,
                    knowledge=self.knowledge,
                    guard=self.guard,
                    empire_id=state.player_id,
                )
                note = format_attention_note(att)
                if note:
                    content.append({"type": "text", "text": note})
            except Exception:
                pass
        return self._ok(
            request_id,
            {
                "content": content,
                "isError": False,
            },
        )

    def _resource_definitions(self) -> List[Dict[str, Any]]:
        return [
            {
                "uri": "stellaris://status",
                "name": "Game Status",
                "description": "Live clock, pause/speed, save metadata, and bridge status.",
                "mimeType": "application/json",
            },
            {
                "uri": "stellaris://schedule",
                "name": "Schedule & Agenda",
                "description": "Council agenda, research progress, situations, diplomatic deadlines, and build queues.",
                "mimeType": "application/json",
            },
            {
                "uri": "stellaris://active-events",
                "name": "Active Events",
                "description": "Currently open pop-up event windows enriched with risk assessment.",
                "mimeType": "application/json",
            },
            {
                "uri": "stellaris://attention",
                "name": "Attention Snapshot",
                "description": "Prioritized alerts for open events, idle slots, trade dangers, diplomacy, and wars.",
                "mimeType": "application/json",
            },
            {
                "uri": "stellaris://deltas",
                "name": "Campaign Deltas",
                "description": "Recent detected campaign events from the SQLite campaign journal.",
                "mimeType": "application/json",
            },
        ]

    def _read_resource(self, request_id: Any, params: Dict[str, Any]) -> Dict[str, Any]:
        uri = str(params.get("uri") or "").strip()
        if not uri:
            return self._error(request_id, -32602, "resources/read requires uri")
        try:
            state = self._masked_state()
            bridge = getattr(self.store, "bridge", None)
            eid = str(state.player_id or "0")
            bi = bridge.bridge_info() if (bridge is not None and hasattr(bridge, "bridge_info")) else {}
            if uri == "stellaris://status":
                payload: Any = {
                    "state": state_view(state, include_empires=False),
                    "bridge": bi,
                }
            elif uri == "stellaris://schedule":
                pend = [p.as_dict() for p in self.strategist.pending_actions.values()] if self.strategist else []
                payload = project_schedule_and_agenda(
                    state, eid, knowledge=self.knowledge, pending_actions=pend, bridge_info=bi
                )
            elif uri == "stellaris://active-events":
                att = build_attention_snapshot(state, bridge, knowledge=self.knowledge, guard=self.guard, empire_id=eid)
                payload = {
                    "supported": att.get("events_supported", False),
                    "open_event_count": att.get("open_event_count", 0),
                    "events": att.get("pending_events", []),
                    "diagnostic": att.get("events_diagnostic", ""),
                }
            elif uri == "stellaris://attention":
                payload = build_attention_snapshot(state, bridge, knowledge=self.knowledge, guard=self.guard, empire_id=eid)
            elif uri == "stellaris://deltas":
                if self.journal is None:
                    payload = []
                else:
                    cid = derive_campaign_id(state, eid)
                    payload = self.journal.recent_deltas(campaign_id=cid, limit=30)
            else:
                return self._error(request_id, -32002, f"resource not found: {uri}")
        except Exception as exc:
            return self._error(request_id, -32603, f"failed to read resource {uri}: {exc}")
        return self._ok(
            request_id,
            {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "application/json",
                        "text": json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True),
                    }
                ]
            },
        )

    def _prompt_definitions(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": "strategic-briefing",
                "description": "Comprehensive Fog-of-War safe empire briefing covering economy, trade safety, tech, agendas, and immediate priorities.",
                "arguments": [
                    {"name": "empire_id", "description": "Optional target empire ID (defaults to player).", "required": False}
                ],
            },
            {
                "name": "event-triage",
                "description": "Inspect open pop-up events, verify script risks, and recommend safe player-legal options.",
                "arguments": [
                    {"name": "event_id", "description": "Optional specific event key to inspect.", "required": False}
                ],
            },
            {
                "name": "war-prep",
                "description": "Audit fleets, starbases, chokepoints, claims, wars, and resource reserves ahead of or during a conflict.",
                "arguments": [
                    {"name": "opponent_id", "description": "Optional opponent empire ID.", "required": False}
                ],
            },
        ]

    def _get_prompt(self, request_id: Any, params: Dict[str, Any]) -> Dict[str, Any]:
        name = str(params.get("name") or "").strip()
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return self._error(request_id, -32602, "prompts/get arguments must be an object")
        if name == "strategic-briefing":
            eid = str(args.get("empire_id") or "")
            target = f"empire {eid}" if eid else "the player empire"
            text = (
                f"Deliver a concise strategic briefing for {target}. "
                "First call `get_attention`, `get_schedule_and_agenda`, `get_trade_safety`, and `get_campaign_deltas`. "
                "Highlight any open events, trade-deal risks, idle tech/tradition/perk/agenda slots, and recommended next actions. "
                "Strictly respect Fog-of-War and never guess hidden empire stats."
            )
            desc = "Strategic empire briefing prompt"
        elif name == "event-triage":
            ev_id = str(args.get("event_id") or "")
            focus = f" focusing on `{ev_id}`" if ev_id else ""
            text = (
                f"Triage currently open Stellaris pop-up events{focus}. "
                "Call `get_active_events` and for each event key call `lookup_event` (and `lookup_wiki` if unclear). "
                "Flag any high-risk or unknown modded event as requiring explicit user approval before selecting an option."
            )
            desc = "Pop-up event risk triage prompt"
        elif name == "war-prep":
            opp = str(args.get("opponent_id") or "")
            opp_clause = f" against empire `{opp}`" if opp else ""
            text = (
                f"Prepare a military readiness assessment{opp_clause}. "
                "Call `get_fleets_wars`, `get_galaxy_map`, `get_trade_safety`, and `get_ai_empires`. "
                "Evaluate chokepoints, starbases, fleet posture, claims, and energy/alloy reserves to avoid breaking trade deals during war."
            )
            desc = "War preparation and military audit prompt"
        else:
            return self._error(request_id, -32602, f"unknown prompt: {name}")
        return self._ok(
            request_id,
            {
                "description": desc,
                "messages": [{"role": "user", "content": {"type": "text", "text": text}}],
            },
        )

    def _require_control(self) -> Any:
        if not self.allow_control or self.strategist is None:
            raise PermissionError("control tools are disabled (start MCP server with --control)")
        return self.strategist

    def _dispatch_tool(self, name: str, arguments: Dict[str, Any]) -> Any:
        # ---- Read tools (Fog-of-War masked by default) ----
        if name == "get_state":
            state = self._masked_state()
            return state_view(
                state,
                include_empires=bool(arguments.get("include_empires", False)),
                include_planets=bool(arguments.get("include_planets", False)),
            )
        if name == "list_empires":
            state = self._masked_state()
            return [
                {
                    "id": empire_id,
                    "name": state.empires[empire_id].name,
                    "planet_count": len(state.empires[empire_id].planets),
                    "is_player": empire_id == state.player_id,
                }
                for empire_id in sorted(state.empires)
            ]
        if name == "get_player":
            state = self._masked_state()
            return player_view(state, include_planets=bool(arguments.get("include_planets", True)))
        if name == "get_empire":
            state = self._masked_state()
            empire_id = str(arguments.get("empire_id") or state.player_id)
            if empire_id not in state.empires:
                raise KeyError(f"unknown empire {empire_id!r}")
            return empire_view(
                state.empires[empire_id],
                include_planets=bool(arguments.get("include_planets", True)),
            )
        if name == "get_planets":
            state = self._masked_state()
            empire_id = str(arguments.get("empire_id") or state.player_id)
            if empire_id not in state.empires:
                raise KeyError(f"unknown empire {empire_id!r}")
            return [
                planet_view(state.empires[empire_id].planets[planet_id])
                for planet_id in sorted(state.empires[empire_id].planets)
            ]
        if name == "get_planet":
            state = self._masked_state()
            planet_id = arguments.get("planet_id")
            if not planet_id:
                raise ValueError("get_planet requires planet_id")
            return planet_view(state.planet(str(planet_id)))
        if name == "get_relations":
            state = self._masked_state()
            empire_id = str(arguments.get("empire_id") or state.player_id)
            if empire_id not in state.empires:
                raise KeyError(f"unknown empire {empire_id!r}")
            return state.empires[empire_id].relations
        if name == "reload_state":
            self.store.refresh()
            return state_view(self._masked_state(), include_empires=False)
        if name == "get_galaxy_map":
            state = self._masked_state()
            return galaxy_summary(state, str(arguments.get("empire_id") or state.player_id))
        if name == "get_system":
            state = self._masked_state()
            sid = str(arguments.get("system_id") or "")
            sys_obj = state.systems.get(sid)
            if sys_obj is None:
                raise KeyError(f"unknown or unexplored system {sid!r}")
            return {
                "id": sys_obj.id,
                "name": sys_obj.name,
                "x": sys_obj.x,
                "y": sys_obj.y,
                "visibility": sys_obj.visibility,
                "star_class": sys_obj.star_class,
                "owner_id": sys_obj.owner_id,
                "is_chokepoint": sys_obj.is_chokepoint,
                "border_neighbors": list(sys_obj.border_neighbors),
                "hyperlanes": list(sys_obj.hyperlanes),
                "bypasses": list(sys_obj.bypasses),
                "planet_ids": list(sys_obj.planet_ids),
                "flags": list(sys_obj.flags),
            }
        if name == "get_ai_empires":
            raw_state = self.store.state()
            limit = int(arguments.get("limit") or 20)
            return analyze_ai_empires(raw_state, raw_state.player_id, strict_fog=self.strict_fog)[:limit]
        if name == "get_trade_safety":
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id)
            return self.guard.report(state, eid)
        if name == "get_policies_and_edicts":
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id)
            emp = state.empires.get(eid)
            if emp is None:
                raise KeyError(f"unknown empire {eid!r}")
            return {
                "empire_id": eid,
                "active_policies": dict(emp.active_policies),
                "active_edicts": list(emp.edicts),
                "policy_catalog_keys": sorted(self.knowledge.policies().keys()),
            }
        if name == "get_research_options":
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id)
            emp = state.empires.get(eid)
            if emp is None:
                raise KeyError(f"unknown empire {eid!r}")
            return {
                "empire_id": eid,
                "tech_alternatives": dict(emp.tech_alternatives),
                "current_research": dict(emp.current_research),
                "researched_count": len(emp.researched_techs),
            }
        if name == "lookup_event":
            return self.knowledge.lookup_event(str(arguments.get("event_id") or ""))
        if name == "lookup_mechanic":
            return self.knowledge.search_local(str(arguments.get("query") or ""))
        if name == "lookup_wiki":
            return WikiSearcher().search(str(arguments.get("query") or ""), limit=4)
        if name == "get_bridge_status":
            sock = self.store.bridge.client.sock_path if self.store.bridge is not None else None
            return inspect_live_processes(sock)
        if name == "get_governing_doctrine":
            if self.strategist is None:
                return {"doctrine_text": "", "execution_mode": "read_only"}
            return self.strategist.doctrine.as_dict()
        if name == "get_schedule_and_agenda":
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            bi = self.store.bridge.bridge_info() if self.store.bridge is not None else {}
            pend = [p.as_dict() for p in self.strategist.pending_actions.values()] if self.strategist else []
            return project_schedule_and_agenda(
                state,
                eid,
                knowledge=self.knowledge,
                pending_actions=pend,
                bridge_info=bi,
            )
        if name == "get_unity_and_relics":
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            proj = project_empire(state, eid, knowledge=self.knowledge, audit_log=[])
            return proj.get("unity_progression", {})
        if name == "get_strategy_playbooks":
            enabled = getattr(self.strategist, "playbooks_enabled", None) if self.strategist else None
            return list_playbooks(enabled)
        if name == "list_evolution_proposals":
            if self.strategist is None or not hasattr(self.strategist, "evolution"):
                return []
            return self.strategist.evolution.list_proposals()
        if name == "get_attention":
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            bridge = getattr(self.store, "bridge", None)
            return build_attention_snapshot(state, bridge, knowledge=self.knowledge, guard=self.guard, empire_id=eid)
        if name == "get_active_events":
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            bridge = getattr(self.store, "bridge", None)
            att = build_attention_snapshot(state, bridge, knowledge=self.knowledge, guard=self.guard, empire_id=eid)
            return {
                "supported": att.get("events_supported", False),
                "open_event_count": att.get("open_event_count", 0),
                "events": att.get("pending_events", []),
                "diagnostic": att.get("events_diagnostic", ""),
            }
        if name == "get_campaign_deltas":
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            limit = int(arguments.get("limit") or 30)
            if self.journal is None:
                return []
            cid = derive_campaign_id(state, eid)
            return self.journal.recent_deltas(campaign_id=cid, limit=limit)
        if name == "get_galactic_community":
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            from . import projection as proj_mod

            fn = getattr(proj_mod, "project_galactic_community", None)
            if callable(fn):
                return fn(state, eid, knowledge=self.knowledge)
            return {"supported": False, "diagnostic": "project_galactic_community unavailable"}
        if name == "get_diplomacy":
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            from . import projection as proj_mod

            fn = getattr(proj_mod, "project_diplomacy_and_federations", None)
            if callable(fn):
                return fn(state, eid, knowledge=self.knowledge)
            emp = state.empires.get(eid)
            return {
                "supported": False,
                "incoming_actions": list(emp.incoming_actions) if emp else [],
                "agreements": list(emp.agreements) if emp else [],
                "relations": list(emp.relations) if emp else [],
            }
        if name == "get_fleets_wars":
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            from . import projection as proj_mod

            fn = getattr(proj_mod, "project_fleets_and_wars", None)
            if callable(fn):
                return fn(state, eid, knowledge=self.knowledge)
            emp = state.empires.get(eid)
            return {
                "supported": False,
                "fleets": [f.__dict__ for f in emp.fleets.values()] if emp else [],
                "wars": list(state.wars or []),
            }

        # ---- Control tools (only when allow_control=True) ----
        if name == "select_event_option":
            strat = self._require_control()
            state = self._masked_state()
            eid = str(state.player_id or "0")
            act = Action(
                turn=state.turn,
                empire_id=eid,
                kind="select_event_option",
                payload={
                    "window_id": arguments["window_id"],
                    "option_index": int(arguments["option_index"]),
                    "event_key": str(arguments.get("event_key") or ""),
                },
                rationale=str(arguments.get("rationale") or "MCP select event option"),
                actor="mcp_agent",
            )
            return strat.submit_action(act, summary=f"event win={arguments['window_id']} opt={arguments['option_index']}", source="mcp")

        if name == "run_until":
            strat = self._require_control()
            return run_until_loop(
                strat.bridge,
                knowledge=self.knowledge,
                guard=self.guard,
                days=int(arguments["days"]) if arguments.get("days") is not None else None,
                until_date=str(arguments["until_date"]) if arguments.get("until_date") else None,
                speed=int(arguments["speed"]) if arguments.get("speed") is not None else None,
                max_seconds=float(arguments.get("max_seconds") or 30.0),
            )

        if name == "queue_buildable":
            strat = self._require_control()
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            b_kind = str(arguments["kind"])
            kind_map = {
                "building": "queue_building",
                "district": "queue_district",
                "zone": "queue_zone",
                "blocker": "clear_blocker",
                "ship": "queue_ship",
                "starbase_module": "queue_starbase_module",
                "starbase_building": "queue_starbase_building",
                "starbase_upgrade": "upgrade_starbase",
            }
            if b_kind not in kind_map:
                raise ValueError(f"unsupported buildable kind {b_kind!r}")
            payload = dict(arguments)
            payload["key"] = str(arguments["key"])
            act = Action(
                turn=state.turn,
                empire_id=eid,
                kind=kind_map[b_kind],
                planet_id=str(arguments["planet_id"]) if arguments.get("planet_id") else None,
                payload=payload,
                rationale=str(arguments.get("rationale") or f"MCP queue_buildable {b_kind}"),
                actor="mcp_agent",
            )
            if arguments.get("dry_run"):
                res = strat.bridge.execute(act)
                return {"dry_run": True, "ok": res.ok, "detail": res.detail}
            return strat.submit_action(act, summary=f"{b_kind}: {arguments['key']}", source="mcp")

        if name == "dry_run_action":
            strat = self._require_control()
            fn = getattr(strat.bridge, "dry_run_command", None)
            if callable(fn):
                return fn(str(arguments["command_class"]), dict(arguments.get("fields") or {}))
            return {"valid": False, "command": str(arguments["command_class"]), "reason": "dry_run_command_unavailable"}

        if name == "galcom_action":
            strat = self._require_control()
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            op = str(arguments["action"])
            allowed = ("join", "leave", "propose", "support", "oppose", "abstain", "withdraw", "veto", "freeze")
            if op not in allowed:
                raise ValueError(f"unsupported galcom action {op!r}")
            act = Action(
                turn=state.turn,
                empire_id=eid,
                kind=f"galcom_{op}",
                payload=dict(arguments.get("payload") or {}),
                rationale=str(arguments.get("rationale") or f"MCP galcom {op}"),
                actor="mcp_agent",
            )
            return strat.submit_action(act, summary=f"galcom {op}", source="mcp")

        if name == "diplomacy_action":
            strat = self._require_control()
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            op = str(arguments["action"])
            if op not in ("propose", "respond", "vote"):
                raise ValueError(f"unsupported diplomacy action {op!r}")
            act = Action(
                turn=state.turn,
                empire_id=eid,
                kind=f"diplo_{op}",
                payload=dict(arguments.get("payload") or {}),
                rationale=str(arguments.get("rationale") or f"MCP diplomacy {op}"),
                actor="mcp_agent",
            )
            return strat.submit_action(act, summary=f"diplo {op}", source="mcp")

        if name == "fleet_action":
            strat = self._require_control()
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            kind = str(arguments["action"])
            allowed = (
                "add_claim",
                "remove_claim",
                "merge_fleets",
                "fleet_upgrade",
                "fleet_cancel_orders",
                "fleet_orbit",
                "fleet_move",
                "fleet_survey",
                "fleet_build_station",
                "fleet_colonize",
                "fleet_research_anomalies",
                "fleet_land_armies",
                "fleet_bombard_stance",
                "reinforce_fleet",
                "switch_fleet_stance",
            )
            if kind not in allowed:
                raise ValueError(f"unsupported fleet action {kind!r}")
            payload = dict(arguments.get("payload") or {})
            act = Action(
                turn=state.turn,
                empire_id=eid,
                kind=kind,
                planet_id=str(payload["planet_id"]) if payload.get("planet_id") else None,
                payload=payload,
                rationale=str(arguments.get("rationale") or f"MCP fleet {kind}"),
                actor="mcp_agent",
            )
            return strat.submit_action(act, summary=f"fleet {kind}", source="mcp")

        if name == "market_trade":
            strat = self._require_control()
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            op = str(arguments["action"])
            if op not in ("market_buy", "market_sell", "add_monthly_trade", "remove_monthly_trade"):
                raise ValueError(f"unsupported market action {op!r}")
            payload = dict(arguments.get("payload") or {})
            act = Action(
                turn=state.turn,
                empire_id=eid,
                kind=op,
                payload=payload,
                rationale=str(arguments.get("rationale") or f"MCP market {op}"),
                actor="mcp_agent",
            )
            return strat.submit_action(act, summary=f"market {op}", source="mcp")
        if name == "set_strategy_playbooks":
            strat = self._require_control()
            ids = [str(x) for x in (arguments.get("enabled_ids") or [])]
            strat.playbooks_enabled = ids
            if hasattr(strat, "persist_prefs"):
                strat.persist_prefs()
            return {"ok": True, **list_playbooks(strat.playbooks_enabled)}

        if name == "activate_relic":
            strat = self._require_control()
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            act = Action(
                turn=state.turn,
                empire_id=eid,
                kind="activate_relic",
                payload={"relic": str(arguments["relic"])},
                rationale=str(arguments.get("rationale") or "MCP activate relic"),
                actor="mcp_agent",
            )
            return strat.submit_action(act, summary=f"relic {arguments['relic']}", source="mcp")

        if name == "ascend_planet":
            strat = self._require_control()
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            act = Action(
                turn=state.turn,
                empire_id=eid,
                kind="ascend_planet",
                planet_id=str(arguments["planet_id"]),
                rationale=str(arguments.get("rationale") or "MCP ascend planet"),
                actor="mcp_agent",
            )
            return strat.submit_action(act, summary=f"ascend planet {arguments['planet_id']}", source="mcp")

        if name == "set_situation_approach":
            strat = self._require_control()
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            act = Action(
                turn=state.turn,
                empire_id=eid,
                kind="set_situation_approach",
                payload={
                    "situation_id": str(arguments["situation_id"]),
                    "approach": str(arguments["approach"]),
                },
                rationale=str(arguments.get("rationale") or "MCP situation approach"),
                actor="mcp_agent",
            )
            return strat.submit_action(act, summary=f"situation {arguments['situation_id']} -> {arguments['approach']}", source="mcp")

        if name == "propose_self_evolution":
            strat = self._require_control()
            return strat.evolution.propose(
                title=str(arguments["title"]),
                diagnosis=str(arguments.get("diagnosis") or ""),
                edits=list(arguments.get("edits") or []),
                rationale=str(arguments.get("rationale") or ""),
                pause_game=bool(arguments.get("pause_game", True)),
                rebuild_target=str(arguments.get("rebuild_target") or "none"),
                bridge=strat.bridge,
            )
        if name == "set_governing_doctrine":
            strat = self._require_control()
            if "doctrine_text" in arguments:
                strat.doctrine.doctrine_text = str(arguments["doctrine_text"])
            if arguments.get("execution_mode") in ("advise", "semi_auto", "full_auto"):
                strat.doctrine.execution_mode = str(arguments["execution_mode"])
            return {"ok": True, "doctrine": strat.doctrine.as_dict()}

        if name == "set_council_agenda":
            strat = self._require_control()
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            op = str(arguments.get("action") or "launch")
            if op == "finish":
                kind, payload = "finish_agenda", {}
            elif op == "early_finish":
                kind, payload = "early_finish_agenda", {}
            else:
                ag = str(arguments.get("agenda") or "").strip()
                if not ag:
                    raise ValueError("action='launch' requires agenda key")
                kind, payload = "set_council_agenda", {"agenda": ag}
            act = Action(
                turn=state.turn,
                empire_id=eid,
                kind=kind,
                payload=payload,
                rationale=str(arguments.get("rationale") or f"MCP council agenda {op}"),
                actor="mcp_agent",
            )
            return strat.submit_action(act, summary=f"agenda {op}", source="mcp")

        if name == "apply_planet_directive":
            strat = self._require_control()
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            pid = str(arguments["planet_id"])
            emp = state.empires[eid]
            planet = emp.planets[pid]
            directive = PlanetDirective(
                empire_id=eid,
                planet_id=pid,
                designation=str(arguments["designation"]),
                rationale=str(arguments.get("rationale") or "MCP directive"),
            )
            outcomes = []
            for act in strat.governor.decide(state.turn, planet, directive):
                act.actor = "mcp_governor"
                outcomes.append(strat.submit_action(act, summary=f"{planet.name}: {act.kind}", source="mcp"))
            return {"ok": True, "outcomes": outcomes}

        if name == "queue_planet_construction":
            strat = self._require_control()
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            kind_raw = str(arguments["kind"])
            if kind_raw == "building":
                kind, payload = "queue_building", {"building": str(arguments["item"])}
            elif kind_raw == "district":
                kind, payload = "queue_district", {"district": str(arguments["item"])}
            else:
                raise ValueError("kind must be 'building' or 'district'")
            act = Action(
                turn=state.turn,
                empire_id=eid,
                kind=kind,
                planet_id=str(arguments["planet_id"]),
                payload=payload,
                rationale=str(arguments.get("rationale") or "MCP construction"),
                actor="mcp_agent",
            )
            return strat.submit_action(act, summary=f"{kind}: {arguments['item']}", source="mcp")

        if name == "set_policy":
            strat = self._require_control()
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            act = Action(
                turn=state.turn,
                empire_id=eid,
                kind="set_policy",
                payload={"policy": str(arguments["policy"]), "option": str(arguments["option"])},
                rationale=str(arguments.get("rationale") or "MCP policy change"),
                actor="mcp_agent",
            )
            return strat.submit_action(act, summary=f"policy {arguments['policy']} -> {arguments['option']}", source="mcp")

        if name == "toggle_edict":
            strat = self._require_control()
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            enable = bool(arguments.get("enable", True))
            act = Action(
                turn=state.turn,
                empire_id=eid,
                kind="toggle_edict",
                payload={"edict": str(arguments["edict"]), "enable": enable},
                rationale=str(arguments.get("rationale") or "MCP edict toggle"),
                actor="mcp_agent",
            )
            return strat.submit_action(act, summary=f"edict {arguments['edict']}={'on' if enable else 'off'}", source="mcp")

        if name == "select_research":
            strat = self._require_control()
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            act = Action(
                turn=state.turn,
                empire_id=eid,
                kind="select_research",
                payload={"tech": str(arguments["tech"])},
                rationale=str(arguments.get("rationale") or "MCP select research"),
                actor="mcp_agent",
            )
            return strat.submit_action(act, summary=f"research {arguments['tech']}", source="mcp")

        if name == "enact_planet_decision":
            strat = self._require_control()
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            act = Action(
                turn=state.turn,
                empire_id=eid,
                kind="enact_decision",
                planet_id=str(arguments["planet_id"]),
                payload={"decision": str(arguments["decision"])},
                rationale=str(arguments.get("rationale") or "MCP enact decision"),
                actor="mcp_agent",
            )
            return strat.submit_action(act, summary=f"decision {arguments['decision']}", source="mcp")

        if name == "activate_tradition_or_perk":
            strat = self._require_control()
            state = self._masked_state()
            eid = str(arguments.get("empire_id") or state.player_id or "0")
            tk = str(arguments["kind"])
            if tk == "tradition":
                kind, payload = "activate_tradition", {"tradition": str(arguments["key"])}
            elif tk == "ascension_perk":
                kind, payload = "activate_ascension_perk", {"perk": str(arguments["key"])}
            else:
                raise ValueError("kind must be 'tradition' or 'ascension_perk'")
            act = Action(
                turn=state.turn,
                empire_id=eid,
                kind=kind,
                payload=payload,
                rationale=str(arguments.get("rationale") or "MCP tradition/perk"),
                actor="mcp_agent",
            )
            return strat.submit_action(act, summary=f"{kind}: {arguments['key']}", source="mcp")

        if name == "control_game_clock":
            strat = self._require_control()
            op = str(arguments["action"])
            if op == "sync":
                return strat.bridge.sync_live_snapshot()
            state = self._masked_state()
            eid = str(state.player_id or "0")
            if op in ("pause", "resume"):
                act = Action(
                    turn=state.turn,
                    empire_id=eid,
                    kind="set_paused",
                    payload={"paused": op == "pause"},
                    rationale=f"MCP clock {op}",
                    actor="mcp_agent",
                )
            elif op == "speed":
                act = Action(
                    turn=state.turn,
                    empire_id=eid,
                    kind="set_speed",
                    payload={"speed": max(0, min(4, int(arguments.get("speed", 2))))},
                    rationale="MCP clock speed",
                    actor="mcp_agent",
                )
            else:
                raise ValueError(f"unsupported clock action {op!r}")
            res = strat.bridge.execute(act)
            return {"ok": res.ok, "detail": res.detail}

        if name == "open_paradox_launcher":
            self._require_control()
            return launch_paradox_launcher(
                with_mt=bool(arguments.get("with_mt", True)),
                dry_run=bool(arguments.get("dry_run", False)),
            )

        if name == "list_pending_actions":
            strat = self._require_control()
            return [p.as_dict() for p in strat.pending_actions.values()]

        if name == "approve_pending_action":
            strat = self._require_control()
            return strat.approve_pending(
                str(arguments["pending_id"]),
                force_override=bool(arguments.get("force_override", False)),
            )

        if name == "reject_pending_action":
            strat = self._require_control()
            return strat.reject_pending(str(arguments["pending_id"]))

        raise KeyError(f"unknown tool {name!r}")

    def _tool_definitions(self) -> List[Dict[str, Any]]:
        tools: List[Dict[str, Any]] = [
            {
                "name": "get_state",
                "description": "Read a Fog-of-War masked snapshot of the current Stellaris save.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "include_empires": {"type": "boolean"},
                        "include_planets": {"type": "boolean"},
                    },
                    "additionalProperties": False,
                },
            },
            {
                "name": "list_empires",
                "description": "List player and contacted empires visible under Fog-of-War.",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "get_player",
                "description": "Return the player's empire and, by default, its planets.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"include_planets": {"type": "boolean"}},
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_empire",
                "description": "Return one empire by id (masked by intel level); defaults to the player.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "empire_id": {"type": "string"},
                        "include_planets": {"type": "boolean"},
                    },
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_planets",
                "description": "Return visible planets owned by an empire; defaults to the player.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"empire_id": {"type": "string"}},
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_planet",
                "description": "Return one visible planet by id.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"planet_id": {"type": "string"}},
                    "required": ["planet_id"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_relations",
                "description": "Return the relation records of an empire; defaults to the player.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"empire_id": {"type": "string"}},
                    "additionalProperties": False,
                },
            },
            {
                "name": "reload_state",
                "description": "Re-read the save file (or trigger live autosave) and replace the cache.",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "get_galaxy_map",
                "description": "Return Fog-of-War masked galaxy topology, chokepoints, and border neighbors.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"empire_id": {"type": "string"}},
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_system",
                "description": "Inspect one known star system (sensor-fringe systems are masked).",
                "inputSchema": {
                    "type": "object",
                    "properties": {"system_id": {"type": "string"}},
                    "required": ["system_id"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_ai_empires",
                "description": "Return Fog-of-War masked profiles and relative power of contacted AI empires.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"limit": {"type": "integer"}},
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_trade_safety",
                "description": "Return active trade deals and monthly-tick safe resource reserves.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"empire_id": {"type": "string"}},
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_policies_and_edicts",
                "description": "Return active policies and edicts for an empire (masked by intel).",
                "inputSchema": {
                    "type": "object",
                    "properties": {"empire_id": {"type": "string"}},
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_research_options",
                "description": "Return research alternatives and current progress for the player empire.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"empire_id": {"type": "string"}},
                    "additionalProperties": False,
                },
            },
            {
                "name": "lookup_event",
                "description": "Inspect a local Clausewitz event script and its options by event ID.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"event_id": {"type": "string"}},
                    "required": ["event_id"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "lookup_mechanic",
                "description": "Search local game scripts for policies, edicts, and technologies.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "lookup_wiki",
                "description": "Search the Stellaris Paradox Wiki online for event/mechanic strategies.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                    "required": ["query"],
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_bridge_status",
                "description": "Inspect running Stellaris/Launcher processes and native injection bridge status.",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "get_governing_doctrine",
                "description": "Return the standing governing doctrine and execution mode.",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "get_schedule_and_agenda",
                "description": "Return exact player-visible clock, council agenda progress/cooldowns, next election, situations, current research, incoming diplomatic offers, build queues, first contacts, focus cards, policy cooldowns, and trade deal schedule.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"empire_id": {"type": "string"}},
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_unity_and_relics",
                "description": "Return player-visible adopted tradition trees, available next traditions, adoptable new trees, ascension perk slots and eligible perks, owned relics, leaders, factions, and monthly market orders.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"empire_id": {"type": "string"}},
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_strategy_playbooks",
                "description": "List toggleable community Stellaris 4.x strategy playbook modules and which ones are enabled.",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "list_evolution_proposals",
                "description": "List pending and historical self-evolution code proposals for this console.",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "get_attention",
                "description": "Return live attention snapshot: open pop-up events, idle tech/tradition/perk/agenda slots, trade risks, incoming diplomacy, and active wars.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"empire_id": {"type": "string"}},
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_active_events",
                "description": "Return currently open pop-up event windows enriched with script risk assessment.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"empire_id": {"type": "string"}},
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_campaign_deltas",
                "description": "Return recent campaign journal deltas (wars, techs, traditions, perks, deficit flips, colonies, relics, deals, leaders).",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "empire_id": {"type": "string"},
                        "limit": {"type": "integer"},
                    },
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_galactic_community",
                "description": "Return Fog-of-War safe Galactic Community state and resolutions.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"empire_id": {"type": "string"}},
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_diplomacy",
                "description": "Return Fog-of-War safe federations, vassal/overlord agreements, incoming diplomatic offers, and relations.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"empire_id": {"type": "string"}},
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_fleets_wars",
                "description": "Return player-visible fleets, fleet templates, starbases, claims, and active wars.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"empire_id": {"type": "string"}},
                    "additionalProperties": False,
                },
            },
        ]

        if self.allow_control:
            tools.extend(
                [
                    {
                        "name": "select_event_option",
                        "description": "Select an enabled option in an open pop-up event window (high-risk events pause and require approval even in full_auto).",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "window_id": {"type": ["string", "integer"]},
                                "option_index": {"type": "integer"},
                                "event_key": {"type": "string"},
                                "rationale": {"type": "string"},
                            },
                            "required": ["window_id", "option_index"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "run_until",
                        "description": "Unpause and advance until an event pop-up, game self-pause, target date, or timeout.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "days": {"type": "integer"},
                                "until_date": {"type": "string"},
                                "speed": {"type": "integer"},
                                "max_seconds": {"type": "number"},
                            },
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "queue_buildable",
                        "description": "Queue or dry-run a player-legal buildable (building, district, zone, blocker, ship, starbase_module, starbase_building, starbase_upgrade).",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "empire_id": {"type": "string"},
                                "kind": {
                                    "type": "string",
                                    "enum": [
                                        "building",
                                        "district",
                                        "zone",
                                        "blocker",
                                        "ship",
                                        "starbase_module",
                                        "starbase_building",
                                        "starbase_upgrade",
                                    ],
                                },
                                "key": {"type": "string"},
                                "planet_id": {"type": "string"},
                                "colony_id": {"type": "integer"},
                                "queue_id": {"type": "integer"},
                                "zone_id": {"type": "integer"},
                                "design_id": {"type": "integer"},
                                "deposit_id": {"type": "integer"},
                                "dry_run": {"type": "boolean"},
                                "rationale": {"type": "string"},
                            },
                            "required": ["kind", "key"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "dry_run_action",
                        "description": "Construct and validate a native engine command via IsValid() without executing it.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "command_class": {"type": "string"},
                                "fields": {"type": "object"},
                            },
                            "required": ["command_class"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "galcom_action",
                        "description": "Execute a player-legal Galactic Community action.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "empire_id": {"type": "string"},
                                "action": {
                                    "type": "string",
                                    "enum": ["join", "leave", "propose", "support", "oppose", "abstain", "withdraw", "veto", "freeze"],
                                },
                                "payload": {"type": "object"},
                                "rationale": {"type": "string"},
                            },
                            "required": ["action"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "diplomacy_action",
                        "description": "Propose, respond to, or vote on a player-legal diplomatic action.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "empire_id": {"type": "string"},
                                "action": {"type": "string", "enum": ["propose", "respond", "vote"]},
                                "payload": {"type": "object"},
                                "rationale": {"type": "string"},
                            },
                            "required": ["action"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "fleet_action",
                        "description": "Execute a player-legal fleet or system claim action.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "empire_id": {"type": "string"},
                                "action": {"type": "string"},
                                "payload": {"type": "object"},
                                "rationale": {"type": "string"},
                            },
                            "required": ["action"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "market_trade",
                        "description": "Execute a guarded market buy, sell, or monthly trade command.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "empire_id": {"type": "string"},
                                "action": {
                                    "type": "string",
                                    "enum": ["market_buy", "market_sell", "add_monthly_trade", "remove_monthly_trade"],
                                },
                                "payload": {"type": "object"},
                                "rationale": {"type": "string"},
                            },
                            "required": ["action"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "set_strategy_playbooks",
                        "description": "Update which Stellaris strategy playbook modules are injected into the LLM.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"enabled_ids": {"type": "array", "items": {"type": "string"}}},
                            "required": ["enabled_ids"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "activate_relic",
                        "description": "Activate an owned relic via native CActivateRelicCommand.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "empire_id": {"type": "string"},
                                "relic": {"type": "string"},
                                "rationale": {"type": "string"},
                            },
                            "required": ["relic"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "ascend_planet",
                        "description": "Increase a colony's planetary ascension tier via native CIncreasePlanetaryAscensionTierCommand.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "empire_id": {"type": "string"},
                                "planet_id": {"type": "string"},
                                "rationale": {"type": "string"},
                            },
                            "required": ["planet_id"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "set_situation_approach",
                        "description": "Switch an active situation's approach via native CSetSituationApproachCommand.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "empire_id": {"type": "string"},
                                "situation_id": {"type": "string"},
                                "approach": {"type": "string"},
                                "rationale": {"type": "string"},
                            },
                            "required": ["situation_id", "approach"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "propose_self_evolution",
                        "description": "Submit a sandboxed self-evolution patch proposal (unified diff, pauses game if requested) awaiting explicit user approval.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "title": {"type": "string"},
                                "diagnosis": {"type": "string"},
                                "rationale": {"type": "string"},
                                "pause_game": {"type": "boolean"},
                                "rebuild_target": {"type": "string", "enum": ["none", "fastparse", "bridge", "app"]},
                                "edits": {"type": "array", "items": {"type": "object"}},
                            },
                            "required": ["title", "diagnosis", "edits"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "set_governing_doctrine",
                        "description": "Update standing governing doctrine and approval mode (advise/semi_auto/full_auto).",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "doctrine_text": {"type": "string"},
                                "execution_mode": {"type": "string", "enum": ["advise", "semi_auto", "full_auto"]},
                            },
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "set_council_agenda",
                        "description": "Launch, finish, or early-finish a Council Agenda via native engine commands.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "empire_id": {"type": "string"},
                                "action": {"type": "string", "enum": ["launch", "finish", "early_finish"]},
                                "agenda": {"type": "string"},
                                "rationale": {"type": "string"},
                            },
                            "required": ["action"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "apply_planet_directive",
                        "description": "Apply a high-level colony directive via the deterministic PlanetGovernor.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "empire_id": {"type": "string"},
                                "planet_id": {"type": "string"},
                                "designation": {"type": "string"},
                                "rationale": {"type": "string"},
                            },
                            "required": ["planet_id", "designation", "rationale"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "queue_planet_construction",
                        "description": "Queue one building or district on a planet (guarded by EconomyAndTradeGuard).",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "empire_id": {"type": "string"},
                                "planet_id": {"type": "string"},
                                "kind": {"type": "string", "enum": ["building", "district"]},
                                "item": {"type": "string"},
                                "rationale": {"type": "string"},
                            },
                            "required": ["planet_id", "kind", "item", "rationale"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "set_policy",
                        "description": "Change an empire policy option (player or AI empire via native bridge).",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "empire_id": {"type": "string"},
                                "policy": {"type": "string"},
                                "option": {"type": "string"},
                                "rationale": {"type": "string"},
                            },
                            "required": ["policy", "option", "rationale"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "toggle_edict",
                        "description": "Enable or disable an empire edict via native CAddEdictCommand / CRemoveEdictCommand.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "empire_id": {"type": "string"},
                                "edict": {"type": "string"},
                                "enable": {"type": "boolean"},
                                "rationale": {"type": "string"},
                            },
                            "required": ["edict", "enable", "rationale"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "select_research",
                        "description": "Select a technology to research.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "empire_id": {"type": "string"},
                                "tech": {"type": "string"},
                                "rationale": {"type": "string"},
                            },
                            "required": ["tech", "rationale"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "enact_planet_decision",
                        "description": "Enact a planetary decision.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "empire_id": {"type": "string"},
                                "planet_id": {"type": "string"},
                                "decision": {"type": "string"},
                                "rationale": {"type": "string"},
                            },
                            "required": ["planet_id", "decision", "rationale"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "activate_tradition_or_perk",
                        "description": "Activate a tradition or ascension perk.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "empire_id": {"type": "string"},
                                "kind": {"type": "string", "enum": ["tradition", "ascension_perk"]},
                                "key": {"type": "string"},
                                "rationale": {"type": "string"},
                            },
                            "required": ["kind", "key", "rationale"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "control_game_clock",
                        "description": "Pause, resume, change speed (0-4), or sync a live autosave snapshot.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "action": {"type": "string", "enum": ["pause", "resume", "speed", "sync"]},
                                "speed": {"type": "integer"},
                            },
                            "required": ["action"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "open_paradox_launcher",
                        "description": "Launch the official Paradox Launcher configured with the macOS injection profile.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "with_mt": {"type": "boolean"},
                                "dry_run": {"type": "boolean"},
                            },
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "list_pending_actions",
                        "description": "List actions awaiting approval under advise/semi_auto mode.",
                        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
                    },
                    {
                        "name": "approve_pending_action",
                        "description": "Approve and execute a pending action.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                "pending_id": {"type": "string"},
                                "force_override": {"type": "boolean"},
                            },
                            "required": ["pending_id"],
                            "additionalProperties": False,
                        },
                    },
                    {
                        "name": "reject_pending_action",
                        "description": "Reject and discard a pending action.",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"pending_id": {"type": "string"}},
                            "required": ["pending_id"],
                            "additionalProperties": False,
                        },
                    },
                ]
            )
        return tools

    @staticmethod
    def _ok(request_id: Any, result: Any) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    @staticmethod
    def _error(request_id: Any, code: int, message: str) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def run_stdio(server: McpServer) -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            response = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"parse error: {exc}"},
            }
        else:
            response = server.handle(message) if isinstance(message, dict) else {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "request must be a JSON object"},
            }
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0
