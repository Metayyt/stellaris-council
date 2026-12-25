"""Zero-dependency interactive Daylight Chancellery Web Console for Stellaris Council.

Binds strictly to ``127.0.0.1`` (default port 8765). Enforces strict Fog-of-War
anti-cheat masking on all player-facing APIs and exposes:
  - Live process diagnostics & official Paradox Launcher (``--pdxlGameDir``) trigger
  - Galaxy hyperlane map & chokepoint explorer (unexplored systems strictly masked)
  - Monthly-tick trade-deal safety guard panel
  - Interactive Policies / Edicts / Research / Colony Governor controls
  - Visible POIs / local Clausewitz script viewer / live Stellaris Wiki search
  - Contacted AI empire intelligence (intel-tiered) & 1-click injection takeover
  - Conversational LLM Grand Council with Governing Doctrine (执政方针)
  - Live HTTP MCP JSON-RPC 2.0 endpoint at ``POST /mcp`` for external AI agents
"""

from __future__ import annotations

import json
import mimetypes
import socket
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

from .advisor import EmpireStrategist
from .economy_guard import EconomyAndTradeGuard
from .fog_of_war import apply_fog_of_war, has_fog_telemetry
from .galaxy import analyze_ai_empires
from .knowledge import LocalGameKnowledge, WikiSearcher
from .llm_client import (
    LLMClient,
    LLMConfig,
    PROVIDER_PRESETS,
    list_presets,
    load_llm_config,
    save_llm_config,
)
from .mcp_server import McpServer, StateStore
from .models import Action, PlanetDirective
from .native_bridge import NativeMacBridge
from .pdx_launcher import launch_paradox_launcher
from .playbooks import list_playbooks
from .process_inspector import inspect_live_processes
from . import projection as _projection
from .projection import (
    project_ai_empires,
    project_empire,
    project_map,
    project_schedule_and_agenda,
    project_system,
)

try:
    from . import attention as _attention
except Exception:  # pragma: no cover - optional during parallel edits
    _attention = None  # type: ignore[assignment]

UI_DIR = Path(__file__).resolve().parent / "ui"

CONSTRUCTION_KINDS = frozenset(
    {
        "queue_building",
        "queue_district",
        "build_amenity",
        "queue_zone",
        "clear_blocker",
        "enact_decision",
        "queue_ship",
        "queue_starbase_module",
        "queue_starbase_building",
        "upgrade_starbase",
        "remove_from_queue",
        "destroy_building",
        "destroy_district",
        "downgrade_building",
    }
)

CONSTRUCTION_TO_BUILDABLE_KIND = {
    "queue_building": "building",
    "queue_district": "district",
    "build_amenity": "building",
    "queue_zone": "zone",
    "clear_blocker": "blocker",
    "queue_ship": "ship",
    "queue_starbase_module": "starbase_module",
    "queue_starbase_building": "starbase_building",
    "upgrade_starbase": "starbase_upgrade",
}

GALCOM_KINDS = frozenset(
    {
        "galcom_join",
        "galcom_leave",
        "galcom_propose",
        "galcom_support",
        "galcom_oppose",
        "galcom_abstain",
        "galcom_withdraw",
        "galcom_veto",
        "galcom_freeze",
        "galcom_end_session",
        "galcom_borrow_weight",
    }
)

DIPLOMACY_KINDS = frozenset(
    {
        "diplo_propose",
        "diplo_respond",
        "diplo_vote",
        "create_vassal",
        "set_war_goal",
        "federation_action",
        "faction_action",
        "assign_leader",
        "add_leader_trait",
    }
)

FLEET_KINDS = frozenset(
    {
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
        "queue_ship",
        "upgrade_starbase",
        "queue_starbase_module",
        "queue_starbase_building",
        "research_special_project",
        "artifact_action",
        "astral_action",
    }
)


