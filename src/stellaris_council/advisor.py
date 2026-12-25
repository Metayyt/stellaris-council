"""Strategic LLM empire controller, Governing Doctrine (执政方针), and approval routing.

Combines:
  - Galaxy map & chokepoint intelligence (`galaxy.py`)
  - AI empire behavioral profiling & multi-empire takeover (`empire_id` scoped)
  - Monthly-tick trade-deal safety guard (`economy_guard.py`)
  - Local Clausewitz event/policy/edict scripts + online Stellaris Wiki (`knowledge.py`)
  - Deterministic `PlanetGovernor` for routine colony development
  - Provider-neutral LLM tool calling (`llm_client.py`) with offline smart fallback
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from .economy_guard import EconomyAndTradeGuard
from .fog_of_war import apply_fog_of_war
from .galaxy import analyze_ai_empires, galaxy_summary
from .governor import PlanetGovernor
from .knowledge import LocalGameKnowledge, WikiSearcher
from .llm_client import LLMClient, load_llm_config
from .models import (
    Action,
    AgentDecision,
    DiplomaticMessage,
    GameState,
    Persona,
    PlanetDirective,
)

# High-impact actions require explicit confirmation in semi_auto mode.
HIGH_RISK_KINDS = {
    "set_policy",
    "propose_diplomacy",
    "select_event_option",
    "activate_ascension_perk",
    "empire_directive_effect",
    "console_command",
}


@dataclass
class PendingAction:
    id: str
    action: Action
    summary: str
    guard: Dict[str, Any]
    source: str = "llm"

    def as_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "empire_id": self.action.empire_id,
            "kind": self.action.kind,
            "planet_id": self.action.planet_id,
            "payload": dict(self.action.payload),
            "rationale": self.action.rationale,
            "actor": self.action.actor,
            "summary": self.summary,
            "guard": dict(self.guard),
            "source": self.source,
        }


@dataclass
class DoctrineState:
    doctrine_text: str = (
        "稳健发展科研与经济，优先保障所有活跃贸易协定不断约，谨慎应对周边好战帝国，遇到未知事件先查阅脚本与 Wiki 再做既符合帝国设定又最有利于获胜的决策。"
    )
    execution_mode: str = "semi_auto"  # "advise" | "semi_auto" | "full_auto"
    managed_ai_empires: Dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "doctrine_text": self.doctrine_text,
            "execution_mode": self.execution_mode,
            "managed_ai_empires": dict(self.managed_ai_empires),
        }


STRATEGIST_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "get_empire_overview",
        "description": "读取指定帝国（默认玩家帝国）的全面国情：库存、月净值、殖民地、政体思潮、政策、法令、科技备选、舰队与活跃事件。",
        "parameters": {
            "type": "object",
            "properties": {
                "empire_id": {"type": "string", "description": "帝国ID；省略则读取当前目标/玩家帝国"},
            },
        },
    },
    {
        "name": "get_galaxy_map_summary",
        "description": "读取全局星图摘要：总星系数、本国星系、边界咽喉要道(Chokepoints)、邻国与战争状况。",
        "parameters": {
            "type": "object",
            "properties": {"empire_id": {"type": "string"}},
        },
    },
    {
        "name": "get_ai_empires_summary",
        "description": "读取其他电脑帝国的行为画像、军力/经济/科技对比、边界跳跃距离、好感度、宿敌、贸易协定与威胁评分。",
        "parameters": {
            "type": "object",
            "properties": {
                "limit": {"type": "integer", "description": "返回前 N 个高相关帝国，默认 15"},
            },
        },
    },
    {
        "name": "get_resource_and_trade_safety",
        "description": "在花资源、启法令、改政策、市场出售前必须调用！检查月度结算的贸易协定承诺与本月未刷新支出账本，避免弄断贸易协定。",
        "parameters": {
            "type": "object",
            "properties": {"empire_id": {"type": "string"}},
        },
    },
    {
        "name": "get_policies_and_edicts",
        "description": "列出帝国当前启用的政策与法令，以及本地游戏脚本中可选的政策/法令条目。",
        "parameters": {
            "type": "object",
            "properties": {
                "empire_id": {"type": "string"},
                "filter": {"type": "string", "description": "可选关键字过滤"},
            },
        },
    },
    {
        "name": "lookup_event_script",
        "description": "读取本地群星 events/*.txt 中指定事件 ID 的真实脚本、标题描述与每个选项的奖励、风险与后续事件链。",
        "parameters": {
            "type": "object",
            "properties": {"event_id": {"type": "string", "description": "例如 leviathans.311 或 anomaly.1"}},
            "required": ["event_id"],
        },
    },
    {
        "name": "search_stellaris_wiki",
        "description": "实时检索群星 Paradox 官方 Wiki 获取事件链攻略、天灾应对、飞升/科技最优解等策略知识。",
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string"}},
            "required": ["query"],
        },
    },
    {
        "name": "apply_planet_directive",
        "description": "对指定星球下达高层规划指令（如 research_world/industrial_world/mining_world/generator_world/agricultural_world/trade_world/unity_world/fortress_world），由确定性 PlanetGovernor 展开为具体建筑/区划队列并过护栏。",
        "parameters": {
            "type": "object",
            "properties": {
                "empire_id": {"type": "string"},
                "planet_id": {"type": "string"},
                "designation": {"type": "string"},
                "rationale": {"type": "string"},
            },
            "required": ["planet_id", "designation", "rationale"],
        },
    },
    {
        "name": "propose_empire_action",
        "description": "向游戏桥接器提交具体帝国操作（玩家或电脑帝国均可）。支持 set_policy, add_edict, remove_edict, toggle_edict, select_research, queue_building, queue_district, enact_decision, activate_tradition, activate_ascension_perk, set_paused, sync_snapshot。",
        "parameters": {
            "type": "object",
            "properties": {
                "empire_id": {"type": "string"},
                "kind": {"type": "string"},
                "planet_id": {"type": "string"},
                "payload": {"type": "object"},
                "rationale": {"type": "string"},
                "summary": {"type": "string"},
            },
            "required": ["kind", "rationale"],
        },
    },
]


class EmpireStrategist:
    """Conversational & tool-calling strategic council bound to a GameBridge."""

    def __init__(
        self,
        bridge: Any,
        guard: Optional[EconomyAndTradeGuard] = None,
        knowledge: Optional[LocalGameKnowledge] = None,
        wiki: Optional[WikiSearcher] = None,
        governor: Optional[PlanetGovernor] = None,
        llm_client: Optional[LLMClient] = None,
    ) -> None:
        self.bridge = bridge
        self.guard = guard or getattr(bridge, "guard", None) or EconomyAndTradeGuard()
        self.knowledge = knowledge or LocalGameKnowledge()
        self.wiki = wiki or WikiSearcher()
        self.governor = governor or PlanetGovernor()
        self.llm_client = llm_client
        self.doctrine = DoctrineState()
        self.pending_actions: Dict[str, PendingAction] = {}
        self.chat_history: List[Dict[str, str]] = []

    def _get_client(self) -> LLMClient:
        if self.llm_client is not None:
            return self.llm_client
        return LLMClient(load_llm_config())

    def submit_action(
        self,
        action: Action,
        summary: str = "",
        source: str = "llm",
        force_execute: bool = False,
    ) -> Dict[str, Any]:
        """Route one Action through the trade guard and approval mode."""
        state = self.bridge.observe()
        verdict = self.guard.validate_action(state, action)
        mode = self.doctrine.execution_mode

        need_approval = False
        if not force_execute:
            if mode == "advise":
                need_approval = True
            elif mode == "semi_auto":
                is_ai_target = (state.player_id is not None and action.empire_id != state.player_id)
                if action.kind in HIGH_RISK_KINDS or verdict.risk_level != "safe" or is_ai_target:
                    need_approval = True
            elif mode == "full_auto":
                if not verdict.allowed:
                    need_approval = True

        if need_approval:
            pid = f"act_{uuid.uuid4().hex[:8]}"
            pending = PendingAction(
                id=pid,
                action=action,
                summary=summary or f"{action.kind} on empire {action.empire_id}",
                guard=verdict.as_dict(),
                source=source,
            )
            self.pending_actions[pid] = pending
            return {
                "status": "pending_approval",
                "pending_id": pid,
                "guard": verdict.as_dict(),
                "action": pending.as_dict(),
            }

        res = self.bridge.execute(action)
        return {
            "status": "executed" if res.ok else "failed",
            "ok": res.ok,
            "detail": res.detail,
            "guard": verdict.as_dict(),
            "action": {
                "empire_id": action.empire_id,
                "kind": action.kind,
                "planet_id": action.planet_id,
                "payload": dict(action.payload),
                "rationale": action.rationale,
            },
        }

    def approve_pending(self, pending_id: str, force_override: bool = False) -> Dict[str, Any]:
        item = self.pending_actions.pop(pending_id, None)
        if item is None:
            return {"ok": False, "error": f"unknown pending action {pending_id}"}
        if force_override:
            item.action.payload["force_override"] = True
        res = self.bridge.execute(item.action)
        return {"ok": res.ok, "detail": res.detail, "pending_id": pending_id}

    def reject_pending(self, pending_id: str) -> Dict[str, Any]:
        item = self.pending_actions.pop(pending_id, None)
        if item is None:
            return {"ok": False, "error": f"unknown pending action {pending_id}"}
        return {"ok": True, "rejected": pending_id}

    def _run_tool(
        self,
        name: str,
        args: Dict[str, Any],
        target_empire_id: str,
    ) -> Tuple_Dict_Events:  # type: ignore[name-defined]
        raw_state = self.bridge.observe()
        state = apply_fog_of_war(raw_state, raw_state.player_id)
        eid = str(args.get("empire_id") or target_empire_id or state.player_id or "0")
        events_out: List[Dict[str, Any]] = []

        if name == "get_empire_overview":
            emp = state.empires.get(eid)
            if emp is None:
                return {"error": f"unknown empire {eid}"}, events_out
            return {
                "id": emp.id,
                "name": emp.name,
                "is_player": emp.id == state.player_id,
                "ethics": emp.ethics,
                "civics": emp.civics,
                "origin": emp.origin,
                "government": emp.government,
                "authority": emp.authority,
                "personality": emp.personality,
                "metrics": emp.metrics,
                "stockpiles": emp.stockpiles,
                "monthly_balance": emp.monthly_balance or emp.resources,
                "active_policies": emp.active_policies,
                "edicts": emp.edicts,
                "traditions": emp.traditions,
                "ascension_perks": emp.ascension_perks,
                "tech_alternatives": emp.tech_alternatives,
                "active_events": emp.active_events[:12],
                "planets": [
                    {
                        "id": pl.id,
                        "name": pl.name,
                        "designation": pl.designation,
                        "stability": round(pl.stability, 1),
                        "num_pops": pl.num_pops,
                        "free_housing": pl.free_housing,
                        "districts": pl.districts,
                        "buildings": pl.buildings,
                    }
                    for pl in emp.planets.values()
                ],
            }, events_out

        if name == "get_galaxy_map_summary":
            return galaxy_summary(state, eid), events_out

        if name == "get_ai_empires_summary":
            limit = int(args.get("limit") or 15)
            return analyze_ai_empires(raw_state, raw_state.player_id, strict_fog=True)[:limit], events_out

        if name == "get_resource_and_trade_safety":
            return self.guard.report(state, eid), events_out

        if name == "get_policies_and_edicts":
            emp = state.empires.get(eid)
            flt = str(args.get("filter") or "").lower()
            pols = [
                {"key": k, "label": v["label"], "options": [o["key"] for o in v["options"]]}
                for k, v in self.knowledge.policies().items()
                if not flt or flt in k.lower() or flt in v["label"].lower()
            ][:25]
            edicts = [
                {"key": k, "label": v["label"], "upkeep": v["upkeep"], "modifiers": v["modifiers"]}
                for k, v in self.knowledge.edicts().items()
                if not flt or flt in k.lower() or flt in v["label"].lower()
            ][:25]
            return {
                "active_policies": emp.active_policies if emp else {},
                "active_edicts": emp.edicts if emp else [],
                "catalog_policies": pols,
                "catalog_edicts": edicts,
            }, events_out

        if name == "lookup_event_script":
            ev_id = str(args.get("event_id") or "")
            return self.knowledge.lookup_event(ev_id), events_out

        if name == "search_stellaris_wiki":
            q = str(args.get("query") or "")
            res = self.wiki.search(q, limit=4)
            if res.get("ok") and res.get("results"):
                top_title = res["results"][0]["title"]
                ext = self.wiki.fetch_extract(top_title, max_chars=1200)
                if ext.get("ok"):
                    res["top_extract"] = ext["extract"]
            return res, events_out

        if name == "apply_planet_directive":
            emp = state.empires.get(eid)
            pid = str(args.get("planet_id") or "")
            if emp is None or pid not in emp.planets:
                return {"error": f"planet {pid} not found for empire {eid}"}, events_out
            planet = emp.planets[pid]
            directive = PlanetDirective(
                empire_id=eid,
                planet_id=pid,
                designation=str(args.get("designation") or "research_world"),
                rationale=str(args.get("rationale") or "LLM strategic directive"),
            )
            actions = self.governor.decide(state.turn, planet, directive)
            outcomes = []
            for act in actions:
                act.actor = "llm_governor"
                out = self.submit_action(act, summary=f"{planet.name}: {act.kind} -> {act.payload}", source="llm")
                outcomes.append(out)
                events_out.append(out)
            return {"planet": planet.name, "designation": directive.designation, "outcomes": outcomes}, events_out

        if name == "propose_empire_action":
            act = Action(
                turn=state.turn,
                empire_id=eid,
                kind=str(args.get("kind") or ""),
                planet_id=str(args["planet_id"]) if args.get("planet_id") else None,
                payload=dict(args.get("payload") or {}),
                rationale=str(args.get("rationale") or "LLM strategic action"),
                actor="llm_strategist",
            )
            out = self.submit_action(act, summary=str(args.get("summary") or f"{act.kind} ({eid})"), source="llm")
            events_out.append(out)
            return out, events_out

        return {"error": f"unknown tool {name}"}, events_out

    def chat_and_act(
        self,
        user_message: str,
        target_empire_id: Optional[str] = None,
        max_steps: int = 6,
    ) -> Dict[str, Any]:
        state = self.bridge.observe()
        eid = target_empire_id or state.player_id or "0"
        emp = state.empires.get(eid)
        emp_name = emp.name if emp else eid

        self.chat_history.append({"role": "user", "content": user_message})
        client = self._get_client()

        tool_traces: List[Dict[str, Any]] = []
        action_results: List[Dict[str, Any]] = []

        if not client.config.is_configured():
            reply = self._offline_briefing(state, eid, user_message, tool_traces)
            self.chat_history.append({"role": "assistant", "content": reply})
            return {
                "reply": reply,
                "mode": "offline_advisor",
                "target_empire_id": eid,
                "tool_traces": tool_traces,
                "actions": action_results,
                "pending_actions": [p.as_dict() for p in self.pending_actions.values()],
            }

        system_prompt = (
            f"你是《群星》（Stellaris v4.6.2，macOS 原生注入桥）的最高帝国战略议会 AI。\n"
            f"当前游戏日期：{state.date}（tick {state.tick}）｜当前目标帝国：[{eid}] {emp_name}（玩家帝国 ID：{state.player_id}）。\n"
            f"用户执政方针：{self.doctrine.doctrine_text}\n"
            f"当前托管执行模式：{self.doctrine.execution_mode}\n"
            f"已委托托管的电脑帝国：{json.dumps(self.doctrine.managed_ai_empires, ensure_ascii=False)}\n\n"
            "执政铁律：\n"
            "1. 在花费任何资源、开启法令、切换经济/贸易政策、或市场交易之前，必须先调用 `get_resource_and_trade_safety` 核查月结贸易协定承诺与本月未刷新支出，绝不弄断活跃贸易协定。\n"
            "2. 需要全局态势时主动调用 `get_galaxy_map_summary` 与 `get_ai_empires_summary`；需要精细内政时调用 `get_empire_overview` 与 `get_policies_and_edicts`。\n"
            "3. 遇到事件、异常、先驱或不确定机制时，主动调用 `lookup_event_script`（读取本地游戏真实脚本）和/或 `search_stellaris_wiki`（实时查 Wiki），综合比较后选择最符合执政方针/帝国思潮且胜率最高的路线。\n"
            "4. 常规星球建设优先使用 `apply_planet_directive` 交给确定性总督展开；精细操作或电脑帝国调控使用 `propose_empire_action`。\n"
            "5. 用清晰简洁的中文向用户汇报依据、已执行操作、待确认操作和潜在风险。"
        )

        messages: List[Dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        for h in self.chat_history[-10:]:
            messages.append(h)

        final_text = ""
        for _ in range(max_steps):
            resp = client.chat(messages, tools=STRATEGIST_TOOLS)
            if not resp.tool_calls:
                final_text = resp.content or "已完成分析。"
                break

            messages.append(resp.raw_message or {"role": "assistant", "content": resp.content})
            for tc in resp.tool_calls:
                result, acts = self._run_tool(tc.name, tc.arguments, eid)
                action_results.extend(acts)
                tool_traces.append(
                    {
                        "tool": tc.name,
                        "args": tc.arguments,
                        "summary": _summarize_tool_result(tc.name, result),
                    }
                )
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": json.dumps(result, ensure_ascii=False)[:6000],
                    }
                )
        else:
            final_text = "已达到本轮最大工具调用步数，请查看上方工具轨迹与待确认动作。"

        self.chat_history.append({"role": "assistant", "content": final_text})
        return {
            "reply": final_text,
            "mode": f"llm:{client.config.provider}:{client.config.model}",
            "target_empire_id": eid,
            "tool_traces": tool_traces,
            "actions": action_results,
            "pending_actions": [p.as_dict() for p in self.pending_actions.values()],
        }

    def _offline_briefing(
        self,
        state: GameState,
        eid: str,
        user_message: str,
        traces: List[Dict[str, Any]],
    ) -> str:
        raw_state = state
        state = apply_fog_of_war(raw_state, raw_state.player_id)
        emp = state.empires.get(eid)
        if emp is None:
            return "当前未加载到帝国存档数据。请先确认群星存档路径或点击「启动 Paradox 启动器」进入游戏。"
        safety = self.guard.report(state, eid)
        gsum = galaxy_summary(state, eid)
        ais = analyze_ai_empires(raw_state, raw_state.player_id, strict_fog=True)[:5]
        traces.append({"tool": "get_resource_and_trade_safety", "args": {"empire_id": eid}, "summary": f"{len(safety['deals'])} 份贸易协定，{len(safety['alerts'])} 条警报"})
        traces.append({"tool": "get_galaxy_map_summary", "args": {"empire_id": eid}, "summary": f"已知星系 {gsum['total_systems']}，本国 {gsum['owned_systems']}"})
        traces.append({"tool": "get_ai_empires_summary", "args": {"limit": 5}, "summary": f"已建交可见帝国 {len(ais)} 个"})

        lines = [
            f"【离线参谋简报 · {emp.name} · {state.date}】（已启用战争迷雾防作弊掩码）",
            "（提示：在右上角「LLM 设置」填入 DeepSeek / OpenAI / Gemini / 本地 Ollama，或通过「MCP 接入」给外部 Agent 控制。）",
            "",
            f"▸ 你的执政方针：{self.doctrine.doctrine_text}",
            f"▸ 殖民地：{len(emp.planets)} 颗｜本国星系：{gsum['owned_systems']}（已知星系 {gsum['total_systems']}）｜活跃贸易协定：{len(safety['deals'])} 份",
        ]
        if safety["alerts"]:
            lines.append("▸ ⚠️ 资源与贸易防断警报：")
            for a in safety["alerts"][:4]:
                lines.append(f"   - {a['message']}")
        else:
            lines.append("▸ 🛡️ 资源安全：所有活跃贸易协定储备充足。")

        if ais:
            lines.append("▸ 已建交电脑帝国（按情报等级脱敏）：")
            for ai in ais[:4]:
                pwr = f"军力 {ai['military_power']}" if ai["military_power"] is not None else f"相对军力 {ai['relative_military']}"
                lines.append(
                    f"   - {ai['name']}（{ai['behavior']}，情报 {ai['intel']}）{pwr}，威胁度 {ai['threat_score']}"
                )
        if emp.active_events:
            lines.append(f"▸ 待关注线索（POI）：{len(emp.active_events)} 项（隐藏引擎事件计时器已屏蔽）")

        return "\n".join(lines)


Tuple_Dict_Events = Any


def _summarize_tool_result(tool_name: str, result: Any) -> str:
    if isinstance(result, dict):
        if "error" in result:
            return f"错误: {result['error']}"
        if tool_name == "get_resource_and_trade_safety":
            return f"{len(result.get('deals', []))} 份贸易协定, {len(result.get('alerts', []))} 条警报"
        if tool_name == "get_galaxy_map_summary":
            return f"总星系 {result.get('total_systems')}, 本国 {result.get('owned_systems')}, 咽喉 {len(result.get('empire_chokepoints', []))}"
        if tool_name == "lookup_event_script":
            return f"{result.get('title', result.get('event_id'))} ({len(result.get('options', []))} 个选项)"
        if tool_name == "search_stellaris_wiki":
            return f"Wiki 命中 {len(result.get('results', []))} 条"
        if tool_name == "propose_empire_action":
            return f"{result.get('status')}: {result.get('detail') or result.get('pending_id') or ''}"
    if isinstance(result, list):
        return f"返回 {len(result)} 条记录"
    return "已完成"


class LLMStrategicAgent:
    """StrategicAgent protocol adapter backed by LLMClient (zero direct bridge access)."""

    def __init__(
        self,
        empire_id: str,
        persona: Persona,
        llm_client: Optional[LLMClient] = None,
    ) -> None:
        self.empire_id = empire_id
        self.persona = persona
        self.llm_client = llm_client

    def decide(self, state: GameState, inbox: List[DiplomaticMessage]) -> AgentDecision:
        decision = AgentDecision()
        client = self.llm_client or LLMClient(load_llm_config())
        empire = state.empires[self.empire_id]
        if not client.config.is_configured():
            for planet in empire.planets.values():
                decision.directives.append(
                    PlanetDirective(
                        empire_id=self.empire_id,
                        planet_id=planet.id,
                        designation=planet.designation if planet.designation != "unassigned" else "research_world",
                        rationale=f"{self.persona.archetype} offline directive",
                    )
                )
            return decision

        prompt = (
            f"You are {self.persona.name} ({self.persona.archetype}). "
            f"Respond ONLY with JSON containing keys 'directives' (list of {{planet_id, designation, rationale}}) "
            f"and 'messages' (list of {{recipient_id, subject, body}}).\n"
            f"Planets: {[{ 'id': p.id, 'name': p.name, 'designation': p.designation, 'stability': p.stability } for p in empire.planets.values()]}\n"
            f"Inbox: {[{ 'from': m.sender_id, 'subject': m.subject, 'body': m.body } for m in inbox]}"
        )
        resp = client.chat([{"role": "user", "content": prompt}])
        try:
            text = resp.content.strip()
            if "{" in text and "}" in text:
                text = text[text.find("{") : text.rfind("}") + 1]
            data = json.loads(text)
            for d in data.get("directives") or []:
                pid = str(d.get("planet_id") or "")
                if pid in empire.planets:
                    decision.directives.append(
                        PlanetDirective(
                            empire_id=self.empire_id,
                            planet_id=pid,
                            designation=str(d.get("designation") or "research_world"),
                            rationale=str(d.get("rationale") or ""),
                        )
                    )
            for m in data.get("messages") or []:
                rid = str(m.get("recipient_id") or "")
                if rid in state.empires and rid != self.empire_id:
                    decision.messages.append(
                        DiplomaticMessage(
                            turn=state.turn,
                            sender_id=self.empire_id,
                            recipient_id=rid,
                            subject=str(m.get("subject") or "Dispatch"),
                            body=str(m.get("body") or ""),
                        )
                    )
        except Exception as exc:
            decision.notes.append(f"LLM parse fallback: {exc}")
        return decision
