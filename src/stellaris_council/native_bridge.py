"""Live macOS Unix-socket bridge client and SaveWatch fallback bridge.

Connects Python to the injected ``libstellaris_bridge.dylib`` over
``/tmp/stellaris_council_<uid>.sock`` (JSON-RPC 2.0-style newline-delimited).
All mutations strictly pass through:
  1. actor/rationale validation (AGENTS.md invariant),
  2. ``EconomyAndTradeGuard`` (prevents monthly-tick trade-deal cancellation),
  3. single-frame atomic empire switching when directing AI empires.
"""

from __future__ import annotations

import copy
import json
import os
import socket
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .economy_guard import EconomyAndTradeGuard
from .knowledge import LocalGameKnowledge
from .localisation import Localisation
from .models import Action, ActionResult, GameState
from .probe import detect_game_dir, probe_install
from .save_adapter import game_state_from_save
from .savefile import find_bundled_save, read_save_fast


def default_socket_path() -> Path:
    env = os.environ.get("STELLARIS_BRIDGE_SOCK")
    if env:
        return Path(env)
    return Path(f"/tmp/stellaris_council_{os.getuid()}.sock")


class MacSocketClient:
    """Thin newline-delimited JSON-RPC client for libstellaris_bridge.dylib."""

    def __init__(self, sock_path: Optional[Path] = None, timeout: float = 4.0) -> None:
        self.sock_path = Path(sock_path) if sock_path else default_socket_path()
        self.timeout = timeout
        self._next_id = 1

    def exists(self) -> bool:
        return self.sock_path.exists()

    def call(self, method: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        req_id = self._next_id
        self._next_id += 1
        payload = (
            json.dumps(
                {"id": req_id, "method": method, "params": params or {}},
                ensure_ascii=False,
            )
            + "\n"
        ).encode("utf-8")

        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(self.timeout)
            s.connect(str(self.sock_path))
            s.sendall(payload)
            chunks: List[bytes] = []
            while True:
                data = s.recv(65536)
                if not data:
                    break
                chunks.append(data)
                if b"\n" in data:
                    break
        raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
        if not raw:
            raise RuntimeError("empty response from native macOS bridge")
        first_line = raw.splitlines()[0]
        return json.loads(first_line)

    def ping(self) -> Optional[Dict[str, Any]]:
        if not self.exists():
            return None
        try:
            resp = self.call("ping")
            if resp.get("ok"):
                return resp.get("result")
        except Exception:
            return None
        return None


def _build_effect_for_action(action: Action) -> Optional[str]:
    """Translate structured governance actions into whitelisted Clausewitz effects."""
    p = action.payload or {}
    kind = action.kind

    if kind == "set_policy":
        policy = str(p.get("policy") or "").strip()
        option = str(p.get("option") or "").strip()
        if policy and option and _safe_id(policy) and _safe_id(option):
            return f"{{ set_policy = {{ policy = {policy} option = {option} cooldown = no }} }}"
    elif kind == "add_edict":
        edict = str(p.get("edict") or "").strip()
        if edict and _safe_id(edict):
            return f"{{ set_country_edict = {edict} }}"
    elif kind == "remove_edict":
        edict = str(p.get("edict") or "").strip()
        if edict and _safe_id(edict):
            return f"{{ remove_country_edict = {edict} }}"
    elif kind == "toggle_edict":
        edict = str(p.get("edict") or "").strip()
        enable = bool(p.get("enable", True))
        if edict and _safe_id(edict):
            return f"{{ set_country_edict = {edict} }}" if enable else f"{{ remove_country_edict = {edict} }}"
    elif kind == "activate_tradition":
        trad = str(p.get("tradition") or "").strip()
        if trad and _safe_id(trad):
            return f"{{ add_tradition = {trad} }}"
    elif kind == "activate_ascension_perk":
        perk = str(p.get("perk") or "").strip()
        if perk and _safe_id(perk):
            return f"{{ add_ascension_perk = {perk} }}"
    elif kind == "select_research":
        tech = str(p.get("tech") or "").strip()
        if tech and _safe_id(tech):
            return f"{{ add_research_option = {tech} }}"
    elif kind == "set_designation" and action.planet_id:
        desig = str(p.get("designation") or "").strip()
        if desig and _safe_id(desig):
            return (
                f"{{ random_owned_planet = {{ limit = {{ is_planet_id = {action.planet_id} }} "
                f"set_colony_type = {desig} }} }}"
            )
    elif kind == "queue_building" and action.planet_id:
        bldg = str(p.get("building") or "").strip()
        if bldg and _safe_id(bldg):
            return (
                f"{{ random_owned_planet = {{ limit = {{ is_planet_id = {action.planet_id} }} "
                f"add_building = {bldg} }} }}"
            )
    elif kind == "build_amenity" and action.planet_id:
        return (
            f"{{ random_owned_planet = {{ limit = {{ is_planet_id = {action.planet_id} }} "
            f"add_building = building_holo_theatres }} }}"
        )
    elif kind == "queue_district" and action.planet_id:
        dist = str(p.get("district") or "").strip()
        if dist and _safe_id(dist):
            return (
                f"{{ random_owned_planet = {{ limit = {{ is_planet_id = {action.planet_id} }} "
                f"add_district = {dist} }} }}"
            )
    elif kind == "enact_decision" and action.planet_id:
        dec = str(p.get("decision") or "").strip()
        if dec and _safe_id(dec):
            return (
                f"{{ random_owned_planet = {{ limit = {{ is_planet_id = {action.planet_id} }} "
                f"add_decision = {dec} }} }}"
            )
    elif kind == "select_event_option":
        event_id = str(p.get("event_id") or "").strip()
        if event_id and _safe_event_id(event_id):
            return None  # Handled via console event / native command
    elif kind == "empire_directive_effect":
        raw = str(p.get("effect") or "").strip()
        if raw.startswith("{") and raw.endswith("}"):
            return raw
    return None


def _safe_id(token: str) -> bool:
    return all(c.isalnum() or c == "_" for c in token)


def _safe_event_id(token: str) -> bool:
    return all(c.isalnum() or c in ("_", ".", "-") for c in token)


_FALLBACK_4X_SCRIPT_MAP: Dict[str, str] = {
    "research_lab": "building_research_lab_1",
    "foundry": "building_foundry_1",
    "factory": "building_factory_1",
    "holo_theatre": "building_holo_theatres",
    "commercial_zone": "building_commercial_zone",
    "food_processing": "building_food_processing_facility",
    "mineral_purification": "building_mineral_purification_plant",
    "energy_grid": "building_energy_grid",
    "stronghold": "building_stronghold",
    "fortress": "building_fortress",
    "temple": "building_temple",
    "city": "district_city",
    "industrial": "district_industrial",
    "mining": "district_mining",
    "generator": "district_generator",
    "agriculture": "district_farming",
    "farming": "district_farming",
}


def _resolve_4x_key(kind: str, key: str) -> str:
    raw = str(key or "").strip()
    if not raw:
        return ""
    try:
        from .governor import resolve_4x_script_id  # type: ignore[attr-defined]

        resolved = resolve_4x_script_id(kind, raw)
        if resolved:
            return str(resolved)
    except Exception:
        pass
    if raw in _FALLBACK_4X_SCRIPT_MAP:
        return _FALLBACK_4X_SCRIPT_MAP[raw]
    if kind == "building" and not raw.startswith("building_"):
        return f"building_{raw}"
    if kind == "district" and not raw.startswith("district_"):
        return f"district_{raw}"
    return raw


def _parse_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    s = str(value or "").strip()
    if s.lstrip("-").isdigit():
        return int(s)
    return default


class NativeMacBridge:
    """Production GameBridge backed by libstellaris_bridge.dylib + fast .sav reader."""

    def __init__(
        self,
        sock_path: Optional[Path] = None,
        save_path: Optional[Path] = None,
        game_dir: Optional[Path] = None,
        language: str = "simp_chinese",
        guard: Optional[EconomyAndTradeGuard] = None,
        allow_console_fallback: bool = True,
        player_legal_only: bool = True,
        knowledge: Optional[LocalGameKnowledge] = None,
    ) -> None:
        self.client = MacSocketClient(sock_path)
        self.explicit_save = Path(save_path).expanduser() if save_path else None
        self.game_dir = Path(game_dir).expanduser() if game_dir else detect_game_dir()
        self.language = language
        self.guard = guard or EconomyAndTradeGuard()
        self.allow_console_fallback = allow_console_fallback
        self.player_legal_only = player_legal_only
        self.knowledge = knowledge

        self._state: Optional[GameState] = None
        self._state_version: int = 0
        self._loaded_save: Optional[Path] = None
        self._loaded_mtime: float = 0.0
        self.audit_log: List[Dict[str, Any]] = []
        self._receipts: Dict[str, Dict[str, Any]] = {}

    @property
    def state_version(self) -> int:
        return self._state_version

    def set_language(self, language: str) -> None:
        if language == self.language:
            return
        self.language = language
        if self.knowledge is not None and hasattr(self.knowledge, "set_language"):
            self.knowledge.set_language(language)
        self._loaded_mtime = 0.0
        self._state_version += 1

    def _get_knowledge(self) -> LocalGameKnowledge:
        if self.knowledge is None:
            self.knowledge = LocalGameKnowledge(self.game_dir, language=self.language)
        return self.knowledge

    def resolve_save_path(self) -> Optional[Path]:
        if self.explicit_save is not None:
            return self.explicit_save
        if self.game_dir is not None:
            info = probe_install(self.game_dir)
            newest = info.get("newest_save")
            if newest:
                return Path(newest)
            bundled = find_bundled_save(self.game_dir)
            if bundled is not None:
                return bundled
        return None

    def bridge_info(self) -> Dict[str, Any]:
        ping = self.client.ping()
        if ping is not None:
            return {
                "connected": True,
                "backend": "native_macos_dylib",
                "socket": str(self.client.sock_path),
                **ping,
            }
        return {
            "connected": False,
            "backend": "save_watch_readonly",
            "socket": str(self.client.sock_path),
            "mode": "disconnected",
            "hooked": False,
        }

    def _ensure_state_loaded(self, force_reload: bool = False) -> GameState:
        save_path = self.resolve_save_path()
        if save_path is not None and save_path.exists():
            mtime = save_path.stat().st_mtime
            if self._state is None or force_reload or save_path != self._loaded_save or mtime > self._loaded_mtime:
                save = read_save_fast(save_path)
                loc = (
                    Localisation.from_game_dir(self.game_dir, self.language)
                    if self.game_dir is not None
                    else None
                )
                self._state = game_state_from_save(save, loc)
                self._loaded_save = save_path
                self._loaded_mtime = mtime
                self._state_version += 1
        elif self._state is None:
            self._state = GameState()
            self._state_version += 1

        # Overlay live clock/pause telemetry from injected dylib if connected
        ping = self.client.ping()
        if ping and ping.get("mode") == "active":
            try:
                ls_resp = self.client.call("get_live_status")
                if ls_resp.get("ok"):
                    ls = ls_resp.get("result") or {}
                    new_paused = bool(ls.get("paused"))
                    new_speed = int(ls.get("speed", 0))
                    if self._state.paused != new_paused or self._state.speed != new_speed:
                        self._state.paused = new_paused
                        self._state.speed = new_speed
                        self._state_version += 1
            except Exception:
                pass
        return self._state

    def observe_shared(self, force_reload: bool = False) -> GameState:
        """Fast read-only state reference (no deep copy) for internal UI/LLM/MCP reads."""
        return self._ensure_state_loaded(force_reload=force_reload)

    def observe(self, force_reload: bool = False) -> GameState:
        return copy.deepcopy(self._ensure_state_loaded(force_reload=force_reload))

    def sync_live_snapshot(self) -> Dict[str, Any]:
        """Ask the injected game to write an autosave, then reload it."""
        ping = self.client.ping()
        if not ping or ping.get("mode") != "active":
            self.observe(force_reload=True)
            return {
                "ok": True,
                "synced_via": "disk_reload",
                "save": str(self._loaded_save) if self._loaded_save else None,
                "date": self._state.date if self._state else "",
            }
        prev_mtime = self._loaded_mtime
        resp = self.client.call("sync_autosave")
        if not resp.get("ok"):
            return {"ok": False, "error": resp.get("error", "sync_autosave failed")}
        # Wait briefly for autosave file write
        deadline = time.time() + 5.0
        while time.time() < deadline:
            sp = self.resolve_save_path()
            if sp and sp.exists() and sp.stat().st_mtime > prev_mtime:
                break
            time.sleep(0.15)
        self.observe(force_reload=True)
        return {
            "ok": True,
            "synced_via": "native_autosave",
            "save": str(self._loaded_save) if self._loaded_save else None,
            "date": self._state.date if self._state else "",
        }

    def get_live_status(self) -> Dict[str, Any]:
        """Return live telemetry from the injected bridge, degrading gracefully."""
        if not self.client.exists():
            return {"in_game": False, "paused": bool(self._state.paused) if self._state else True, "speed": int(self._state.speed or 0) if self._state else 0, "open_event_count": 0}
        try:
            resp = self.client.call("get_live_status")
            if resp.get("ok") and isinstance(resp.get("result"), dict):
                return dict(resp["result"])
        except Exception:
            pass
        return {"in_game": False, "paused": bool(self._state.paused) if self._state else True, "speed": int(self._state.speed or 0) if self._state else 0, "open_event_count": 0}

    def get_active_events(self) -> Dict[str, Any]:
        """Query currently open pop-up event windows from the injected bridge."""
        ping = self.client.ping()
        if not ping or ping.get("mode") != "active":
            return {"supported": False, "events": [], "diagnostic": "bridge_disconnected"}
        try:
            resp = self.client.call("get_active_events")
            if resp.get("ok") and isinstance(resp.get("result"), dict):
                res = resp["result"]
                if "supported" not in res and "events" not in res:
                    return {"supported": False, "events": [], "diagnostic": "get_active_events_unsupported"}
                return {
                    "supported": bool(res.get("supported", True)),
                    "events": list(res.get("events") or []),
                    "diagnostic": str(res.get("diagnostic") or ""),
                }
            return {
                "supported": False,
                "events": [],
                "diagnostic": str(resp.get("error") or "get_active_events_failed"),
            }
        except Exception as exc:
            return {"supported": False, "events": [], "diagnostic": str(exc)}

    def select_event_option(self, window_id: Any, option_index: int) -> Dict[str, Any]:
        """Ask the native bridge to select an enabled option in an open event window."""
        ping = self.client.ping()
        if not ping or ping.get("mode") != "active":
            return {"accepted": False, "window_id": window_id, "option_index": int(option_index), "reason": "bridge_disconnected"}
        try:
            resp = self.client.call(
                "select_event_option",
                {"window_id": window_id, "option_index": int(option_index)},
            )
            res = resp.get("result") or {}
            if not resp.get("ok"):
                return {"accepted": False, "window_id": window_id, "option_index": int(option_index), "reason": str(resp.get("error") or "rpc_error")}
            return {
                "accepted": bool(res.get("accepted", False)),
                "window_id": res.get("window_id", window_id),
                "option_index": int(res.get("option_index", option_index)),
                "reason": str(res.get("reason") or ""),
            }
        except Exception as exc:
            return {"accepted": False, "window_id": window_id, "option_index": int(option_index), "reason": str(exc)}

    def dry_run_command(self, command_class: str, fields: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Construct and validate a native command via IsValid() without posting it."""
        ping = self.client.ping()
        if not ping or ping.get("mode") != "active":
            return {"valid": False, "command": command_class, "reason": "bridge_disconnected"}
        try:
            resp = self.client.call(
                "dry_run_command",
                {"command_class": str(command_class), "fields": dict(fields or {})},
            )
            res = resp.get("result") or {}
            if not resp.get("ok") or ("valid" not in res):
                return {"valid": False, "command": command_class, "reason": str(resp.get("error") or "dry_run_unsupported")}
            return {
                "valid": bool(res.get("valid", False)),
                "command": str(res.get("command") or command_class),
                "reason": str(res.get("reason") or ""),
            }
        except Exception as exc:
            return {"valid": False, "command": command_class, "reason": str(exc)}

    def queue_buildable(
        self,
        kind: str,
        key: str,
        *,
        country_id: Optional[int] = None,
        planet_id: Optional[int] = None,
        colony_id: Optional[int] = None,
        queue_id: Optional[int] = None,
        zone_id: Optional[int] = None,
        design_id: Optional[int] = None,
        deposit_id: Optional[int] = None,
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        """Queue or dry-run a player-legal CBuildable via the native bridge."""
        resolved_key = _resolve_4x_key(kind, key)
        ping = self.client.ping()
        if not ping or ping.get("mode") != "active":
            return {"accepted": False, "valid": False, "kind": kind, "key": resolved_key, "reason": "bridge_disconnected"}
        params: Dict[str, Any] = {
            "kind": str(kind),
            "key": resolved_key,
            "dry_run": bool(dry_run),
        }
        if country_id is not None:
            params["country_id"] = int(country_id)
        if planet_id is not None:
            params["planet_id"] = int(planet_id)
        if colony_id is not None:
            params["colony_id"] = int(colony_id)
        if queue_id is not None:
            params["queue_id"] = int(queue_id)
        if zone_id is not None:
            params["zone_id"] = int(zone_id)
        if design_id is not None:
            params["design_id"] = int(design_id)
        if deposit_id is not None:
            params["deposit_id"] = int(deposit_id)
        try:
            resp = self.client.call("queue_buildable", params)
            res = resp.get("result") or {}
            # Detect old/mock sockets that return generic {"accepted": True} without schema fields.
            if not resp.get("ok") or ("valid" not in res and "kind" not in res):
                return {
                    "accepted": False,
                    "valid": False,
                    "unsupported": True,
                    "kind": kind,
                    "key": resolved_key,
                    "reason": str(resp.get("error") or "queue_buildable 未支持"),
                }
            return {
                "accepted": bool(res.get("accepted", False)),
                "valid": bool(res.get("valid", False)),
                "kind": str(res.get("kind") or kind),
                "key": str(res.get("key") or resolved_key),
                "reason": str(res.get("reason") or ""),
            }
        except Exception as exc:
            return {"accepted": False, "valid": False, "unsupported": True, "kind": kind, "key": resolved_key, "reason": str(exc)}

    def get_receipt(self, request_id: str) -> Optional[Dict[str, Any]]:
        return dict(self._receipts[request_id]) if request_id in self._receipts else None

    def _record_receipt(self, request_id: str, status: str, detail: str, ok: bool) -> None:
        if not request_id:
            return
        self._receipts[request_id] = {
            "request_id": request_id,
            "status": status,
            "ok": ok,
            "detail": detail,
            "ts": time.time(),
        }

    def execute(self, action: Action) -> ActionResult:
        if not action.actor or not action.rationale:
            return ActionResult(
                ok=False,
                action=action,
                detail="Action rejected: actor and rationale are required",
                turn=action.turn,
            )

        state = self.observe()
        request_id = str((action.payload or {}).get("request_id") or "").strip()
        if request_id and request_id in self._receipts:
            prev = self._receipts[request_id]
            dup_detail = f"duplicate request_id={request_id} (prior status={prev['status']}: {prev['detail']})"
            self.audit_log.append(
                {
                    "ts": time.time(),
                    "date": state.date,
                    "actor": action.actor,
                    "empire_id": action.empire_id,
                    "kind": action.kind,
                    "planet_id": action.planet_id,
                    "payload": dict(action.payload),
                    "rationale": action.rationale,
                    "request_id": request_id,
                    "receipt_status": "duplicate",
                    "ok": bool(prev["ok"]),
                    "detail": dup_detail,
                }
            )
            return ActionResult(ok=bool(prev["ok"]), action=action, detail=dup_detail, turn=state.turn)

        # 1. Pre-flight monthly-tick & trade-deal safety guard
        verdict = self.guard.validate_action(state, action)
        audit_entry: Dict[str, Any] = {
            "ts": time.time(),
            "date": state.date,
            "actor": action.actor,
            "empire_id": action.empire_id,
            "kind": action.kind,
            "planet_id": action.planet_id,
            "payload": dict(action.payload),
            "rationale": action.rationale,
            "guard": verdict.as_dict(),
        }
        if request_id:
            audit_entry["request_id"] = request_id
        if not verdict.allowed:
            audit_entry["ok"] = False
            audit_entry["receipt_status"] = "rejected"
            audit_entry["detail"] = f"[贸易/资源护栏拦截] {verdict.reason}"
            self._record_receipt(request_id, "rejected", audit_entry["detail"], False)
            self.audit_log.append(audit_entry)
            return ActionResult(ok=False, action=action, detail=audit_entry["detail"], turn=state.turn)

        # 2. Clock / sync actions
        ping = self.client.ping()
        if action.kind == "sync_snapshot":
            sr = self.sync_live_snapshot()
            audit_entry["ok"] = bool(sr.get("ok"))
            audit_entry["detail"] = f"snapshot synced ({sr.get('synced_via')}, date={sr.get('date')})"
            self.audit_log.append(audit_entry)
            return ActionResult(ok=audit_entry["ok"], action=action, detail=audit_entry["detail"], turn=state.turn)

        if ping is None or ping.get("mode") != "active":
            audit_entry["ok"] = False
            audit_entry["detail"] = (
                "未检测到已注入的 macOS 游戏进程（请通过 scripts/run_stellaris_bridge_macos.command 启动群星）"
            )
            self.audit_log.append(audit_entry)
            return ActionResult(ok=False, action=action, detail=audit_entry["detail"], turn=state.turn)

        if action.kind == "set_paused":
            paused = bool(action.payload.get("paused", True))
            resp = self.client.call("set_paused", {"paused": paused})
            ok = bool(resp.get("ok") and (resp.get("result") or {}).get("accepted", True))
            detail = f"game_paused={paused}" if ok else str(resp.get("error") or resp.get("result"))
            audit_entry["ok"] = ok
            audit_entry["detail"] = detail
            self.audit_log.append(audit_entry)
            return ActionResult(ok=ok, action=action, detail=detail, turn=state.turn)

        if action.kind == "set_speed":
            speed = max(0, min(4, int(action.payload.get("speed", 2))))
            resp = self.client.call("set_speed", {"speed": speed})
            res = resp.get("result") or {}
            ok = bool(resp.get("ok") and res.get("accepted", False))
            detail = f"speed={speed} (steps={res.get('steps_posted', 0)})" if ok else str(resp.get("error") or res)
            audit_entry["ok"] = ok
            audit_entry["detail"] = detail
            self.audit_log.append(audit_entry)
            return ActionResult(ok=ok, action=action, detail=detail, turn=state.turn)

        # 3. Native C*Command & RPC dispatch (player-legal engine commands with real IsValid()!)
        player_id = int(state.player_id) if (state.player_id and state.player_id.isdigit()) else 0
        target_id = int(action.empire_id) if action.empire_id.isdigit() else player_id
        is_player_target = (action.empire_id == state.player_id or target_id == player_id)

        def _colony_int(pid_val: Optional[str]) -> int:
            if not pid_val:
                return 0
            emp = state.empires.get(action.empire_id)
            pl = emp.planets.get(str(pid_val)) if emp else None
            raw_col = pl.colony_id if (pl and pl.colony_id and pl.colony_id.isdigit()) else str(pid_val)
            return int(raw_col) if raw_col.isdigit() else 0

        # 3a. Direct event option selection RPC
        if action.kind == "select_event_option" and "window_id" in action.payload and "option_index" in action.payload:
            ev_res = self.select_event_option(
                action.payload["window_id"],
                int(action.payload["option_index"]),
            )
            ok = bool(ev_res.get("accepted"))
            detail = f"select_event_option win={ev_res.get('window_id')} opt={ev_res.get('option_index')}" if ok else (ev_res.get("reason") or "event option rejected")
            audit_entry["ok"] = ok
            audit_entry["receipt_status"] = "accepted" if ok else "rejected"
            audit_entry["detail"] = detail
            self._record_receipt(request_id, audit_entry["receipt_status"], detail, ok)
            self.audit_log.append(audit_entry)
            return ActionResult(ok=ok, action=action, detail=detail, turn=state.turn)

        # 3b. Direct queue_buildable RPC for planets, zones, blockers, ships, starbases
        buildable_kind_map = {
            "queue_building": ("building", "building"),
            "queue_district": ("district", "district"),
            "build_amenity": ("building", "building"),
            "queue_zone": ("zone", "zone"),
            "clear_blocker": ("blocker", "blocker"),
            "queue_ship": ("ship", "design"),
            "queue_starbase_module": ("starbase_module", "module"),
            "queue_starbase_building": ("starbase_building", "building"),
            "upgrade_starbase": ("starbase_upgrade", "upgrade"),
        }
        if action.kind in buildable_kind_map:
            b_kind, key_field = buildable_kind_map[action.kind]
            p = action.payload or {}
            raw_key = str(p.get("key") or p.get(key_field) or p.get("item") or ("holo_theatre" if action.kind == "build_amenity" else "")).strip()
            pid_int = int(action.planet_id) if (action.planet_id and str(action.planet_id).isdigit()) else (int(p["planet_id"]) if str(p.get("planet_id") or "").isdigit() else None)
            col_int = int(p["colony_id"]) if str(p.get("colony_id") or "").isdigit() else (_colony_int(action.planet_id) or None)
            qb = self.queue_buildable(
                b_kind,
                raw_key,
                country_id=target_id,
                planet_id=pid_int,
                colony_id=col_int,
                queue_id=int(p["queue_id"]) if str(p.get("queue_id") or "").isdigit() else None,
                zone_id=int(p["zone_id"]) if str(p.get("zone_id") or "").isdigit() else None,
                design_id=int(p["design_id"]) if str(p.get("design_id") or "").isdigit() else None,
                deposit_id=int(p["deposit_id"]) if str(p.get("deposit_id") or "").isdigit() else None,
                dry_run=bool(p.get("dry_run", False)),
            )
            if qb.get("accepted"):
                detail = f"queue_buildable {qb.get('kind')}:{qb.get('key')} ({'dry_run valid' if p.get('dry_run') else 'queued'})"
                if not p.get("dry_run"):
                    self.guard.record_action_spend(
                        action.empire_id, state.date, verdict.estimated_cost, verdict.estimated_monthly_delta
                    )
                audit_entry["ok"] = True
                audit_entry["receipt_status"] = "accepted"
                audit_entry["detail"] = detail
                self._record_receipt(request_id, "accepted", detail, True)
                self.audit_log.append(audit_entry)
                return ActionResult(ok=True, action=action, detail=detail, turn=state.turn)
            if qb.get("unsupported") and self.player_legal_only and is_player_target:
                msg = (
                    f"已拦截作弊式控制台回退：原生 queue_buildable 当前未支持 {action.kind!r} "
                    f"({qb.get('reason')})，为保证与玩家操作完全一致，已拒绝通过控制台修改状态。"
                )
                audit_entry["ok"] = False
                audit_entry["receipt_status"] = "rejected"
                audit_entry["detail"] = msg
                self._record_receipt(request_id, "rejected", msg, False)
                self.audit_log.append(audit_entry)
                return ActionResult(ok=False, action=action, detail=msg, turn=state.turn)
            if not qb.get("unsupported") or not self.allow_console_fallback or (self.player_legal_only and is_player_target):
                detail = str(qb.get("reason") or f"queue_buildable rejected ({b_kind}:{raw_key})")
                audit_entry["ok"] = False
                audit_entry["receipt_status"] = "rejected"
                audit_entry["detail"] = detail
                self._record_receipt(request_id, "rejected", detail, False)
                self.audit_log.append(audit_entry)
                return ActionResult(ok=False, action=action, detail=detail, turn=state.turn)

        native_cmd_payload: Optional[Dict[str, Any]] = None
        if action.payload.get("command_class"):
            native_cmd_payload = action.payload
        elif action.kind in ("add_edict", "remove_edict", "toggle_edict"):
            edict_key = str(action.payload.get("edict") or "").strip()
            if edict_key and _safe_id(edict_key):
                if action.kind == "add_edict":
                    enable = True
                elif action.kind == "remove_edict":
                    enable = False
                else:
                    enable = bool(action.payload.get("enable", True))
                native_cmd_payload = {
                    "command_class": "CAddEdictCommand" if enable else "CRemoveEdictCommand",
                    "fields": {
                        "u32_0x48": target_id,
                        "str_0x20": edict_key,
                    },
                }
        elif action.kind == "set_council_agenda":
            ag_key = str(action.payload.get("agenda") or "").strip()
            if ag_key and _safe_id(ag_key):
                native_cmd_payload = {
                    "command_class": "CSetCouncilAgendaCommand",
                    "fields": {
                        "u32_0x48": target_id,
                        "str_0x20": ag_key,
                    },
                }
        elif action.kind == "finish_agenda":
            native_cmd_payload = {
                "command_class": "CFinishAgendaCommand",
                "fields": {"u32_0x1c": target_id},
            }
        elif action.kind == "early_finish_agenda":
            native_cmd_payload = {
                "command_class": "CEarlyFinishAgendaCommand",
                "fields": {"u32_0x1c": target_id},
            }
        elif action.kind == "set_policy":
            pol_key = str(action.payload.get("policy") or "").strip()
            opt_key = str(action.payload.get("option") or "").strip()
            if pol_key and opt_key and _safe_id(pol_key) and _safe_id(opt_key):
                opt_idx = -1
                meta = self._get_knowledge().policies().get(pol_key)
                if meta:
                    for idx, o in enumerate(meta.get("options") or []):
                        if o.get("key") == opt_key:
                            opt_idx = idx
                            break
                native_cmd_payload = {
                    "command_class": "CSetPolicyCommand",
                    "fields": {
                        "u32_0x30": target_id,
                        "policy_0x20": pol_key,
                        "policy_option_0x28": opt_key,
                        "option_index": opt_idx,
                    },
                }
        elif action.kind == "select_research":
            tech_key = str(action.payload.get("tech") or "").strip()
            if tech_key and _safe_id(tech_key):
                native_cmd_payload = {
                    "command_class": "CResearchTechnologyCommand",
                    "fields": {
                        "u32_0x1c": target_id,
                        "tech_0x20": tech_key,
                    },
                }
        elif action.kind == "set_designation" and action.planet_id:
            desig_key = str(action.payload.get("designation") or "").strip()
            if desig_key and _safe_id(desig_key):
                # In 4.x, CSetColonyTypeCommand takes the colony ID (or planet ID fallback for 3.x)
                emp = state.empires.get(action.empire_id)
                pl = emp.planets.get(str(action.planet_id)) if emp else None
                raw_col = pl.colony_id if (pl and pl.colony_id and pl.colony_id.isdigit()) else str(action.planet_id)
                col_id_int = int(raw_col) if raw_col.isdigit() else 0
                native_cmd_payload = {
                    "command_class": "CSetColonyTypeCommand",
                    "fields": {
                        "u32_0x20": target_id,
                        "u32_0x1c": col_id_int,
                        "colony_type_0x28": desig_key,
                    },
                }
        elif action.kind == "activate_tradition":
            trad_key = str(action.payload.get("tradition") or "").strip()
            if trad_key and _safe_id(trad_key):
                native_cmd_payload = {
                    "command_class": "CCountryActivateTraditionCommand",
                    "fields": {
                        "u32_0x1c": target_id,
                        "tradition_0x20": trad_key,
                    },
                }
        elif action.kind == "activate_ascension_perk":
            perk_key = str(action.payload.get("perk") or "").strip()
            if perk_key and _safe_id(perk_key):
                native_cmd_payload = {
                    "command_class": "CCountryActivateAscensionPerkCommand",
                    "fields": {
                        "u32_0x1c": target_id,
                        "asc_perk_0x20": perk_key,
                    },
                }
        elif action.kind == "activate_relic":
            relic_key = str(action.payload.get("relic") or "").strip()
            if relic_key and _safe_id(relic_key):
                native_cmd_payload = {
                    "command_class": "CActivateRelicCommand",
                    "fields": {
                        "u32_0x48": target_id,
                        "str_0x20": relic_key,
                        "u32_0x4c": 0,
                    },
                }
        elif action.kind == "ascend_planet" and action.planet_id:
            emp = state.empires.get(action.empire_id)
            pl = emp.planets.get(str(action.planet_id)) if emp else None
            raw_col = pl.colony_id if (pl and pl.colony_id and pl.colony_id.isdigit()) else str(action.planet_id)
            if raw_col.isdigit():
                native_cmd_payload = {
                    "command_class": "CIncreasePlanetaryAscensionTierCommand",
                    "fields": {"u32_0x1c": int(raw_col)},
                }
        elif action.kind == "set_situation_approach":
            sit_id = str(action.payload.get("situation_id") or "").strip()
            approach = str(action.payload.get("approach") or "").strip()
            if sit_id.isdigit() and approach and _safe_id(approach):
                native_cmd_payload = {
                    "command_class": "CSetSituationApproachCommand",
                    "fields": {
                        "u32_0x1c": int(sit_id),
                        "str_0x20": approach,
                    },
                }
        elif action.kind == "toggle_auto_research":
            native_cmd_payload = {
                "command_class": "CAutoResearchTechnologyCommand",
                "fields": {"u32_0x1c": target_id},
            }
        elif action.kind == "cancel_research":
            tech_key = str(action.payload.get("tech") or "").strip()
            if tech_key and _safe_id(tech_key):
                native_cmd_payload = {
                    "command_class": "CCancelResearchTechnologyCommand",
                    "fields": {
                        "u32_0x1c": target_id,
                        "tech_0x20": tech_key,
                    },
                }
        elif action.kind in ("hire_leader", "fire_leader"):
            lid = str(action.payload.get("leader_id") or "").strip()
            if lid.isdigit():
                # Never allow dismissing the current ruler
                if action.kind == "fire_leader":
                    emp = state.empires.get(action.empire_id)
                    if emp and any(ld.get("id") == lid and ld.get("is_ruler") for ld in emp.leaders):
                        msg = "拒绝解雇当前帝国统治者"
                        audit_entry["ok"] = False
                        audit_entry["detail"] = msg
                        self.audit_log.append(audit_entry)
                        return ActionResult(ok=False, action=action, detail=msg, turn=state.turn)
                native_cmd_payload = {
                    "command_class": "CHireLeaderCommand" if action.kind == "hire_leader" else "CFireLeaderCommand",
                    "fields": {"u32_0x1c": target_id, "u32_0x20": int(lid)},
                }
        elif action.kind == "reinforce_fleet":
            fid = str(action.payload.get("fleet_id") or "").strip()
            if fid.isdigit():
                native_cmd_payload = {
                    "command_class": "CReinforceFleetCommand",
                    "fields": {"u32_0x1c": target_id, "u32_0x20": int(fid)},
                }
        elif action.kind == "switch_fleet_stance":
            fid = str(action.payload.get("fleet_id") or "").strip()
            if fid.isdigit():
                native_cmd_payload = {
                    "command_class": "CSwitchFleetStanceCommand",
                    "fields": {"u32_0x1c": int(fid)},
                }
        elif action.kind == "enact_decision" and action.planet_id:
            dec_key = str(action.payload.get("decision") or "").strip()
            if dec_key and _safe_id(dec_key):
                native_cmd_payload = {
                    "command_class": "CEnactDecisionCommand",
                    "fields": {"u32_0x1c": _colony_int(action.planet_id), "decision_0x20": dec_key},
                }
        # Market commands (guarded by EconomyAndTradeGuard above)
        elif action.kind == "market_buy":
            res_key = str(action.payload.get("resource") or "").strip()
            amt = _parse_int(action.payload.get("amount"), 100)
            if res_key and _safe_id(res_key):
                native_cmd_payload = {
                    "command_class": "CMarketBuyResourceCommand",
                    "fields": {"u32_0x1c": target_id, "resource_0x20": res_key, "i32_0x28": amt},
                }
        elif action.kind == "market_sell":
            res_key = str(action.payload.get("resource") or "").strip()
            amt = _parse_int(action.payload.get("amount"), 100)
            if res_key and _safe_id(res_key):
                native_cmd_payload = {
                    "command_class": "CMarketSellResourceCommand",
                    "fields": {"u32_0x1c": target_id, "resource_0x20": res_key, "i32_0x28": amt},
                }
        elif action.kind == "add_monthly_trade":
            res_key = str(action.payload.get("resource") or "").strip()
            amt = _parse_int(action.payload.get("amount"), 10)
            is_buy = bool(action.payload.get("buy", action.payload.get("trade_type") != "market_sell"))
            if res_key and _safe_id(res_key):
                native_cmd_payload = {
                    "command_class": "CAddMonthlyTradeCommand",
                    "fields": {"u32_0x1c": target_id, "resource_0x20": res_key, "i32_0x28": amt, "bool_0x2c": is_buy},
                }
        elif action.kind == "remove_monthly_trade":
            trade_id = _parse_int(action.payload.get("trade_id"), -1)
            if trade_id >= 0:
                native_cmd_payload = {
                    "command_class": "CRemoveMonthlyTradeCommand",
                    "fields": {"u32_0x1c": target_id, "u32_0x20": trade_id},
                }
        # Galactic Community commands
        elif action.kind == "galcom_join":
            native_cmd_payload = {"command_class": "CJoinCommunityCommand", "fields": {"u32_0x1c": target_id}}
        elif action.kind == "galcom_leave":
            native_cmd_payload = {"command_class": "CLeaveCommunityCommand", "fields": {"u32_0x1c": target_id}}
        elif action.kind == "galcom_propose":
            res_key = str(action.payload.get("resolution") or "").strip()
            if res_key and _safe_id(res_key):
                fields: Dict[str, Any] = {"u32_0x1c": target_id, "resolution_0x20": res_key}
                if "target_id" in action.payload:
                    fields["u32_0x28"] = _parse_int(action.payload["target_id"])
                native_cmd_payload = {"command_class": "CProposeResolutionCommand", "fields": fields}
        elif action.kind in ("galcom_support", "galcom_oppose", "galcom_abstain", "galcom_withdraw", "galcom_veto", "galcom_freeze"):
            cmd_map = {
                "galcom_support": "CSupportProposedResolutionCommand",
                "galcom_oppose": "COpposeProposedResolutionCommand",
                "galcom_abstain": "CAbstainProposedResolutionCommand",
                "galcom_withdraw": "CWithdrawProposedResolutionCommand",
                "galcom_veto": "CVetoResolutionCommand",
                "galcom_freeze": "CFreezeResolutionCommand",
            }
            fields = {"u32_0x1c": target_id}
            res_id = action.payload.get("resolution_id")
            res_key = str(action.payload.get("resolution") or "").strip()
            if res_id is not None and str(res_id).isdigit():
                fields["u32_0x20"] = int(res_id)
            elif res_key and _safe_id(res_key):
                fields["resolution_0x20"] = res_key
            native_cmd_payload = {"command_class": cmd_map[action.kind], "fields": fields}
        # Diplomacy commands
        elif action.kind == "diplo_propose":
            act_key = str(action.payload.get("diplo_action") or action.payload.get("action") or "").strip()
            recip = _parse_int(action.payload.get("target_id") or action.payload.get("recipient_id"), -1)
            if act_key and _safe_id(act_key) and recip >= 0:
                native_cmd_payload = {
                    "command_class": "CDiploActionProposeCommand",
                    "fields": {"u32_0x1c": target_id, "diplo_action_0x20": act_key, "u32_0x28": recip},
                }
        elif action.kind == "diplo_respond":
            accept = bool(action.payload.get("accept", True))
            offer_id = _parse_int(action.payload.get("offer_id") or action.payload.get("action_id"), 0)
            native_cmd_payload = {
                "command_class": "CDiploActionRespondCommand",
                "fields": {"u32_0x1c": target_id, "u32_0x20": offer_id, "bool_0x24": accept},
            }
        elif action.kind == "diplo_vote":
            accept = bool(action.payload.get("accept", True))
            offer_id = _parse_int(action.payload.get("offer_id") or action.payload.get("action_id"), 0)
            native_cmd_payload = {
                "command_class": "CDiploActionVoteCommand",
                "fields": {"u32_0x1c": target_id, "u32_0x20": offer_id, "bool_0x24": accept},
            }
        # Claims & Fleet / War commands
        elif action.kind in ("add_claim", "remove_claim"):
            sys_id = _parse_int(action.payload.get("system_id"), -1)
            if sys_id >= 0:
                native_cmd_payload = {
                    "command_class": "CAddSystemClaimCommand" if action.kind == "add_claim" else "CRemoveSystemClaimCommand",
                    "fields": {"u32_0x1c": target_id, "u32_0x20": sys_id},
                }
        elif action.kind == "merge_fleets":
            f1 = _parse_int(action.payload.get("fleet_id") or action.payload.get("source_fleet_id"), -1)
            f2 = _parse_int(action.payload.get("target_fleet_id"), -1)
            if f1 >= 0 and f2 >= 0:
                native_cmd_payload = {
                    "command_class": "CMergeFleetsCommand",
                    "fields": {"u32_0x1c": f1, "u32_0x20": f2},
                }
        elif action.kind == "fleet_upgrade":
            fid = _parse_int(action.payload.get("fleet_id"), -1)
            if fid >= 0:
                native_cmd_payload = {"command_class": "CFleetUpgradeDesignCommand", "fields": {"u32_0x1c": fid}}
        elif action.kind == "fleet_cancel_orders":
            fid = _parse_int(action.payload.get("fleet_id"), -1)
            if fid >= 0:
                native_cmd_payload = {"command_class": "CFleetCancelOrdersCommand", "fields": {"u32_0x1c": fid}}
        elif action.kind == "fleet_orbit":
            fid = _parse_int(action.payload.get("fleet_id"), -1)
            pid = _parse_int(action.planet_id or action.payload.get("planet_id"), -1)
            if fid >= 0 and pid >= 0:
                native_cmd_payload = {"command_class": "CFleetOrbitPlanetCommand", "fields": {"u32_0x1c": fid, "u32_0x20": pid}}
        elif action.kind == "fleet_move":
            fid = _parse_int(action.payload.get("fleet_id"), -1)
            sys_id = _parse_int(action.payload.get("system_id"), -1)
            if fid >= 0 and sys_id >= 0:
                native_cmd_payload = {"command_class": "CFleetFlyToCoordinatesCommand", "fields": {"u32_0x1c": fid, "u32_0x20": sys_id}}
        elif action.kind == "fleet_survey":
            fid = _parse_int(action.payload.get("fleet_id"), -1)
            tgt = _parse_int(action.payload.get("target_id") or action.payload.get("system_id"), -1)
            if fid >= 0 and tgt >= 0:
                native_cmd_payload = {"command_class": "CFleetSurveyDepositHolderCommand", "fields": {"u32_0x1c": fid, "u32_0x20": tgt}}
        elif action.kind == "fleet_build_station":
            fid = _parse_int(action.payload.get("fleet_id"), -1)
            tgt = _parse_int(action.planet_id or action.payload.get("planet_id") or action.payload.get("system_id"), -1)
            if fid >= 0 and tgt >= 0:
                native_cmd_payload = {"command_class": "CFleetBuildOrbitalStationCommand", "fields": {"u32_0x1c": fid, "u32_0x20": tgt}}
        elif action.kind == "fleet_colonize":
            fid = _parse_int(action.payload.get("fleet_id"), -1)
            pid = _parse_int(action.planet_id or action.payload.get("planet_id"), -1)
            if fid >= 0 and pid >= 0:
                native_cmd_payload = {"command_class": "CFleetColonizePlanetCommand", "fields": {"u32_0x1c": fid, "u32_0x20": pid}}
        elif action.kind == "fleet_research_anomalies":
            fid = _parse_int(action.payload.get("fleet_id"), -1)
            if fid >= 0:
                native_cmd_payload = {"command_class": "CFleetResearchAnomaliesCommand", "fields": {"u32_0x1c": fid}}
        elif action.kind == "fleet_land_armies":
            fid = _parse_int(action.payload.get("fleet_id"), -1)
            pid = _parse_int(action.planet_id or action.payload.get("planet_id"), -1)
            if fid >= 0 and pid >= 0:
                native_cmd_payload = {"command_class": "CFleetLandArmiesCommand", "fields": {"u32_0x1c": fid, "u32_0x20": pid}}
        elif action.kind == "fleet_bombard_stance":
            fid = _parse_int(action.payload.get("fleet_id"), -1)
            stance = str(action.payload.get("stance") or "selective").strip()
            if fid >= 0 and _safe_id(stance):
                native_cmd_payload = {"command_class": "CSetFleetGroundSupportStanceCommand", "fields": {"u32_0x1c": fid, "str_0x20": stance}}
        # Special projects, Leaders, Factions, Artifacts, Astral, Vassals
        elif action.kind == "research_special_project":
            proj = str(action.payload.get("project") or action.payload.get("project_id") or "").strip()
            if proj and _safe_event_id(proj):
                native_cmd_payload = {"command_class": "CResearchSpecialProjectCommand", "fields": {"u32_0x1c": target_id, "str_0x20": proj}}
        elif action.kind == "assign_leader":
            lid = _parse_int(action.payload.get("leader_id"), -1)
            tgt = _parse_int(action.payload.get("target_id") or action.payload.get("fleet_id") or action.planet_id, -1)
            if lid >= 0:
                native_cmd_payload = {"command_class": "CAssignLeaderCommand", "fields": {"u32_0x1c": target_id, "u32_0x20": lid, "u32_0x24": tgt}}
        elif action.kind == "add_leader_trait":
            lid = _parse_int(action.payload.get("leader_id"), -1)
            trait = str(action.payload.get("trait") or "").strip()
            if lid >= 0 and trait and _safe_id(trait):
                native_cmd_payload = {"command_class": "CAddTraitFromPoolCommand", "fields": {"u32_0x1c": lid, "str_0x20": trait}}
        elif action.kind == "faction_action":
            fid = _parse_int(action.payload.get("faction_id"), -1)
            op = str(action.payload.get("action") or "").strip()
            if fid >= 0 and op and _safe_id(op):
                native_cmd_payload = {"command_class": "CExecuteFactionActionCommand", "fields": {"u32_0x1c": fid, "str_0x20": op}}
        elif action.kind == "artifact_action":
            op = str(action.payload.get("action") or "").strip()
            if op and _safe_id(op):
                native_cmd_payload = {"command_class": "CArtifactActionCommand", "fields": {"u32_0x1c": target_id, "str_0x20": op}}
        elif action.kind == "astral_action":
            op = str(action.payload.get("action") or "").strip()
            if op and _safe_id(op):
                native_cmd_payload = {"command_class": "CActivateAstralActionCommand", "fields": {"u32_0x1c": target_id, "str_0x20": op}}
        elif action.kind == "create_vassal":
            sec_id = _parse_int(action.payload.get("sector_id") or action.planet_id, -1)
            if sec_id >= 0:
                native_cmd_payload = {"command_class": "CCreateVassalCommand", "fields": {"u32_0x1c": target_id, "u32_0x20": sec_id}}

        if native_cmd_payload is not None:
            resp = self.client.call("post_command", native_cmd_payload)
            res = resp.get("result") or {}
            ok = bool(resp.get("ok") and res.get("accepted"))
            detail = (
                f"native {res.get('command')} posted"
                if ok
                else str(resp.get("error") or res.get("reason") or "command rejected")
            )
            if ok:
                self.guard.record_action_spend(
                    action.empire_id, state.date, verdict.estimated_cost, verdict.estimated_monthly_delta
                )
                audit_entry["ok"] = True
                audit_entry["receipt_status"] = "accepted"
                audit_entry["detail"] = detail
                self._record_receipt(request_id, "accepted", detail, True)
                self.audit_log.append(audit_entry)
                return ActionResult(ok=True, action=action, detail=detail, turn=state.turn)
            # In player_legal_only mode, never fall back to console cheats for the player!
            if (
                action.payload.get("command_class")
                or not self.allow_console_fallback
                or (self.player_legal_only and is_player_target)
            ):
                audit_entry["ok"] = False
                audit_entry["receipt_status"] = "rejected"
                audit_entry["detail"] = detail
                self._record_receipt(request_id, "rejected", detail, False)
                self.audit_log.append(audit_entry)
                return ActionResult(ok=False, action=action, detail=detail, turn=state.turn)

        # 4. Strict player-legal guard: refuse console cheat effects for the player empire.
        if self.player_legal_only and is_player_target and action.kind != "console_command":
            msg = (
                f"已拦截作弊式控制台回退：操作 {action.kind!r} 尚未绑定纯玩家合法的原生 UI 指令，"
                "为保证与玩家操作完全一致，已拒绝直接通过控制台修改存档状态。"
            )
            audit_entry["ok"] = False
            audit_entry["receipt_status"] = "rejected"
            audit_entry["detail"] = msg
            self._record_receipt(request_id, "rejected", msg, False)
            self.audit_log.append(audit_entry)
            return ActionResult(ok=False, action=action, detail=msg, turn=state.turn)

        # 5. Atomic single-frame paused dispatch (AI empires or explicit non-legal mode)
        if not self.allow_console_fallback:
            audit_entry["ok"] = False
            audit_entry["detail"] = "console fallback disabled and no native command_class provided"
            self.audit_log.append(audit_entry)
            return ActionResult(ok=False, action=action, detail=audit_entry["detail"], turn=state.turn)

        effect = _build_effect_for_action(action)
        console_cmd: Optional[str] = None
        if effect is None and action.kind == "console_command":
            console_cmd = str(action.payload.get("command") or "").strip()
        elif effect is None and action.kind == "select_research":
            tech = str(action.payload.get("tech") or "").strip()
            if tech and _safe_id(tech):
                console_cmd = f"research_technology {tech}"
        elif effect is None and action.kind == "select_event_option":
            ev_id = str(action.payload.get("event_id") or "").strip()
            if ev_id and _safe_event_id(ev_id):
                console_cmd = f"event {ev_id}"

        if effect is None and not console_cmd:
            audit_entry["ok"] = False
            audit_entry["detail"] = f"unsupported action kind for live bridge: {action.kind!r}"
            self.audit_log.append(audit_entry)
            return ActionResult(ok=False, action=action, detail=audit_entry["detail"], turn=state.turn)

        rpc_params: Dict[str, Any] = {
            "country_id": target_id,
            "player_id": player_id,
        }
        if effect is not None:
            rpc_params["effect"] = effect
        else:
            rpc_params["command"] = console_cmd

        resp = self.client.call("exec_scoped_effect", rpc_params)
        res = resp.get("result") or {}
        ok = bool(resp.get("ok") and res.get("accepted"))
        detail = str(res.get("output") or resp.get("error") or ("ok" if ok else "failed"))
        if ok:
            self.guard.record_action_spend(
                action.empire_id, state.date, verdict.estimated_cost, verdict.estimated_monthly_delta
            )
        audit_entry["ok"] = ok
        audit_entry["detail"] = detail
        self.audit_log.append(audit_entry)
        return ActionResult(ok=ok, action=action, detail=detail, turn=state.turn)

    def advance_turn(self) -> None:
        if self._state is not None:
            self._state.turn += 1
