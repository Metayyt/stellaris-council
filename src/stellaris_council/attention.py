"""Live attention snapshot, compact notification formatting, and run-until loop.

Provides a unified, Fog-of-War safe view of what currently demands player or
council attention (open pop-up event windows, idle research/tradition/perk/
agenda slots, trade-deal danger, incoming diplomatic offers, active wars, and
unstable colonies), plus a guarded ``run_until`` clock-advancement loop that
stops immediately on pop-up events, self-pause, target date, or timeout.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .models import Action, GameState

_SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}

_HIGH_RISK_KEYWORDS = (
    "kill_leader",
    "declare_war",
    "destroy_colony",
    "set_country_type",
    "crisis",
    "end_of_the_cycle",
    "delete_fleet",
    "remove_planet",
)


def _fallback_assess_event_risk(event_info: Dict[str, Any]) -> Dict[str, Any]:
    """Conservative fallback if knowledge.assess_event_risk is unavailable."""
    found = event_info.get("found", True)
    flags: List[str] = []
    if found is False:
        flags.append("event_script_not_found")
    blob = str(event_info).lower()
    for kw in _HIGH_RISK_KEYWORDS:
        if kw in blob:
            flags.append(kw)
    if flags:
        return {
            "risk_tier": "high",
            "flags": flags,
            "requires_approval": True,
            "summary": f"High-risk event indicators: {', '.join(flags)}",
        }
    return {
        "risk_tier": "low",
        "flags": [],
        "requires_approval": False,
        "summary": "No high-risk script keywords detected.",
    }


def assess_event_risk_safe(knowledge: Any, event_info: Dict[str, Any]) -> Dict[str, Any]:
    """Call knowledge.assess_event_risk if present, else use safe fallback."""
    fn: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None
    if knowledge is not None:
        fn = getattr(knowledge, "assess_event_risk", None)
    if fn is None:
        try:
            from . import knowledge as kb_mod

            fn = getattr(kb_mod, "assess_event_risk", None)
        except Exception:
            fn = None
    if callable(fn):
        try:
            res = fn(event_info)
            if isinstance(res, dict) and "risk_tier" in res:
                return res
        except Exception:
            pass
    return _fallback_assess_event_risk(event_info)


def _parse_date(date_str: str) -> Optional[Tuple[int, int, int]]:
    if not date_str:
        return None
    parts = str(date_str).strip().split(".")
    if len(parts) != 3:
        return None
    try:
        return (int(parts[0]), int(parts[1]), int(parts[2]))
    except ValueError:
        return None


def date_to_days(date_str: str) -> Optional[int]:
    """Convert Stellaris YYYY.MM.DD (30d/mo, 360d/yr) to integer day count."""
    parsed = _parse_date(date_str)
    if parsed is None:
        return None
    y, m, d = parsed
    return y * 360 + (m - 1) * 30 + (d - 1)


def days_to_date(total_days: int) -> str:
    """Convert integer Stellaris day count back to YYYY.MM.DD."""
    y = total_days // 360
    rem = total_days % 360
    m = (rem // 30) + 1
    d = (rem % 30) + 1
    return f"{y:04d}.{m:02d}.{d:02d}"


def _read_live_status(bridge: Any, state: GameState) -> Dict[str, Any]:
    live: Dict[str, Any] = {}
    if bridge is not None:
        client = getattr(bridge, "client", None)
        if client is not None and hasattr(client, "exists") and client.exists():
            try:
                resp = client.call("get_live_status")
                if resp.get("ok") and isinstance(resp.get("result"), dict):
                    live = dict(resp["result"])
            except Exception:
                live = {}
    return {
        "date": str(live.get("game_date") or state.date or ""),
        "paused": bool(live["paused"]) if "paused" in live else bool(state.paused),
        "speed": int(live["speed"]) if "speed" in live else int(state.speed or 0),
        "open_event_count": int(live.get("open_event_count") or 0),
        "in_game": bool(live.get("in_game", False)),
    }


def _read_active_events(bridge: Any, knowledge: Any) -> Dict[str, Any]:
    raw: Dict[str, Any] = {"supported": False, "events": [], "diagnostic": "no_bridge"}
    if bridge is None:
        return raw
    fn = getattr(bridge, "get_active_events", None)
    if callable(fn):
        try:
            res = fn()
            if isinstance(res, dict):
                raw = res
        except Exception as exc:
            raw = {"supported": False, "events": [], "diagnostic": str(exc)}
    else:
        client = getattr(bridge, "client", None)
        if client is not None and hasattr(client, "exists") and client.exists():
            try:
                resp = client.call("get_active_events")
                if resp.get("ok") and isinstance(resp.get("result"), dict):
                    raw = resp["result"]
                else:
                    raw = {
                        "supported": False,
                        "events": [],
                        "diagnostic": str(resp.get("error") or "unsupported"),
                    }
            except Exception as exc:
                raw = {"supported": False, "events": [], "diagnostic": str(exc)}

    events_out: List[Dict[str, Any]] = []
    for ev in raw.get("events") or []:
        if not isinstance(ev, dict):
            continue
        item = dict(ev)
        ev_key = str(item.get("event_key") or "")
        lookup_info: Dict[str, Any] = {}
        if ev_key and knowledge is not None and hasattr(knowledge, "lookup_event"):
            try:
                lk = knowledge.lookup_event(ev_key)
                if isinstance(lk, dict):
                    lookup_info = lk
            except Exception:
                lookup_info = {}
        risk_input = dict(lookup_info) if lookup_info else dict(item)
        if ev_key and "event_key" not in risk_input:
            risk_input["event_key"] = ev_key
        if not lookup_info and ev_key:
            risk_input.setdefault("found", False)
        if "options" in item and "options" not in risk_input:
            risk_input["options"] = item["options"]
        item["risk"] = assess_event_risk_safe(knowledge, risk_input)
        if lookup_info:
            item["script_found"] = bool(lookup_info.get("found", True))
        events_out.append(item)

    return {
        "supported": bool(raw.get("supported", False)),
        "events": events_out,
        "diagnostic": str(raw.get("diagnostic") or ""),
    }


def _make_alert(
    alert_id: str,
    severity: str,
    kind: str,
    title: str,
    detail: str,
    tool: str,
    args: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    return {
        "id": alert_id,
        "severity": severity,
        "kind": kind,
        "title": title,
        "detail": detail,
        "link": {"tool": tool, "args": dict(args or {})},
    }


def build_attention_snapshot(
    state: GameState,
    bridge: Any = None,
    knowledge: Any = None,
    guard: Any = None,
    empire_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a structured attention snapshot for the player/target empire."""
    eid = str(empire_id or state.player_id or "0")
    emp = state.empires.get(eid)
    live = _read_live_status(bridge, state)
    ev_pack = _read_active_events(bridge, knowledge)
    pending_events: List[Dict[str, Any]] = list(ev_pack.get("events") or [])
    open_event_count = max(len(pending_events), int(live.get("open_event_count") or 0))

    alerts: List[Dict[str, Any]] = []

    # 1. Open pop-up events (highest priority)
    for idx, ev in enumerate(pending_events):
        risk = ev.get("risk") or {}
        is_high = risk.get("risk_tier") == "high" or bool(risk.get("requires_approval"))
        win_id = ev.get("window_id", idx)
        title = str(ev.get("title") or ev.get("event_key") or f"Event #{win_id}")
        detail = str(risk.get("summary") or ev.get("description") or "")[:200]
        alerts.append(
            _make_alert(
                f"open_event:{win_id}",
                "critical" if is_high else "high",
                "open_event",
                f"待处理事件: {title}",
                detail,
                "get_active_events",
                {"window_id": win_id},
            )
        )
    if open_event_count > len(pending_events):
        alerts.append(
            _make_alert(
                "open_event:count",
                "high",
                "open_event",
                f"检测到 {open_event_count} 个未关闭事件窗口",
                "实时窗口数大于已解析事件数，建议暂停并核查游戏界面。",
                "get_active_events",
                {},
            )
        )

    if emp is not None:
        # 2. Idle research slots (only flag when empire actually has research context)
        cur_res = emp.current_research if isinstance(emp.current_research, dict) else {}
        if cur_res or emp.tech_alternatives:
            idle_areas = [
                area
                for area in ("physics", "society", "engineering")
                if not cur_res.get(area)
                or (
                    isinstance(cur_res.get(area), dict)
                    and not cur_res[area].get("technology")
                )
            ]
            if idle_areas:
                alerts.append(
                    _make_alert(
                        "idle_tech",
                        "high" if len(idle_areas) >= 3 else "medium",
                        "idle_tech",
                        f"科研槽位空闲 ({', '.join(idle_areas)})",
                        "建议尽快选定下一项科技，避免科研点溢出浪费。",
                        "get_research_options",
                        {"empire_id": eid},
                    )
                )

        # 3. Idle council agenda
        ag = emp.council_agenda if isinstance(emp.council_agenda, dict) else {}
        if ag is not None and ag.get("agenda") == "":
            alerts.append(
                _make_alert(
                    "idle_agenda",
                    "medium",
                    "idle_agenda",
                    "内阁议程空闲",
                    "当前未激活任何内阁议程，可启动新议程。",
                    "get_schedule_and_agenda",
                    {"empire_id": eid},
                )
            )
        elif ag and ag.get("agenda"):
            ag_raw = float(ag.get("progress") or 0.0)
            ag_cost_str = ""
            if knowledge is not None and hasattr(knowledge, "agendas"):
                try:
                    ag_cost_str = str((knowledge.agendas().get(str(ag.get("agenda"))) or {}).get("agenda_cost") or "")
                except Exception:
                    ag_cost_str = ""
            try:
                from .projection import compute_agenda_progress_metrics

                ag_pct, _raw_pts, _est = compute_agenda_progress_metrics(
                    ag_raw,
                    ag_cost_str,
                    float((emp.metrics or {}).get("empire_size") or 100.0),
                )
            except Exception:
                ag_pct = ag_raw if ag_raw <= 100.0 else min(100.0, (ag_raw / 7000.0) * 100.0)
            if ag_pct >= 100.0:
                alerts.append(
                    _make_alert(
                        "agenda_ready",
                        "high",
                        "idle_agenda",
                        "内阁议程已就绪可完成",
                        f"议程 {ag.get('agenda')} 进度已达 100%。",
                        "get_schedule_and_agenda",
                        {"empire_id": eid},
                    )
                )

        # 4. Ascension perk / tradition readiness hints
        max_perk_slots = len(emp.traditions) // 6 if emp.traditions else 0
        if max_perk_slots > len(emp.ascension_perks):
            alerts.append(
                _make_alert(
                    "idle_perk",
                    "medium",
                    "idle_perk",
                    f"存在 {max_perk_slots - len(emp.ascension_perks)} 个可用飞升槽位",
                    "已完成传统树但尚未点选飞升天赋。",
                    "get_unity_and_relics",
                    {"empire_id": eid},
                )
            )
        unity_stock = float(emp.stockpiles.get("unity", 0.0))
        if not emp.traditions and unity_stock >= 300.0:
            alerts.append(
                _make_alert(
                    "idle_tradition",
                    "medium",
                    "idle_tradition",
                    "凝聚力充足，可开启传统树",
                    f"当前凝聚力库存 {int(unity_stock)}，尚未采纳传统。",
                    "get_unity_and_relics",
                    {"empire_id": eid},
                )
            )

        # 5. Incoming diplomatic offers
        for idx, inc in enumerate(emp.incoming_actions or []):
            if not isinstance(inc, dict):
                continue
            atype = str(inc.get("action_type") or inc.get("type") or "diplomatic_offer")
            actor = str(inc.get("actor") or inc.get("from") or "unknown")
            timeout = str(inc.get("timeout") or "")
            alerts.append(
                _make_alert(
                    f"diplo:{idx}:{actor}",
                    "high",
                    "incoming_diplomacy",
                    f"待答复外交提议: {atype}",
                    f"来自帝国 {actor}" + (f"，截止 {timeout}" if timeout else ""),
                    "get_diplomacy",
                    {"empire_id": eid},
                )
            )

        # 6. Unstable colonies
        for pid, planet in sorted(emp.planets.items()):
            if planet.stability < 40.0:
                alerts.append(
                    _make_alert(
                        f"planet_instability:{pid}",
                        "high",
                        "planet_stability",
                        f"殖民地动荡: {planet.name}",
                        f"稳定度 {planet.stability:.1f}%，低于 40% 安全阈值。",
                        "get_planet",
                        {"planet_id": pid},
                    )
                )

    # 7. Trade-deal danger alerts
    if guard is not None and emp is not None:
        try:
            rep = guard.report(state, eid)
            for idx, a in enumerate(rep.get("alerts") or []):
                lvl = str(a.get("level") or a.get("severity") or "high").lower()
                sev = "critical" if lvl in ("critical", "danger", "blocked") else "high"
                alerts.append(
                    _make_alert(
                        f"trade:{idx}",
                        sev,
                        "trade_danger",
                        f"贸易/资源风险: {a.get('resource', 'unknown')}",
                        str(a.get("message") or ""),
                        "get_trade_safety",
                        {"empire_id": eid},
                    )
                )
        except Exception:
            pass

    # 8. Active wars involving the empire
    for idx, w in enumerate(state.wars or []):
        if not isinstance(w, dict):
            continue
        attackers = [str(x) for x in (w.get("attackers") or [])]
        defenders = [str(x) for x in (w.get("defenders") or [])]
        if eid in attackers or eid in defenders:
            alerts.append(
                _make_alert(
                    f"war:{w.get('id', idx)}",
                    "high",
                    "active_war",
                    f"进行中的战争: {w.get('name') or w.get('id', idx)}",
                    "帝国正处于战争状态，请核查舰队与咽喉要道防御。",
                    "get_fleets_wars",
                    {"empire_id": eid},
                )
            )

    alerts.sort(key=lambda x: (_SEVERITY_ORDER.get(x["severity"], 9), x["id"]))

    counts = {"critical": 0, "high": 0, "medium": 0, "low": 0, "total": len(alerts), "open_events": open_event_count}
    for a in alerts:
        sev = a["severity"]
        if sev in counts:
            counts[sev] += 1

    pause_reason = ""
    if open_event_count > 0 and live["paused"]:
        pause_reason = "open_event"
    elif live["paused"]:
        pause_reason = "paused"

    if open_event_count > 0:
        summary = f"{open_event_count} 个待处理事件，{counts['critical']} 条危急 / {counts['high']} 条高优警报"
    elif counts["total"] > 0:
        summary = f"{counts['total']} 条注意项（危急 {counts['critical']} / 高优 {counts['high']} / 中 {counts['medium']}）"
    else:
        summary = "当前无紧急事件或高优警报"

    return {
        "date": live["date"],
        "paused": live["paused"],
        "speed": live["speed"],
        "pause_reason": pause_reason,
        "open_event_count": open_event_count,
        "pending_events": pending_events,
        "events_supported": bool(ev_pack.get("supported", False)),
        "events_diagnostic": str(ev_pack.get("diagnostic") or ""),
        "alerts": alerts,
        "summary": summary,
        "counts": counts,
    }