class ConsoleApp:
    """Shared state container for the HTTP server."""

    def __init__(
        self,
        bridge: NativeMacBridge,
        language: str = "simp_chinese",
        strict_fog: bool = True,
    ) -> None:
        self.bridge = bridge
        self.guard = bridge.guard
        self.strict_fog = strict_fog
        self.knowledge = LocalGameKnowledge(bridge.game_dir, language=language)
        self.wiki = WikiSearcher()
        self.strategist = EmpireStrategist(
            bridge=bridge,
            guard=self.guard,
            knowledge=self.knowledge,
            wiki=self.wiki,
        )
        self.mcp_store = StateStore(
            save_path=bridge.explicit_save,
            language=language,
            game_dir=bridge.game_dir,
            bridge=bridge,
        )
        self.mcp_server = McpServer(
            self.mcp_store,
            allow_control=True,
            strict_fog=strict_fog,
            strategist=self.strategist,
            knowledge=self.knowledge,
            guard=self.guard,
        )

    def _raw_state(self):
        fn = getattr(self.bridge, "observe_shared", None)
        return fn() if callable(fn) else self.bridge.observe()

    def _view_state(self):
        raw = self._raw_state()
        return apply_fog_of_war(raw, raw.player_id) if self.strict_fog else raw

    def _record_journal_snapshot(self, state=None) -> List[Dict[str, Any]]:
        journal = getattr(self.strategist, "journal", None)
        if journal is None or not hasattr(journal, "record_snapshot"):
            return []
        try:
            st = state if state is not None else self._view_state()
            deltas = journal.record_snapshot(st, empire_id=st.player_id)
            return list(deltas) if isinstance(deltas, list) else []
        except Exception:
            return []

    def _assess_event_risk(self, event_info: Dict[str, Any]) -> Dict[str, Any]:
        fn = getattr(self.knowledge, "assess_event_risk", None)
        if callable(fn):
            try:
                res = fn(event_info)
                if isinstance(res, dict):
                    return res
            except Exception:
                pass
        found = bool(event_info.get("found", False))
        blob = json.dumps(event_info, ensure_ascii=False).lower()
        high_kw = (
            "kill_leader",
            "declare_war",
            "destroy_colony",
            "set_country_type",
            "end_of_the_cycle",
            "delete_fleet",
            "remove_planet",
            "crisis",
        )
        flags = [kw for kw in high_kw if kw in blob]
        if not found:
            flags.append("unknown_or_modded_event")
        is_high = bool(flags)
        return {
            "risk_tier": "high" if is_high else "low",
            "flags": flags,
            "requires_approval": is_high,
            "summary": "High risk / unknown event requires manual confirmation" if is_high else "Standard event",
        }

    def api_status(self) -> Dict[str, Any]:
        raw = self._raw_state()
        state = apply_fog_of_war(raw, raw.player_id) if self.strict_fog else raw
        self._record_journal_snapshot(state)
        player = state.empires.get(state.player_id or "")
        raw_player = raw.empires.get(raw.player_id or "")
        return {
            "bridge": self.bridge.bridge_info(),
            "process": inspect_live_processes(self.bridge.client.sock_path),
            "fog_of_war": {
                "enabled": self.strict_fog,
                "active_on_save": has_fog_telemetry(raw_player),
            },
            "date": state.date,
            "tick": state.tick,
            "game_version": state.game_version,
            "paused": state.paused,
            "speed": state.speed,
            "player_id": state.player_id,
            "player_name": player.name if player else None,
            "save_path": str(self.bridge._loaded_save) if self.bridge._loaded_save else None,
            "empire_count": len(state.empires),
            "system_count": len(state.systems),
            "trade_deal_count": len(state.trade_deals),
            "llm": load_llm_config().public_dict(),
            "ui_lang": self.strategist.ui_language,
            "chat_mode": getattr(self.strategist, "chat_mode", "auto"),
            "session_mode": self.strategist.effective_session_mode(self.bridge.bridge_info()),
            "enabled_playbooks_count": len(self.strategist.playbooks_enabled),
            "pending_evolutions_count": sum(
                1 for p in self.strategist.evolution.proposals.values() if p.status == "pending_approval"
            ),
            "doctrine": self.strategist.doctrine.as_dict(),
            "pending_actions": [p.as_dict() for p in self.strategist.pending_actions.values()],
            "audit_count": len(self.bridge.audit_log),
        }

    def api_attention(self, empire_id: Optional[str] = None) -> Dict[str, Any]:
        state = self._view_state()
        eid = empire_id or state.player_id
        fn = getattr(_attention, "build_attention_snapshot", None) if _attention is not None else None
        if callable(fn):
            return fn(
                state,
                self.bridge,
                knowledge=self.knowledge,
                guard=self.guard,
                empire_id=eid,
            )
        active = self.api_active_events()
        alerts: List[Dict[str, Any]] = []
        try:
            safety = self.guard.report(state, eid)
            for idx, al in enumerate(safety.get("alerts") or []):
                alerts.append(
                    {
                        "id": f"trade_{idx}",
                        "severity": "high" if al.get("severity") == "danger" else "medium",
                        "kind": "trade_safety",
                        "title": "Trade Deal Risk",
                        "detail": str(al.get("message") or ""),
                        "link": {"tool": "get_trade_safety", "tab": "economy", "args": {}},
                    }
                )
        except Exception:
            pass
        for ev in active.get("events") or []:
            risk = ev.get("risk") or {}
            alerts.append(
                {
                    "id": f"evt_{ev.get('window_id')}",
                    "severity": "high" if risk.get("risk_tier") == "high" else "medium",
                    "kind": "live_event",
                    "title": str(ev.get("title") or ev.get("event_key") or "Live Event"),
                    "detail": str(risk.get("summary") or ev.get("description") or "")[:140],
                    "link": {"tool": "get_active_events", "tab": "events", "args": {"window_id": ev.get("window_id")}},
                }
            )
        return {
            "date": state.date,
            "paused": state.paused,
            "speed": state.speed,
            "pause_reason": None,
            "open_event_count": len(active.get("events") or []),
            "pending_events": active.get("events") or [],
            "alerts": alerts,
            "summary": f"{len(active.get('events') or [])} events, {len(alerts)} alerts",
            "counts": {
                "events": len(active.get("events") or []),
                "alerts": len(alerts),
                "high": sum(1 for a in alerts if a.get("severity") == "high"),
            },
        }

    def api_active_events(self) -> Dict[str, Any]:
        fn = getattr(self.bridge, "get_active_events", None)
        if not callable(fn):
            return {
                "supported": False,
                "events": [],
                "count": 0,
                "diagnostic": "bridge.get_active_events not available",
            }
        try:
            raw = fn()
        except Exception as exc:
            return {"supported": False, "events": [], "count": 0, "diagnostic": str(exc)}
        if not isinstance(raw, dict):
            return {"supported": False, "events": [], "count": 0, "diagnostic": "invalid response"}
        enriched: List[Dict[str, Any]] = []
        for ev in raw.get("events") or []:
            item = dict(ev) if isinstance(ev, dict) else {}
            ekey = str(item.get("event_key") or "").strip()
            info: Dict[str, Any] = {"found": False, "id": ekey}
            if ekey:
                try:
                    info = self.knowledge.lookup_event(ekey)
                except Exception:
                    info = {"found": False, "id": ekey}
            else:
                # Non-keyed live windows (e.g. modded/anomaly) still carry title/desc
                info = {
                    "found": bool(item.get("kind") in ("start_screen", "anomaly", "first_contact")),
                    "id": ekey or str(item.get("kind") or "unknown"),
                    "title": item.get("title") or "",
                    "description": item.get("description") or "",
                    "options": item.get("options") or [],
                }
            item["knowledge"] = {
                "found": bool(info.get("found")),
                "file": info.get("file"),
                "title": info.get("title"),
            }
            item["risk"] = self._assess_event_risk(info)
            enriched.append(item)
        return {
            "supported": bool(raw.get("supported", True)),
            "events": enriched,
            "count": len(enriched),
            "diagnostic": raw.get("diagnostic") or "",
        }

    def api_select_event(self, body: Dict[str, Any]) -> Dict[str, Any]:
        window_id = body.get("window_id")
        option_index = body.get("option_index")
        if window_id is None or option_index is None:
            return {"ok": False, "error": "window_id and option_index are required"}
        win_id_str = str(window_id)
        try:
            opt_idx = int(option_index)
        except Exception:
            return {"ok": False, "error": "option_index must be an integer"}
        force_override = bool(body.get("force_override", False))

        active = self.api_active_events()
        target_ev = next((e for e in active.get("events") or [] if str(e.get("window_id")) == win_id_str), None)
        risk = (target_ev or {}).get("risk") or self._assess_event_risk({"found": False})
        is_high_risk = risk.get("risk_tier") == "high" or bool(risk.get("requires_approval"))

        if is_high_risk and not force_override:
            state = self._view_state()
            try:
                self.bridge.execute(
                    Action(
                        turn=state.turn,
                        empire_id=str(state.player_id or "0"),
                        kind="set_paused",
                        payload={"paused": True},
                        rationale="Pause before high-risk event choice",
                        actor="web_ui_safety",
                    )
                )
            except Exception:
                pass
            ev_title = str((target_ev or {}).get("title") or (target_ev or {}).get("event_key") or win_id_str)
            act = Action(
                turn=state.turn,
                empire_id=str(state.player_id or "0"),
                kind="select_event_option",
                payload={"window_id": win_id_str, "option_index": opt_idx},
                rationale=str(body.get("rationale") or risk.get("summary") or "High-risk event requires confirmation"),
                actor="human_ui",
            )
            out = self.strategist.submit_action(
                act,
                summary=str(body.get("summary") or f"高风险事件选择: {ev_title} -> 选项 {opt_idx + 1}"),
                source="ui",
                force_execute=False,
            )
            return {
                "ok": False,
                "status": "pending_approval",
                "requires_confirmation": True,
                "risk": risk,
                "pending_id": out.get("pending_id"),
                "detail": out.get("detail") or risk.get("summary") or "High-risk event queued for confirmation",
            }

        rpc = getattr(self.bridge, "select_event_option", None)
        if callable(rpc) and force_override:
            res = rpc(win_id_str, opt_idx)
            if isinstance(res, dict):
                return {"ok": bool(res.get("accepted", res.get("ok", False))), **res, "risk": risk}
        state = self._view_state()
        act = Action(
            turn=state.turn,
            empire_id=str(state.player_id or "0"),
            kind="select_event_option",
            payload={"window_id": win_id_str, "option_index": opt_idx},
            rationale=str(body.get("rationale") or "UI event option selection"),
            actor="human_ui",
        )
        out = self.strategist.submit_action(
            act,
            summary=str(body.get("summary") or f"事件窗口 {win_id_str} -> 选项 {opt_idx + 1}"),
            source="ui",
            force_execute=True,
        )
        return {**out, "ok": out.get("status") in ("executed", "ok", "accepted") or bool(out.get("ok")), "risk": risk}

    def api_run_until(self, body: Dict[str, Any]) -> Dict[str, Any]:
        fn = getattr(_attention, "run_until", None) if _attention is not None else None
        if not callable(fn):
            return {
                "ok": False,
                "stopped_reason": "unavailable",
                "error": "attention.run_until is not available yet",
            }
        days = int(body["days"]) if body.get("days") not in (None, "") else None
        until_date = str(body["until_date"]).strip() if body.get("until_date") else None
        speed = int(body["speed"]) if body.get("speed") not in (None, "") else None
        max_seconds = float(body.get("max_seconds") or 30.0)
        res = fn(
            self.bridge,
            knowledge=self.knowledge,
            guard=self.guard,
            days=days,
            until_date=until_date,
            speed=speed,
            max_seconds=max_seconds,
        )
        self._record_journal_snapshot()
        return {"ok": True, **res} if isinstance(res, dict) else {"ok": False, "error": "invalid run_until result"}

    def api_deltas(self, campaign_id: Optional[str] = None, limit: int = 30) -> Dict[str, Any]:
        journal = getattr(self.strategist, "journal", None)
        if journal is None or not hasattr(journal, "recent_deltas"):
            return {"supported": False, "deltas": [], "diagnostic": "CampaignJournal not available"}
        try:
            deltas = journal.recent_deltas(campaign_id=campaign_id, limit=max(1, min(100, limit)))
            return {"supported": True, "deltas": list(deltas or [])}
        except Exception as exc:
            return {"supported": False, "deltas": [], "diagnostic": str(exc)}

    def api_galactic_community(self, empire_id: Optional[str] = None) -> Dict[str, Any]:
        state = self._view_state()
        fn = getattr(_projection, "project_galactic_community", None)
        if not callable(fn):
            return {
                "supported": False,
                "diagnostic": "projection.project_galactic_community not available",
                "formed": False,
                "player_is_member": False,
                "members": [],
                "resolutions": [],
            }
        res = fn(state, empire_id or state.player_id, knowledge=self.knowledge)
        return {"supported": True, **res} if isinstance(res, dict) else {"supported": False, "diagnostic": "invalid response"}

    def api_diplomacy(self, empire_id: Optional[str] = None) -> Dict[str, Any]:
        state = self._view_state()
        fn = getattr(_projection, "project_diplomacy_and_federations", None)
        if not callable(fn):
            return {
                "supported": False,
                "diagnostic": "projection.project_diplomacy_and_federations not available",
                "incoming_actions": [],
                "federations": [],
                "agreements": [],
                "treaties": [],
            }
        res = fn(state, empire_id or state.player_id, knowledge=self.knowledge)
        return {"supported": True, **res} if isinstance(res, dict) else {"supported": False, "diagnostic": "invalid response"}

    def api_fleets_wars(self, empire_id: Optional[str] = None) -> Dict[str, Any]:
        state = self._view_state()
        fn = getattr(_projection, "project_fleets_and_wars", None)
        if not callable(fn):
            return {
                "supported": False,
                "diagnostic": "projection.project_fleets_and_wars not available",
                "fleets": [],
                "templates": [],
                "starbases": [],
                "wars": [],
                "claims": [],
            }
        res = fn(state, empire_id or state.player_id, knowledge=self.knowledge)
        return {"supported": True, **res} if isinstance(res, dict) else {"supported": False, "diagnostic": "invalid response"}

    def api_structured_action(
        self,
        body: Dict[str, Any],
        allowed_kinds: frozenset[str],
        category: str,
    ) -> Dict[str, Any]:
        kind = str(body.get("kind") or "").strip()
        if kind not in allowed_kinds:
            return {
                "ok": False,
                "error": f"unsupported {category} kind '{kind}'",
                "allowed_kinds": sorted(allowed_kinds),
            }
        state = self._view_state()
        eid = str(body.get("empire_id") or state.player_id or "0")
        payload = dict(body.get("payload") or {})
        dry_run = bool(body.get("dry_run", False))

        if dry_run:
            bkind = CONSTRUCTION_TO_BUILDABLE_KIND.get(kind)
            qb_fn = getattr(self.bridge, "queue_buildable", None)
            if bkind and callable(qb_fn):
                key = str(payload.get("key") or payload.get("building") or payload.get("district") or payload.get("zone") or payload.get("blocker") or "")
                res = qb_fn(
                    kind=bkind,
                    key=key,
                    country_id=payload.get("country_id") or eid,
                    planet_id=body.get("planet_id") or payload.get("planet_id"),
                    colony_id=payload.get("colony_id"),
                    queue_id=payload.get("queue_id"),
                    zone_id=payload.get("zone_id"),
                    design_id=payload.get("design_id"),
                    deposit_id=payload.get("deposit_id"),
                    dry_run=True,
                )
                if isinstance(res, dict):
                    return {"ok": bool(res.get("valid", res.get("ok", False))), "dry_run": True, **res}
            dr_fn = getattr(self.bridge, "dry_run_command", None)
            if callable(dr_fn) and payload.get("command_class"):
                res = dr_fn(str(payload["command_class"]), dict(payload.get("fields") or {}))
                if isinstance(res, dict):
                    return {"ok": bool(res.get("valid", False)), "dry_run": True, **res}
            return {
                "ok": True,
                "dry_run": True,
                "valid": False,
                "reason": "Dry-run RPC not connected or unsupported for this action; submit live to execute via strategist/bridge.",
                "kind": kind,
            }

        act = Action(
            turn=state.turn,
            empire_id=eid,
            kind=kind,
            planet_id=str(body["planet_id"]) if body.get("planet_id") else None,
            payload=payload,
            rationale=str(body.get("rationale") or f"UI {category} action: {kind}"),
            actor="human_ui",
        )
        out = self.strategist.submit_action(
            act,
            summary=str(body.get("summary") or f"{kind} ({eid})"),
            source="ui",
            force_execute=bool(body.get("force_execute", False)),
        )
        ok = out.get("status") in ("executed", "ok", "accepted") or bool(out.get("ok"))
        return {"ok": ok, **out}

    def api_process(self, force: bool = False) -> Dict[str, Any]:
        return inspect_live_processes(self.bridge.client.sock_path, force=force)

    def api_schedule(self, empire_id: Optional[str] = None) -> Dict[str, Any]:
        state = self._view_state()
        return project_schedule_and_agenda(
            state,
            empire_id or state.player_id,
            knowledge=self.knowledge,
            pending_actions=[p.as_dict() for p in self.strategist.pending_actions.values()],
            bridge_info=self.bridge.bridge_info(),
        )

    def api_map(self) -> Dict[str, Any]:
        return project_map(self._view_state(), strict_fog=self.strict_fog)

    def api_system(self, sys_id: str) -> Dict[str, Any]:
        return project_system(self._view_state(), sys_id)

    def api_empire(self, empire_id: Optional[str] = None) -> Dict[str, Any]:
        return project_empire(
            self._view_state(),
            empire_id,
            knowledge=self.knowledge,
            audit_log=self.bridge.audit_log,
        )

    def api_ai_empires(self) -> Dict[str, Any]:
        raw = self._raw_state()
        return {
            "player_id": raw.player_id,
            "fog_of_war": self.strict_fog,
            "managed_ai_empires": dict(self.strategist.doctrine.managed_ai_empires),
            "empires": project_ai_empires(raw, strict_fog=self.strict_fog),
        }

    def api_safety(self, empire_id: Optional[str] = None) -> Dict[str, Any]:
        state = self._view_state()
        return self.guard.report(state, empire_id or state.player_id)

    def api_knowledge(self, kind: str, query: str) -> Dict[str, Any]:
        if kind == "event":
            return self.knowledge.lookup_event(query)
        if kind == "wiki":
            res = self.wiki.search(query, limit=5)
            if res.get("ok") and res.get("results"):
                ext = self.wiki.fetch_extract(res["results"][0]["title"], max_chars=1800)
                if ext.get("ok"):
                    res["top_extract"] = ext["extract"]
            return res
        return self.knowledge.search_local(query)


