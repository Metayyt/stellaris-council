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
from .projection import (
    project_ai_empires,
    project_empire,
    project_map,
    project_schedule_and_agenda,
    project_system,
)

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

    def _raw_state(self):
        fn = getattr(self.bridge, "observe_shared", None)
        return fn() if callable(fn) else self.bridge.observe()

    def _view_state(self):
        raw = self._raw_state()
        return apply_fog_of_war(raw, raw.player_id) if self.strict_fog else raw

    def api_status(self) -> Dict[str, Any]:
        raw = self._raw_state()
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
            "ui_lang": self.strategist.ui_language,
            "enabled_playbooks_count": len(self.strategist.playbooks_enabled),
            "pending_evolutions_count": sum(
                1 for p in self.strategist.evolution.proposals.values() if p.status == "pending_approval"
            ),
            "doctrine": self.strategist.doctrine.as_dict(),
            "pending_actions": [p.as_dict() for p in self.strategist.pending_actions.values()],
            "audit_count": len(self.bridge.audit_log),
        }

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
                elif path == "/api/knowledge":
                    kind = (qs.get("kind") or ["local"])[0]
                    q = (qs.get("query") or [""])[0]
                    self._send_json(app.api_knowledge(kind, q))
                elif path in ("/", "/index.html"):
                    self._serve_static("index.html")
                elif path in ("/styles.css", "/app.js", "/i18n.js"):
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