def format_attention_note(attention: Dict[str, Any]) -> str:
    """Return a compact ``[attention] ...`` note when urgent items await."""
    if not isinstance(attention, dict):
        return ""
    open_cnt = int(attention.get("open_event_count") or 0)
    alerts = list(attention.get("alerts") or [])
    urgent = [a for a in alerts if a.get("severity") in ("critical", "high")]
    if open_cnt <= 0 and not urgent:
        return ""
    parts: List[str] = []
    if open_cnt > 0:
        parts.append(f"open_events={open_cnt}")
    for a in urgent[:3]:
        parts.append(f"{a.get('severity')}:{a.get('title')}")
    if len(urgent) > 3:
        parts.append(f"+{len(urgent) - 3} more")
    date = attention.get("date") or ""
    paused = "paused" if attention.get("paused") else "running"
    prefix = f"[attention {date} {paused}] " if date else f"[attention {paused}] "
    return prefix + " | ".join(parts)


def run_until(
    bridge: Any,
    knowledge: Any = None,
    guard: Any = None,
    *,
    days: Optional[int] = None,
    until_date: Optional[str] = None,
    speed: Optional[int] = None,
    max_seconds: float = 30.0,
    poll_interval: float = 0.25,
) -> Dict[str, Any]:
    """Unpause the game and poll until an event pop-up, self-pause, date, or timeout."""
    t0 = time.monotonic()
    state = bridge.observe()
    live0 = _read_live_status(bridge, state)
    start_date = live0["date"] or state.date
    eid = str(state.player_id or "0")

    target_date: Optional[str] = str(until_date).strip() if until_date else None
    if not target_date and days is not None and int(days) > 0:
        start_days = date_to_days(start_date)
        if start_days is not None:
            target_date = days_to_date(start_days + int(days))
    target_days = date_to_days(target_date) if target_date else None

    def _pause_game(reason: str) -> None:
        try:
            bridge.execute(
                Action(
                    turn=state.turn,
                    empire_id=eid,
                    kind="set_paused",
                    payload={"paused": True},
                    rationale=f"run_until stop: {reason}",
                    actor="attention_loop",
                )
            )
        except Exception:
            pass

    if speed is not None:
        spd = max(0, min(4, int(speed)))
        try:
            bridge.execute(
                Action(
                    turn=state.turn,
                    empire_id=eid,
                    kind="set_speed",
                    payload={"speed": spd},
                    rationale="run_until set speed",
                    actor="attention_loop",
                )
            )
        except Exception:
            pass

    # Check if an event is already open before unpausing
    pre_ev = _read_active_events(bridge, knowledge)
    if pre_ev["events"] or live0.get("open_event_count", 0) > 0:
        att = build_attention_snapshot(state, bridge, knowledge=knowledge, guard=guard, empire_id=eid)
        return {
            "stopped_reason": "event_popup",
            "start_date": start_date,
            "end_date": start_date,
            "target_date": target_date,
            "elapsed_seconds": round(time.monotonic() - t0, 3),
            "attention": att,
        }

    # Unpause
    unpause_res = bridge.execute(
        Action(
            turn=state.turn,
            empire_id=eid,
            kind="set_paused",
            payload={"paused": False},
            rationale="run_until start",
            actor="attention_loop",
        )
    )
    if not getattr(unpause_res, "ok", False):
        att = build_attention_snapshot(state, bridge, knowledge=knowledge, guard=guard, empire_id=eid)
        return {
            "stopped_reason": "disconnected",
            "start_date": start_date,
            "end_date": start_date,
            "target_date": target_date,
            "elapsed_seconds": round(time.monotonic() - t0, 3),
            "attention": att,
        }

    stopped_reason = "timeout"
    end_date = start_date
    seen_running = False
    max_s = max(0.05, float(max_seconds))
    interval = max(0.02, float(poll_interval))

    while True:
        elapsed = time.monotonic() - t0
        if elapsed >= max_s:
            stopped_reason = "timeout"
            _pause_game("timeout")
            break
        time.sleep(min(interval, max(0.01, max_s - elapsed)))
        cur_state = bridge.observe()
        live = _read_live_status(bridge, cur_state)
        if live["date"]:
            end_date = live["date"]
        ev_pack = _read_active_events(bridge, knowledge)
        if ev_pack["events"] or live.get("open_event_count", 0) > 0:
            stopped_reason = "event_popup"
            _pause_game("event_popup")
            break
        if not live["paused"]:
            seen_running = True
        elif seen_running and live["paused"]:
            stopped_reason = "game_paused"
            break
        if target_days is not None:
            cur_days = date_to_days(end_date)
            if cur_days is not None and cur_days >= target_days:
                stopped_reason = "target_date"
                _pause_game("target_date")
                break

    final_state = bridge.observe()
    att = build_attention_snapshot(final_state, bridge, knowledge=knowledge, guard=guard, empire_id=eid)
    return {
        "stopped_reason": stopped_reason,
        "start_date": start_date,
        "end_date": end_date,
        "target_date": target_date,
        "elapsed_seconds": round(time.monotonic() - t0, 3),
        "attention": att,
    }
