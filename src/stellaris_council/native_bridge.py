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

    def execute(self, action: Action) -> ActionResult:
        if not action.actor or not action.rationale:
            return ActionResult(
                ok=False,
                action=action,
                detail="Action rejected: actor and rationale are required",
                turn=action.turn,
            )

        state = self.observe()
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
        if not verdict.allowed:
            audit_entry["ok"] = False
            audit_entry["detail"] = f"[贸易/资源护栏拦截] {verdict.reason}"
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

        # 3. Native C*Command dispatch (player-legal engine commands with real IsValid()!)
        player_id = int(state.player_id) if (state.player_id and state.player_id.isdigit()) else 0
        target_id = int(action.empire_id) if action.empire_id.isdigit() else player_id
        is_player_target = (action.empire_id == state.player_id or target_id == player_id)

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
                audit_entry["detail"] = detail
                self.audit_log.append(audit_entry)
                return ActionResult(ok=True, action=action, detail=detail, turn=state.turn)
            # In player_legal_only mode, never fall back to console cheats for the player!
            if (
                action.payload.get("command_class")
                or not self.allow_console_fallback
                or (self.player_legal_only and is_player_target)
            ):
                audit_entry["ok"] = False
                audit_entry["detail"] = detail
                self.audit_log.append(audit_entry)
                return ActionResult(ok=False, action=action, detail=detail, turn=state.turn)

        # 4. Strict player-legal guard: refuse console cheat effects for the player empire.
        if self.player_legal_only and is_player_target and action.kind != "console_command":
            msg = (
                f"已拦截作弊式控制台回退：操作 {action.kind!r} 尚未绑定纯玩家合法的原生 UI 指令，"
                "为保证与玩家操作完全一致，已拒绝直接通过控制台修改存档状态。"
            )
            audit_entry["ok"] = False
            audit_entry["detail"] = msg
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
