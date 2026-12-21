"""Minimal read-only MCP server over stdio.

The implementation is intentionally dependency-free. It speaks JSON-RPC 2.0 and
exposes the read-only save snapshot as MCP tools.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from .localisation import Localisation
from .probe import detect_game_dir, probe_install
from .save_adapter import game_state_from_save
from .savefile import find_bundled_save, read_save
from .views import empire_view, player_empire, player_view, planet_view, state_view

SERVER_NAME = "stellaris-council"
SERVER_VERSION = "0.1.0"

# Accept the protocol versions that existing clients commonly send. The server
# echoes the client's version when it is known; otherwise it offers the latest
# version it implements.
SUPPORTED_PROTOCOL_VERSIONS = (
    "2024-11-05",
    "2025-03-26",
    "2025-06-18",
    "2025-11-25",
)
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[-1]


class StateStore:
    """Lazy cache around a read-only save file."""

    def __init__(
        self,
        save_path: Optional[Path] = None,
        language: str = "english",
        game_dir: Optional[Path] = None,
    ) -> None:
        env_save = os.environ.get("STELLARIS_SAVE")
        resolved_save = save_path or env_save
        self.save_path = Path(resolved_save).expanduser() if resolved_save else None
        self.language = os.environ.get("STELLARIS_LANGUAGE", language)
        self.game_dir = Path(game_dir).expanduser() if game_dir else detect_game_dir()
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
        path = self.resolve_save_path()
        if path is None:
            raise FileNotFoundError("no Stellaris save found; pass --save or set STELLARIS_SAVE")
        save = read_save(path)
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
        if self._state is None:
            return self.refresh()
        return self._state

    @property
    def loaded_path(self) -> Optional[Path]:
        return self._loaded_path


class McpServer:
    def __init__(self, store: StateStore) -> None:
        self.store = store
        self.tools = self._tool_definitions()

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
        return self._error(request_id, -32601, f"method not found: {method}")

    def _initialize(self, params: Dict[str, Any]) -> Dict[str, Any]:
        requested = params.get("protocolVersion")
        protocol_version = (
            requested if requested in SUPPORTED_PROTOCOL_VERSIONS else LATEST_PROTOCOL_VERSION
        )
        return {
            "protocolVersion": protocol_version,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": (
                "Read-only Stellaris save snapshot. Use get_state, get_player, "
                "get_empire, get_planets, get_planet, and get_relations."
            ),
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
        except Exception as exc:  # tool errors are returned as content, not protocol errors
            return self._ok(
                request_id,
                {
                    "content": [{"type": "text", "text": f"Error: {exc}"}],
                    "isError": True,
                },
            )
        return self._ok(
            request_id,
            {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True),
                    }
                ],
                "isError": False,
            },
        )

    def _dispatch_tool(self, name: str, arguments: Dict[str, Any]) -> Any:
        if name == "get_state":
            state = self.store.state()
            return state_view(
                state,
                include_empires=bool(arguments.get("include_empires", False)),
                include_planets=bool(arguments.get("include_planets", False)),
            )
        if name == "list_empires":
            state = self.store.state()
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
            state = self.store.state()
            return player_view(state, include_planets=bool(arguments.get("include_planets", True)))
        if name == "get_empire":
            state = self.store.state()
            empire_id = str(arguments.get("empire_id") or state.player_id)
            if empire_id not in state.empires:
                raise KeyError(f"unknown empire {empire_id!r}")
            return empire_view(
                state.empires[empire_id],
                include_planets=bool(arguments.get("include_planets", True)),
            )
        if name == "get_planets":
            state = self.store.state()
            empire_id = str(arguments.get("empire_id") or state.player_id)
            if empire_id not in state.empires:
                raise KeyError(f"unknown empire {empire_id!r}")
            return [
                planet_view(state.empires[empire_id].planets[planet_id])
                for planet_id in sorted(state.empires[empire_id].planets)
            ]
        if name == "get_planet":
            state = self.store.state()
            planet_id = arguments.get("planet_id")
            if not planet_id:
                raise ValueError("get_planet requires planet_id")
            return planet_view(state.planet(str(planet_id)))
        if name == "get_relations":
            state = self.store.state()
            empire_id = str(arguments.get("empire_id") or state.player_id)
            if empire_id not in state.empires:
                raise KeyError(f"unknown empire {empire_id!r}")
            return state.empires[empire_id].relations
        if name == "reload_state":
            state = self.store.refresh()
            return state_view(state, include_empires=False)
        raise KeyError(f"unknown tool {name!r}")

    def _tool_definitions(self) -> List[Dict[str, Any]]:
        return [
            {
                "name": "get_state",
                "description": "Read a compact snapshot of the current Stellaris save.",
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
                "description": "List every known empire in the current save.",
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
                "description": "Return one empire by id; defaults to the player empire.",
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
                "description": "Return all planets owned by an empire; defaults to the player.",
                "inputSchema": {
                    "type": "object",
                    "properties": {"empire_id": {"type": "string"}},
                    "additionalProperties": False,
                },
            },
            {
                "name": "get_planet",
                "description": "Return one planet by id.",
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
                "description": "Re-read the save file and replace the cached snapshot.",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
        ]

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
