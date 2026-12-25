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
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional

from .advisor import EmpireStrategist
from .economy_guard import EconomyAndTradeGuard
from .fog_of_war import apply_fog_of_war, has_fog_telemetry
from .galaxy import analyze_ai_empires, galaxy_summary
from .knowledge import LocalGameKnowledge, WikiSearcher
from .llm_client import LLMConfig, load_llm_config, save_llm_config
from .mcp_server import McpServer, StateStore
from .models import Action, PlanetDirective
from .native_bridge import NativeMacBridge
from .pdx_launcher import launch_paradox_launcher
from .process_inspector import inspect_live_processes

UI_DIR = Path(__file__).resolve().parent / "ui"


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

    def _view_state(self):
        raw = self.bridge.observe()
        return apply_fog_of_war(raw, raw.player_id) if self.strict_fog else raw

    def api_status(self) -> Dict[str, Any]:
        raw = self.bridge.observe()
        state = apply_fog_of_war(raw, raw.player_id) if self.strict_fog else raw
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
            "doctrine": self.strategist.doctrine.as_dict(),
            "pending_actions": [p.as_dict() for p in self.strategist.pending_actions.values()],
            "audit_count": len(self.bridge.audit_log),
        }

    def api_process(self) -> Dict[str, Any]:
        return inspect_live_processes(self.bridge.client.sock_path)

    def api_map(self) -> Dict[str, Any]:
        state = self._view_state()
        systems_out: List[Dict[str, Any]] = []
        edges_seen = set()
        edges: List[List[str]] = []
        owner_names: Dict[str, str] = {}
        for sid, s in state.systems.items():
            if s.owner_id and s.owner_id in state.empires:
                owner_names[s.owner_id] = state.empires[s.owner_id].name
            systems_out.append(
                {
                    "id": s.id,
                    "name": s.name,
                    "x": round(s.x, 2),
                    "y": round(s.y, 2),
                    "visibility": s.visibility,
                    "star_class": s.star_class,
                    "owner_id": s.owner_id,
                    "is_chokepoint": s.is_chokepoint,
                    "border_neighbors": list(s.border_neighbors),
                    "bypasses": len(s.bypasses),
                    "planets": len(s.planet_ids),
                    "fleets": len(s.fleet_ids),
                }
            )
            for nb in s.hyperlanes:
                pair = (sid, nb) if sid < nb else (nb, sid)
                if pair not in edges_seen and nb in state.systems:
                    edges_seen.add(pair)
                    edges.append([pair[0], pair[1]])

        return {
            "player_id": state.player_id,
            "fog_of_war": self.strict_fog,
            "summary": galaxy_summary(state, state.player_id),
            "owners": owner_names,
            "systems": systems_out,
            "edges": edges,
        }

    def api_system(self, sys_id: str) -> Dict[str, Any]:
        state = self._view_state()
        sys = state.systems.get(sys_id)
        if sys is None:
            return {"error": "该星系尚未探索或不在当前情报范围内（战争迷雾已屏蔽）"}
        planets = []
        for emp in state.empires.values():
            for pl in emp.planets.values():
                if pl.system_id == sys_id:
                    planets.append(
                        {
                            "id": pl.id,
                            "name": pl.name,
                            "owner_id": pl.owner_id,
                            "owner_name": emp.name,
                            "designation": pl.designation,
                            "stability": round(pl.stability, 1) if pl.owner_id == state.player_id else None,
                            "num_pops": pl.num_pops if pl.num_pops > 0 else None,
                        }
                    )
        return {
            "id": sys.id,
            "name": sys.name,
            "x": sys.x,
            "y": sys.y,
            "visibility": sys.visibility,
            "star_class": sys.star_class,
            "owner_id": sys.owner_id,
            "owner_name": state.empires[sys.owner_id].name if (sys.owner_id and sys.owner_id in state.empires) else None,
            "is_chokepoint": sys.is_chokepoint,
            "border_neighbors": sys.border_neighbors,
            "neighbors": [
                {"id": nid, "name": state.systems[nid].name}
                for nid in sys.hyperlanes
                if nid in state.systems
            ],
            "bypasses": sys.bypasses,
            "flags": sys.flags[:20],
            "colonies": planets,
        }

    def api_empire(self, empire_id: Optional[str] = None) -> Dict[str, Any]:
        state = self._view_state()
        eid = empire_id or state.player_id or "0"
        emp = state.empires.get(eid)
        if emp is None:
            return {"error": f"帝国 #{eid} 尚未建交或不在当前情报范围内（战争迷雾已屏蔽）"}

        is_player = emp.id == state.player_id
        pol_catalog = self.knowledge.policies()
        edict_catalog = self.knowledge.edicts()
        tech_catalog = self.knowledge.technologies()

        policies_ui = []
        for pkey, selected in sorted(emp.active_policies.items()):
            meta = pol_catalog.get(pkey, {})
            policies_ui.append(
                {
                    "key": pkey,
                    "label": meta.get("label", pkey),
                    "selected": selected,
                    "options": meta.get("options", [{"key": selected, "label": selected}]),
                }
            )

        edicts_ui = []
        active_edict_set = set(emp.edicts)
        for ekey in emp.edicts:
            meta = edict_catalog.get(ekey, {})
            edicts_ui.append(
                {
                    "key": ekey,
                    "label": meta.get("label", ekey),
                    "active": True,
                    "upkeep": meta.get("upkeep", {}),
                    "modifiers": meta.get("modifiers", {}),
                }
            )
        if is_player:
            for ekey, meta in sorted(edict_catalog.items()):
                if ekey in active_edict_set:
                    continue
                if len(edicts_ui) >= 48:
                    break
                edicts_ui.append(
                    {
                        "key": ekey,
                        "label": meta.get("label", ekey),
                        "active": False,
                        "upkeep": meta.get("upkeep", {}),
                        "modifiers": meta.get("modifiers", {}),
                    }
                )

        tech_alts_ui: Dict[str, List[Dict[str, Any]]] = {}
        for area, keys in emp.tech_alternatives.items():
            tech_alts_ui[area] = [
                {
                    "key": tk,
                    "label": tech_catalog.get(tk, {}).get("label", tk),
                    "cost": tech_catalog.get(tk, {}).get("cost", ""),
                    "tier": tech_catalog.get(tk, {}).get("tier", ""),
                }
                for tk in keys
            ]

        return {
            "id": emp.id,
            "name": emp.name,
            "is_player": is_player,
            "country_type": emp.country_type,
            "personality": emp.personality,
            "government": emp.government,
            "authority": emp.authority,
            "ethics": emp.ethics,
            "civics": emp.civics,
            "origin": emp.origin,
            "metrics": emp.metrics,
            "notes": emp.notes,
            "stockpiles": emp.stockpiles,
            "monthly_balance": emp.monthly_balance or emp.resources,
            "policies": policies_ui,
            "edicts": edicts_ui,
            "traditions": emp.traditions,
            "ascension_perks": emp.ascension_perks,
            "tech_alternatives": tech_alts_ui,
            "researched_tech_count": len(emp.researched_techs),
            "active_events": emp.active_events[:25],
            "planets": [
                {
                    "id": pl.id,
                    "name": pl.name,
                    "system_id": pl.system_id,
                    "designation": pl.designation,
                    "planet_class": pl.planet_class,
                    "size": pl.size,
                    "stability": round(pl.stability, 1) if is_player else None,
                    "crime": round(pl.crime, 1) if is_player else None,
                    "free_amenities": round(pl.free_amenities, 1) if is_player else None,
                    "free_housing": pl.free_housing if is_player else None,
                    "total_housing": pl.total_housing if is_player else None,
                    "num_pops": pl.num_pops if pl.num_pops > 0 else None,
                    "districts": pl.districts,
                    "buildings": pl.buildings,
                    "produces": pl.produces,
                    "upkeep": pl.upkeep,
                    "automated_development": pl.automated_development,
                }
                for pl in emp.planets.values()
            ],
            "recent_audit": self.bridge.audit_log[-25:],
        }

    def api_ai_empires(self) -> Dict[str, Any]:
        raw = self.bridge.observe()
        return {
            "player_id": raw.player_id,
            "fog_of_war": self.strict_fog,
            "managed_ai_empires": dict(self.strategist.doctrine.managed_ai_empires),
            "empires": analyze_ai_empires(raw, raw.player_id, strict_fog=self.strict_fog),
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
                    self._send_json(app.api_process())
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
                elif path == "/api/knowledge":
                    kind = (qs.get("kind") or ["local"])[0]
                    q = (qs.get("query") or [""])[0]
                    self._send_json(app.api_knowledge(kind, q))
                elif path in ("/", "/index.html"):
                    self._serve_static("index.html")
                elif path in ("/styles.css", "/app.js"):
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

                if path == "/api/clock":
                    op = str(body.get("action") or "")
                    if op == "sync":
                        self._send_json(app.bridge.sync_live_snapshot())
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
                    self._send_json({"ok": True, "doctrine": doc.as_dict()})

                elif path == "/api/chat":
                    msg = str(body.get("message") or "").strip()
                    if not msg:
                        self._send_json({"error": "empty message"}, status=400)
                        return
                    target = body.get("target_empire_id")
                    self._send_json(
                        app.strategist.chat_and_act(
                            msg, target_empire_id=str(target) if target else None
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
                    provider = str(body.get("provider") or cur.provider)
                    base_url = str(body.get("base_url") or cur.base_url)
                    model = str(body.get("model") or cur.model)
                    api_key = str(body["api_key"]) if "api_key" in body and body["api_key"] != "" else cur.api_key
                    new_cfg = LLMConfig(provider=provider, base_url=base_url, api_key=api_key, model=model)
                    save_llm_config(new_cfg)
                    self._send_json({"ok": True, "llm": new_cfg.public_dict()})

                else:
                    self._send_json({"error": "not found"}, status=404)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)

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