def create_server(
    app: ConsoleApp,
    host: str = "127.0.0.1",
    port: int = 8765,
) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, data: Any, status: int = 200) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> Dict[str, Any]:
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0:
                return {}
            raw = self.rfile.read(length)
            return json.loads(raw.decode("utf-8"))

        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            qs = urllib.parse.parse_qs(parsed.query)

            try:
                if path == "/api/status":
                    self._send_json(app.api_status())
                elif path == "/api/process":
                    force = (qs.get("force") or ["0"])[0] in ("1", "true", "yes")
                    self._send_json(app.api_process(force=force))
                elif path == "/api/schedule":
                    eid = (qs.get("empire_id") or [None])[0]
                    self._send_json(app.api_schedule(eid))
                elif path == "/api/config/llm/presets":
                    self._send_json(
                        {
                            "presets": list_presets(),
                            "current": load_llm_config().public_dict(),
                        }
                    )
                elif path == "/api/playbooks":
                    self._send_json(list_playbooks(app.strategist.playbooks_enabled))
                elif path == "/api/config/language":
                    self._send_json({"ui_lang": app.strategist.ui_language, "supported": ["zh-CN", "en-US"]})
                elif path == "/api/evolve/proposals":
                    self._send_json({"proposals": app.strategist.evolution.list_proposals()})
                elif path == "/api/map":
                    self._send_json(app.api_map())
                elif path == "/api/system":
                    self._send_json(app.api_system((qs.get("id") or [""])[0]))
                elif path == "/api/empire":
                    eid = (qs.get("id") or [None])[0]
                    self._send_json(app.api_empire(eid))
                elif path == "/api/ai_empires":
                    self._send_json(app.api_ai_empires())
                elif path == "/api/safety":
                    eid = (qs.get("empire_id") or [None])[0]
                    self._send_json(app.api_safety(eid))
                elif path == "/api/briefing":
                    from .briefing import build_strategic_briefing

                    eid = (qs.get("empire_id") or [None])[0]
                    raw_s = app._raw_state()
                    masked_s = apply_fog_of_war(raw_s, raw_s.player_id) if app.strict_fog else raw_s
                    bi = app.bridge.bridge_info()
                    self._send_json(
                        build_strategic_briefing(
                            raw_s,
                            masked_s,
                            eid,
                            knowledge=app.knowledge,
                            guard=app.guard,
                            bridge_info=bi,
                            journal=app.strategist.journal,
                            lang=app.strategist.ui_language,
                            session_mode=app.strategist.effective_session_mode(bi),
                        )
                    )
                elif path == "/api/attention":
                    eid = (qs.get("empire_id") or [None])[0]
                    self._send_json(app.api_attention(eid))
                elif path == "/api/events/active":
                    self._send_json(app.api_active_events())
                elif path == "/api/deltas":
                    cid = (qs.get("campaign_id") or [None])[0]
                    lim = int((qs.get("limit") or ["30"])[0])
                    self._send_json(app.api_deltas(campaign_id=cid, limit=lim))
                elif path == "/api/galactic_community":
                    eid = (qs.get("empire_id") or [None])[0]
                    self._send_json(app.api_galactic_community(eid))
                elif path == "/api/diplomacy":
                    eid = (qs.get("empire_id") or [None])[0]
                    self._send_json(app.api_diplomacy(eid))
                elif path == "/api/fleets_wars":
                    eid = (qs.get("empire_id") or [None])[0]
                    self._send_json(app.api_fleets_wars(eid))
                elif path == "/api/knowledge":
                    kind = (qs.get("kind") or ["local"])[0]
                    q = (qs.get("query") or [""])[0]
                    self._send_json(app.api_knowledge(kind, q))
                elif path in ("/", "/index.html"):
                    self._serve_static("index.html")
                elif path in ("/styles.css", "/app.js", "/i18n.js", "/markdown.js"):
                    self._serve_static(path.lstrip("/"))
                else:
                    self._send_json({"error": "not found"}, status=404)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)

        def do_POST(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            path = parsed.path
            try:
                body = self._read_json()
                if path in ("/mcp", "/api/mcp"):
                    resp = app.mcp_server.handle(body)
                    if resp is None:
                        self.send_response(202)
                        self.end_headers()
                    else:
                        self._send_json(resp)
                    return

                if path == "/api/launcher/open":
                    res = launch_paradox_launcher(
                        with_mt=bool(body.get("with_mt", True)),
                        dry_run=bool(body.get("dry_run", False)),
                    )
                    self._send_json(res)
                    return

                if path == "/api/sync":
                    sync_res = app.bridge.sync_live_snapshot()
                    app._record_journal_snapshot()
                    self._send_json(sync_res)
                    return

                if path == "/api/events/select":
                    self._send_json(app.api_select_event(body))
                    return

                if path == "/api/clock/run_until":
                    self._send_json(app.api_run_until(body))
                    return

                if path == "/api/construction/queue":
                    self._send_json(app.api_structured_action(body, CONSTRUCTION_KINDS, "construction"))
                    return

                if path == "/api/galcom/action":
                    self._send_json(app.api_structured_action(body, GALCOM_KINDS, "galcom"))
                    return

                if path == "/api/diplomacy/action":
                    self._send_json(app.api_structured_action(body, DIPLOMACY_KINDS, "diplomacy"))
                    return

                if path == "/api/fleet/action":
                    self._send_json(app.api_structured_action(body, FLEET_KINDS, "fleet"))
                    return

                if path == "/api/clock":
                    op = str(body.get("action") or "")
                    if op == "sync":
                        sync_res = app.bridge.sync_live_snapshot()
                        app._record_journal_snapshot()
                        self._send_json(sync_res)
                    elif op in ("pause", "resume"):
                        act = Action(
                            turn=0,
                            empire_id=str(app.bridge.observe().player_id or "0"),
                            kind="set_paused",
                            payload={"paused": op == "pause"},
                            rationale=f"UI clock {op}",
                            actor="human_ui",
                        )
                        res = app.bridge.execute(act)
                        self._send_json({"ok": res.ok, "detail": res.detail})
                    elif op == "speed":
                        speed = max(0, min(4, int(body.get("speed", 2))))
                        act = Action(
                            turn=0,
                            empire_id=str(app.bridge.observe().player_id or "0"),
                            kind="set_speed",
                            payload={"speed": speed},
                            rationale=f"UI clock speed={speed}",
                            actor="human_ui",
                        )
                        res = app.bridge.execute(act)
                        self._send_json({"ok": res.ok, "detail": res.detail, "speed": speed})
                    else:
                        self._send_json({"ok": False, "error": f"unknown clock action {op}"}, status=400)

                elif path == "/api/doctrine":
                    doc = app.strategist.doctrine
                    if "doctrine_text" in body:
                        doc.doctrine_text = str(body["doctrine_text"])
                    if body.get("execution_mode") in ("advise", "semi_auto", "full_auto"):
                        doc.execution_mode = str(body["execution_mode"])
                    if isinstance(body.get("managed_ai_empires"), dict):
                        doc.managed_ai_empires = {
                            str(k): str(v) for k, v in body["managed_ai_empires"].items()
                        }
                    app.strategist.persist_prefs()
                    self._send_json({"ok": True, "doctrine": doc.as_dict()})

                elif path == "/api/playbooks":
                    if isinstance(body.get("enabled_ids"), list):
                        app.strategist.playbooks_enabled = [str(x) for x in body["enabled_ids"]]
                        app.strategist.persist_prefs()
                    self._send_json({"ok": True, **list_playbooks(app.strategist.playbooks_enabled)})

                elif path == "/api/config/language":
                    lang = str(body.get("ui_lang") or "zh-CN")
                    if lang not in ("zh-CN", "en-US"):
                        lang = "zh-CN"
                    app.strategist.ui_language = lang
                    app.strategist.persist_prefs()
                    game_lang = "english" if lang == "en-US" else "simp_chinese"
                    app.knowledge.set_language(game_lang)
                    if hasattr(app.bridge, "set_language"):
                        app.bridge.set_language(game_lang)
                    self._send_json({"ok": True, "ui_lang": lang, "game_language": game_lang})

                elif path == "/api/evolve/approve":
                    pid = str(body.get("id") or "")
                    self._send_json(app.strategist.evolution.approve(pid))

                elif path == "/api/evolve/reject":
                    pid = str(body.get("id") or "")
                    self._send_json(app.strategist.evolution.reject(pid))

                elif path == "/api/evolve/rollback":
                    pid = str(body.get("id") or "")
                    self._send_json(app.strategist.evolution.rollback(pid))

                elif path == "/api/chat/mode":
                    cm = str(body.get("chat_mode") or "auto").strip()
                    if cm not in ("auto", "discuss", "command"):
                        cm = "auto"
                    app.strategist.chat_mode = cm
                    app.strategist.persist_prefs()
                    eff = app.strategist.effective_session_mode(app.bridge.bridge_info())
                    self._send_json({"ok": True, "chat_mode": cm, "session_mode": eff})

                elif path == "/api/chat/clear":
                    app.strategist.clear_chat_history()
                    self._send_json({"ok": True})

                elif path == "/api/chat/stream":
                    regenerate = bool(body.get("regenerate", False))
                    msg = str(body.get("message") or "").strip()
                    if not regenerate and not msg:
                        self._send_json({"error": "empty message"}, status=400)
                        return
                    target = body.get("target_empire_id")
                    ui_ctx = body.get("ui_context")
                    raw_trunc = body.get("truncate_to_user_turn")
                    truncate_idx: Optional[int] = None
                    if raw_trunc is not None and raw_trunc != "":
                        try:
                            truncate_idx = max(0, int(raw_trunc))
                        except (TypeError, ValueError):
                            truncate_idx = None

                    try:
                        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                    except OSError:
                        pass

                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                    self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                    self.send_header("X-Accel-Buffering", "no")
                    self.send_header("Connection", "close")
                    self.end_headers()
                    try:
                        self.wfile.write(b": connected\n\n")
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        return

                    gen = app.strategist.chat_and_act_stream(
                        msg,
                        target_empire_id=str(target) if target else None,
                        ui_context=ui_ctx if isinstance(ui_ctx, dict) else None,
                        regenerate=regenerate,
                        truncate_to_user_turn=truncate_idx,
                        raise_on_error=False,
                    )
                    try:
                        for ev in gen:
                            ev_name = str(ev.get("type") or "message")
                            self._send_sse_event(ev_name, ev)
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                    except Exception as exc:
                        try:
                            self._send_sse_event("error", {"type": "error", "error": str(exc), "hint": ""})
                        except (BrokenPipeError, ConnectionResetError, OSError):
                            pass
                    finally:
                        gen.close()
                    return

                elif path == "/api/chat":
                    msg = str(body.get("message") or "").strip()
                    if not msg:
                        self._send_json({"error": "empty message"}, status=400)
                        return
                    target = body.get("target_empire_id")
                    ui_ctx = body.get("ui_context")
                    self._send_json(
                        app.strategist.chat_and_act(
                            msg,
                            target_empire_id=str(target) if target else None,
                            ui_context=ui_ctx if isinstance(ui_ctx, dict) else None,
                        )
                    )

                elif path == "/api/action/direct":
                    state = app.bridge.observe()
                    eid = str(body.get("empire_id") or state.player_id or "0")
                    kind = str(body.get("kind") or "")
                    payload = dict(body.get("payload") or {})
                    if kind == "planet_directive":
                        pid = str(body.get("planet_id") or "")
                        emp = state.empires.get(eid)
                        if not emp or pid not in emp.planets:
                            self._send_json({"ok": False, "error": f"unknown planet {pid}"}, status=400)
                            return
                        directive = PlanetDirective(
                            empire_id=eid,
                            planet_id=pid,
                            designation=str(payload.get("designation") or "research_world"),
                            rationale=str(body.get("rationale") or "UI colony directive"),
                        )
                        outs = []
                        for act in app.strategist.governor.decide(state.turn, emp.planets[pid], directive):
                            act.actor = "ui_governor"
                            outs.append(app.strategist.submit_action(act, summary=f"{emp.planets[pid].name}: {act.kind}", source="ui"))
                        self._send_json({"ok": True, "outcomes": outs})
                        return

                    act = Action(
                        turn=state.turn,
                        empire_id=eid,
                        kind=kind,
                        planet_id=str(body["planet_id"]) if body.get("planet_id") else None,
                        payload=payload,
                        rationale=str(body.get("rationale") or "UI direct action"),
                        actor="human_ui",
                    )
                    out = app.strategist.submit_action(
                        act,
                        summary=str(body.get("summary") or f"{kind} ({eid})"),
                        source="ui",
                        force_execute=bool(body.get("force_execute", False)),
                    )
                    self._send_json(out)

                elif path == "/api/action/approve":
                    pid = str(body.get("id") or "")
                    override = bool(body.get("force_override", False))
                    self._send_json(app.strategist.approve_pending(pid, force_override=override))

                elif path == "/api/action/reject":
                    pid = str(body.get("id") or "")
                    self._send_json(app.strategist.reject_pending(pid))

                elif path == "/api/config/llm":
                    cur = load_llm_config()
                    preset = str(body.get("preset") or cur.preset or "custom")
                    pmeta = PROVIDER_PRESETS.get(preset) or {}
                    provider = str(body.get("provider") or pmeta.get("provider") or cur.provider)
                    base_url = str(body.get("base_url") if body.get("base_url") is not None else (pmeta.get("base_url") or cur.base_url)).strip()
                    model = str(body.get("model") if body.get("model") is not None else (pmeta.get("default_model") or cur.model)).strip()
                    raw_key = str(body.get("api_key") or "").strip()
                    saved_keys = dict(cur.saved_keys or {})
                    if raw_key:
                        api_key = raw_key
                        saved_keys[preset] = raw_key
                    else:
                        api_key = saved_keys.get(preset) or (cur.api_key if preset == cur.preset else "")
                    new_cfg = LLMConfig(
                        provider=provider,
                        base_url=base_url,
                        api_key=api_key,
                        model=model,
                        preset=preset,
                        saved_keys=saved_keys,
                    )
                    save_llm_config(new_cfg)
                    resp: Dict[str, Any] = {"ok": True, "llm": new_cfg.public_dict()}
                    if body.get("test"):
                        resp["test_result"] = LLMClient(new_cfg).test_connection()
                    self._send_json(resp)

                elif path == "/api/config/llm/test":
                    cur = load_llm_config()
                    preset = str(body.get("preset") or cur.preset or "custom")
                    pmeta = PROVIDER_PRESETS.get(preset) or {}
                    provider = str(body.get("provider") or pmeta.get("provider") or cur.provider)
                    base_url = str(body.get("base_url") or pmeta.get("base_url") or cur.base_url).strip()
                    model = str(body.get("model") or pmeta.get("default_model") or cur.model).strip()
                    raw_key = str(body.get("api_key") or "").strip()
                    api_key = raw_key or (cur.saved_keys or {}).get(preset) or (cur.api_key if preset == cur.preset else "")
                    test_cfg = LLMConfig(
                        provider=provider,
                        base_url=base_url,
                        api_key=api_key,
                        model=model,
                        preset=preset,
                    )
                    self._send_json(LLMClient(test_cfg).test_connection())

                elif path == "/api/config/llm/models":
                    cur = load_llm_config()
                    preset = str(body.get("preset") or cur.preset or "custom")
                    pmeta = PROVIDER_PRESETS.get(preset) or {}
                    provider = str(body.get("provider") or pmeta.get("provider") or cur.provider)
                    base_url = str(body.get("base_url") or pmeta.get("base_url") or cur.base_url).strip()
                    model = str(body.get("model") or pmeta.get("default_model") or cur.model).strip()
                    raw_key = str(body.get("api_key") or "").strip()
                    api_key = raw_key or (cur.saved_keys or {}).get(preset) or (cur.api_key if preset == cur.preset else "")
                    q_cfg = LLMConfig(
                        provider=provider,
                        base_url=base_url,
                        api_key=api_key,
                        model=model,
                        preset=preset,
                    )
                    self._send_json(LLMClient(q_cfg).list_models())

                else:
                    self._send_json({"error": "not found"}, status=404)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)

        def _send_sse_event(self, event_name: str, payload: Dict[str, Any]) -> None:
            data = json.dumps(payload, ensure_ascii=False)
            frame = f"event: {event_name}\ndata: {data}\n\n".encode("utf-8")
            self.wfile.write(frame)
            self.wfile.flush()

        def _serve_static(self, filename: str) -> None:
            fpath = UI_DIR / filename
            if not fpath.is_file():
                self._send_json({"error": "ui asset missing"}, status=404)
                return
            data = fpath.read_bytes()
            ctype, _ = mimetypes.guess_type(str(fpath))
            self.send_response(200)
            self.send_header("Content-Type", f"{ctype or 'application/octet-stream'}; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

    return ThreadingHTTPServer((host, port), Handler)


def run_ui(
    host: str = "127.0.0.1",
    port: int = 8765,
    save_path: Optional[Path] = None,
    sock_path: Optional[Path] = None,
    language: str = "simp_chinese",
    open_browser: bool = False,
    strict_fog: bool = True,
) -> int:
    bridge = NativeMacBridge(sock_path=sock_path, save_path=save_path, language=language)
    app = ConsoleApp(bridge=bridge, language=language, strict_fog=strict_fog)
    server = create_server(app, host=host, port=port)
    url = f"http://{host}:{port}"
    print(f"Stellaris Council Web Console running at {url}")
    print(f"HTTP MCP endpoint: {url}/mcp (Fog-of-War={'ON' if strict_fog else 'OFF'})")
    print(f"Bridge socket: {bridge.client.sock_path}")
    print("Press Ctrl+C to stop.")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        server.server_close()
    return 0
