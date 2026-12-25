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
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional

from .attention import (
    assess_event_risk_safe,
    build_attention_snapshot,
    format_attention_note,
    run_until as run_until_loop,
)
from .briefing import build_strategic_briefing
from .economy_guard import EconomyAndTradeGuard
from .fog_of_war import apply_fog_of_war
from .galaxy import analyze_ai_empires, galaxy_summary
from .governor import PlanetGovernor
from .journal import CampaignJournal, derive_campaign_id, sanitize_ai_reply
from .knowledge import LocalGameKnowledge, WikiSearcher
from .llm_client import LLMClient, _friendly_error_hint, load_llm_config
from .playbooks import (
    DEFAULT_ENABLED_PLAYBOOKS,
    compile_playbook_prompt,
    load_council_prefs,
    save_council_prefs,
)
from .projection import (
    project_clock,
    project_empire,
    project_schedule_and_agenda,
    project_system,
    search_known_systems,
)
from .self_evolve import (
    SelfEvolutionManager,
    inspect_console_code,
    search_console_code,
)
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
        "name": "get_live_clock_and_schedule",
        "description": "获取与用户界面 100% 一致的实时游戏时钟（暂停/速率/日期）与「议程与日程」：内阁议程进度与冷却、下次选举、局势、当前三系科研、待处理外交提议及截止日、建造队列、首次接触倒计时、焦点任务、政策冷却与贸易协定。",
        "parameters": {
            "type": "object",
            "properties": {
                "empire_id": {"type": "string", "description": "帝国ID；省略则读取当前目标/玩家帝国"},
            },
        },
    },
    {
        "name": "control_game_clock",
        "description": "像玩家点击顶部栏一样控制游戏时钟：暂停(pause)、继续(resume)、调整速度(speed, 0=1x..4=5x)、或同步最新存档快照(sync)。",
        "parameters": {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["pause", "resume", "speed", "sync"]},
                "speed": {"type": "integer", "description": "0=1x, 1=2x, 2=3x, 3=4x, 4=5x（仅 action=speed 使用）"},
                "rationale": {"type": "string", "description": "操作原因"},
            },
            "required": ["action", "rationale"],
        },
    },
    {
        "name": "get_empire_overview",
        "description": "读取指定帝国（默认玩家帝国，与 UI 完全一致并受战争迷雾保护）的全面国情：库存、月净值、殖民地（含建造队列/犯罪/舒适度）、政体思潮、政策（含冷却日期）、法令、科研、舰队、议程、局势与可见线索。",
        "parameters": {
            "type": "object",
            "properties": {
                "empire_id": {"type": "string", "description": "帝国ID；省略则读取当前目标/玩家帝国"},
            },
        },
    },
    {
        "name": "get_galaxy_map_summary",
        "description": "读取全局已知星图摘要：已知星系数、本国星系、已知边界咽喉要道(Chokepoints)、已建交邻国与可见战争。",
        "parameters": {
            "type": "object",
            "properties": {"empire_id": {"type": "string"}},
        },
    },
    {
        "name": "get_system_detail",
        "description": "读取单个已知星系的详情（与星图点击检视面板完全一致），未探索星系受迷雾屏蔽。",
        "parameters": {
            "type": "object",
            "properties": {"system_id": {"type": "string"}},
            "required": ["system_id"],
        },
    },
    {
        "name": "search_known_systems",
        "description": "在当前已知星图中按名称、恒星类型、归属、方位(北/南/东/西)、巨构/环世界、可殖民星球、距指定星系跳跃数或咽喉要道精确检索星系。简报已预注入大部分关键信息，仅在需要更细筛选时调用。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "owner_id": {"type": "string"},
                "chokepoints_only": {"type": "boolean"},
                "direction": {"type": "string", "description": "north/south/east/west/northeast/northwest/southeast/southwest 或 北/南/东/西"},
                "has_megastructure": {"type": "boolean", "description": "仅筛选含巨构或环世界区段的星系"},
                "habitable_only": {"type": "boolean", "description": "仅筛选含宜居星球的星系"},
                "uncolonized_only": {"type": "boolean", "description": "仅筛选含未殖民宜居星球的星系"},
                "near_system_id": {"type": "string", "description": "筛选距该星系 ID 不超过 max_jumps 跳的星系"},
                "max_jumps": {"type": "integer", "description": "配合 near_system_id 使用，默认 3"},
                "limit": {"type": "integer"},
            },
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
        "name": "get_unity_traditions_and_relics",
        "description": "获取帝国凝聚力与飞升全局进度：已开启传统树与可点传统、可新开传统树、飞升槽位与可选飞升、已拥有遗珍、帝国领袖、派系满意度及月度市场订单。",
        "parameters": {
            "type": "object",
            "properties": {"empire_id": {"type": "string"}},
        },
    },
    {
        "name": "inspect_console_code",
        "description": "只读查阅本启动台仓库源码（用于在发现 bug 或能力缺失时定位问题，绝不触碰游戏本体）。",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "相对仓库根目录的路径，如 src/stellaris_council/projection.py"},
                "start_line": {"type": "integer"},
                "end_line": {"type": "integer"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "search_console_code",
        "description": "在启动台源码目录（src/native/tests/tools）内只读搜索关键字。",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "subdir": {"type": "string", "enum": ["src", "native", "tests", "tools"]},
            },
            "required": ["query"],
        },
    },
    {
        "name": "propose_self_evolution",
        "description": "自我进化：当发现启动台存在 bug 或缺少功能时，先暂停游戏并提交一份带 unified diff 的代码修改提议等待用户批准。用户批准后会自动备份、运行单测、失败自动回滚。",
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "diagnosis": {"type": "string"},
                "rationale": {"type": "string"},
                "pause_game": {"type": "boolean"},
                "rebuild_target": {"type": "string", "enum": ["none", "fastparse", "bridge", "app"]},
                "edits": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "path": {"type": "string"},
                            "target": {"type": "string"},
                            "replacement": {"type": "string"},
                            "new_content": {"type": "string"},
                        },
                        "required": ["path"],
                    },
                },
            },
            "required": ["title", "diagnosis", "edits"],
        },
    },
    {
        "name": "get_attention",
        "description": "获取当前实时注意快照：待处理弹窗事件、空闲科研/议程/传统/飞升、贸易风险、待答复外交与进行中的战争。",
        "parameters": {
            "type": "object",
            "properties": {"empire_id": {"type": "string"}},
        },
    },
    {
        "name": "get_active_events",
        "description": "读取游戏中当前打开的事件弹窗及其选项，并附带本地脚本风险评级(assess_event_risk)。",
        "parameters": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "select_event_option",
        "description": "为指定弹窗事件选择某个可用选项。高风险或未知 mod 事件即使在全自动模式下也会自动暂停并等待用户批准。",
        "parameters": {
            "type": "object",
            "properties": {
                "window_id": {"type": "string"},
                "option_index": {"type": "integer"},
                "event_key": {"type": "string"},
                "rationale": {"type": "string"},
            },
            "required": ["window_id", "option_index", "rationale"],
        },
    },
    {
        "name": "run_until",
        "description": "解除暂停并推进游戏时间，遇到弹窗事件、游戏自动暂停、达到目标日期或超时会立即暂停并返回最新注意快照。",
        "parameters": {
            "type": "object",
            "properties": {
                "days": {"type": "integer"},
                "until_date": {"type": "string"},
                "speed": {"type": "integer"},
                "max_seconds": {"type": "number"},
            },
        },
    },
    {
        "name": "get_campaign_deltas",
        "description": "读取本局 SQLite 日志中最近检测到的关键变化（战争爆发/结束、科技/传统/飞升、赤字翻转、殖民地/遗珍/贸易协定/领袖变化）。",
        "parameters": {
            "type": "object",
            "properties": {"limit": {"type": "integer"}},
        },
    },
    {
        "name": "get_galactic_community",
        "description": "读取星海共同体（GalCom）当前提案、表决与受迷雾保护的成员概况。",
        "parameters": {
            "type": "object",
            "properties": {"empire_id": {"type": "string"}},
        },
    },
    {
        "name": "get_diplomacy",
        "description": "读取联邦、附庸/宗主协议、待答复外交提议及受迷雾保护的外交关系。",
        "parameters": {
            "type": "object",
            "properties": {"empire_id": {"type": "string"}},
        },
    },
    {
        "name": "get_fleets_wars",
        "description": "读取玩家可见舰队、舰队模板、恒星基地、宣称星系与战争态势。",
        "parameters": {
            "type": "object",
            "properties": {"empire_id": {"type": "string"}},
        },
    },
    {
        "name": "queue_buildable",
        "description": "通过原生 queue_buildable RPC 建造或干跑校验建筑、区划、区域、障碍清除、舰船、恒星基地模块/建筑/升级。",
        "parameters": {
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
            "required": ["kind", "key", "rationale"],
        },
    },
    {
        "name": "dry_run_action",
        "description": "在不实际执行的情况下调用原生 IsValid() 干跑校验一条指令。",
        "parameters": {
            "type": "object",
            "properties": {
                "command_class": {"type": "string"},
                "fields": {"type": "object"},
            },
            "required": ["command_class"],
        },
    },
    {
        "name": "propose_empire_action",
        "description": "向游戏桥接器提交纯玩家合法的帝国原生操作。支持 set_policy, add_edict, remove_edict, toggle_edict, select_research, cancel_research, toggle_auto_research, set_designation, ascend_planet, set_council_agenda, finish_agenda, early_finish_agenda, activate_tradition, activate_ascension_perk, activate_relic, set_situation_approach, hire_leader, fire_leader, reinforce_fleet, switch_fleet_stance, set_paused, set_speed, sync_snapshot。",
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

# Dual-mode tool subsets (grounded in Voyager/FLE & stelllaris-companion patterns):
# - REVIEW_TOOLS: focused read/research tools for offline save review & strategy discussion.
# - LIVE_COMMAND_TOOLS: full execution + live attention/clock tools when game is running.
_REVIEW_TOOL_NAMES = frozenset(
    {
        "search_known_systems",
        "get_system_detail",
        "get_policies_and_edicts",
        "lookup_event_script",
        "search_stellaris_wiki",
        "inspect_console_code",
        "search_console_code",
        "propose_self_evolution",
    }
)
REVIEW_TOOLS: List[Dict[str, Any]] = [t for t in STRATEGIST_TOOLS if t["name"] in _REVIEW_TOOL_NAMES]
LIVE_COMMAND_TOOLS: List[Dict[str, Any]] = list(STRATEGIST_TOOLS)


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
        journal: Optional[CampaignJournal] = None,
    ) -> None:
        self.bridge = bridge
        self.guard = guard or getattr(bridge, "guard", None) or EconomyAndTradeGuard()
        self.knowledge = knowledge or LocalGameKnowledge()
        self.wiki = wiki or WikiSearcher()
        self.governor = governor or PlanetGovernor()
        self.llm_client = llm_client
        self.journal = journal if journal is not None else CampaignJournal()
        prefs = load_council_prefs()
        self.doctrine = DoctrineState(
            doctrine_text=prefs.get("doctrine_text") or DoctrineState().doctrine_text,
            execution_mode=prefs.get("execution_mode") or "semi_auto",
        )
        self.playbooks_enabled: List[str] = list(
            prefs.get("enabled_playbooks") if isinstance(prefs.get("enabled_playbooks"), list) else DEFAULT_ENABLED_PLAYBOOKS
        )
        self.ui_language: str = str(prefs.get("ui_language") or "zh-CN")
        self.chat_mode: str = str(prefs.get("chat_mode") or "auto")  # "auto" | "discuss" | "command"
        self.evolution = SelfEvolutionManager()
        self.pending_actions: Dict[str, PendingAction] = {}
        self.chat_history: List[Dict[str, Any]] = []

    def effective_session_mode(self, bridge_info: Optional[Dict[str, Any]] = None) -> str:
        if self.chat_mode == "discuss":
            return "review"
        if self.chat_mode == "command":
            return "live_command"
        bi = bridge_info if bridge_info is not None else (self.bridge.bridge_info() if hasattr(self.bridge, "bridge_info") else {})
        return "live_command" if (bi.get("connected") and bi.get("mode") == "active") else "review"

    def clear_chat_history(self) -> None:
        self.chat_history.clear()

    def persist_prefs(self) -> None:
        save_council_prefs(
            {
                "ui_language": self.ui_language,
                "enabled_playbooks": list(self.playbooks_enabled),
                "doctrine_text": self.doctrine.doctrine_text,
                "execution_mode": self.doctrine.execution_mode,
                "chat_mode": self.chat_mode,
            }
        )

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
        event_risk: Optional[Dict[str, Any]] = None
        if action.kind == "select_event_option":
            ev_key = str((action.payload or {}).get("event_key") or (action.payload or {}).get("event_id") or "")
            risk_info: Dict[str, Any] = dict(action.payload or {})
            if ev_key and self.knowledge is not None and hasattr(self.knowledge, "lookup_event"):
                try:
                    lk = self.knowledge.lookup_event(ev_key)
                    if isinstance(lk, dict):
                        risk_info = lk
                except Exception:
                    pass
            elif ev_key:
                risk_info.setdefault("found", False)
            event_risk = assess_event_risk_safe(self.knowledge, risk_info)

        if not force_execute:
            # High-risk event hard-pause escalation applies even in full_auto mode!
            if event_risk and (event_risk.get("risk_tier") == "high" or event_risk.get("requires_approval")):
                need_approval = True
                try:
                    self.bridge.execute(
                        Action(
                            turn=state.turn,
                            empire_id=str(state.player_id or action.empire_id),
                            kind="set_paused",
                            payload={"paused": True},
                            rationale=f"high-risk event hard-pause: {event_risk.get('summary')}",
                            actor="risk_escalation",
                        )
                    )
                except Exception:
                    pass
            elif mode == "advise":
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
            guard_dict = verdict.as_dict()
            if event_risk is not None:
                guard_dict["event_risk"] = event_risk
            pending = PendingAction(
                id=pid,
                action=action,
                summary=summary or f"{action.kind} on empire {action.empire_id}",
                guard=guard_dict,
                source=source,
            )
            self.pending_actions[pid] = pending
            out_dict: Dict[str, Any] = {
                "status": "pending_approval",
                "pending_id": pid,
                "guard": guard_dict,
                "action": pending.as_dict(),
            }
            if event_risk and (event_risk.get("risk_tier") == "high" or event_risk.get("requires_approval")):
                out_dict["hard_paused"] = True
                out_dict["event_risk"] = event_risk
            return out_dict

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

    def _read_shared(self) -> GameState:
        fn = getattr(self.bridge, "observe_shared", None)
        return fn() if callable(fn) else self.bridge.observe()

    def _run_tool(
        self,
        name: str,
        args: Dict[str, Any],
        target_empire_id: str,
    ) -> Tuple_Dict_Events:  # type: ignore[name-defined]
        raw_state = self._read_shared()
        state = apply_fog_of_war(raw_state, raw_state.player_id)
        eid = str(args.get("empire_id") or target_empire_id or state.player_id or "0")
        events_out: List[Dict[str, Any]] = []

        if name == "get_live_clock_and_schedule":
            bi = self.bridge.bridge_info() if hasattr(self.bridge, "bridge_info") else {}
            return (
                project_schedule_and_agenda(
                    state,
                    eid,
                    knowledge=self.knowledge,
                    pending_actions=[p.as_dict() for p in self.pending_actions.values()],
                    bridge_info=bi,
                ),
                events_out,
            )

        if name == "control_game_clock":
            op = str(args.get("action") or "")
            rationale = str(args.get("rationale") or f"LLM clock {op}")
            if op == "sync":
                sr = self.bridge.sync_live_snapshot()
                events_out.append({"status": "executed" if sr.get("ok") else "failed", "detail": str(sr)})
                return sr, events_out
            player_eid = str(state.player_id or eid or "0")
            if op in ("pause", "resume"):
                act = Action(
                    turn=state.turn,
                    empire_id=player_eid,
                    kind="set_paused",
                    payload={"paused": op == "pause"},
                    rationale=rationale,
                    actor="llm_strategist",
                )
            elif op == "speed":
                act = Action(
                    turn=state.turn,
                    empire_id=player_eid,
                    kind="set_speed",
                    payload={"speed": max(0, min(4, int(args.get("speed", 2))))},
                    rationale=rationale,
                    actor="llm_strategist",
                )
            else:
                return {"error": f"unsupported clock action {op!r}"}, events_out
            out = self.submit_action(act, summary=f"时钟操作: {op}", source="llm")
            events_out.append(out)
            return out, events_out

        if name == "get_empire_overview":
            audit = getattr(self.bridge, "audit_log", [])
            return project_empire(state, eid, knowledge=self.knowledge, audit_log=audit), events_out

        if name == "get_unity_traditions_and_relics":
            emp_proj = project_empire(state, eid, knowledge=self.knowledge, audit_log=[])
            return emp_proj.get("unity_progression", {}), events_out

        if name == "inspect_console_code":
            return (
                inspect_console_code(
                    str(args.get("path") or ""),
                    start_line=int(args.get("start_line") or 1),
                    end_line=int(args.get("end_line") or 160),
                ),
                events_out,
            )

        if name == "search_console_code":
            return (
                search_console_code(
                    str(args.get("query") or ""),
                    subdir=str(args.get("subdir") or "src"),
                ),
                events_out,
            )

        if name == "propose_self_evolution":
            res = self.evolution.propose(
                title=str(args.get("title") or "Console Evolution"),
                diagnosis=str(args.get("diagnosis") or ""),
                edits=list(args.get("edits") or []),
                rationale=str(args.get("rationale") or ""),
                pause_game=bool(args.get("pause_game", True)),
                rebuild_target=str(args.get("rebuild_target") or "none"),
                bridge=self.bridge,
            )
            events_out.append(res)
            return res, events_out

        if name == "get_system_detail":
            return project_system(state, str(args.get("system_id") or "")), events_out

        if name == "search_known_systems":
            return (
                search_known_systems(
                    state,
                    query=str(args.get("query") or ""),
                    owner_id=str(args["owner_id"]) if args.get("owner_id") else None,
                    chokepoints_only=bool(args.get("chokepoints_only", False)),
                    direction=str(args["direction"]) if args.get("direction") else None,
                    has_megastructure=bool(args.get("has_megastructure", False)),
                    habitable_only=bool(args.get("habitable_only", False)),
                    uncolonized_only=bool(args.get("uncolonized_only", False)),
                    near_system_id=str(args["near_system_id"]) if args.get("near_system_id") else None,
                    max_jumps=int(args.get("max_jumps") or 3),
                    limit=int(args.get("limit") or 20),
                ),
                events_out,
            )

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

        if name == "get_attention":
            return (
                build_attention_snapshot(state, self.bridge, knowledge=self.knowledge, guard=self.guard, empire_id=eid),
                events_out,
            )

        if name == "get_active_events":
            att = build_attention_snapshot(state, self.bridge, knowledge=self.knowledge, guard=self.guard, empire_id=eid)
            return {
                "supported": att.get("events_supported", False),
                "open_event_count": att.get("open_event_count", 0),
                "events": att.get("pending_events", []),
                "diagnostic": att.get("events_diagnostic", ""),
            }, events_out

        if name == "select_event_option":
            act = Action(
                turn=state.turn,
                empire_id=str(state.player_id or eid),
                kind="select_event_option",
                payload={
                    "window_id": args.get("window_id"),
                    "option_index": int(args.get("option_index", 0)),
                    "event_key": str(args.get("event_key") or ""),
                },
                rationale=str(args.get("rationale") or "select event option"),
                actor="llm_strategist",
            )
            out = self.submit_action(
                act,
                summary=f"事件选项 win={args.get('window_id')} opt={args.get('option_index')}",
                source="llm",
            )
            events_out.append(out)
            return out, events_out

        if name == "run_until":
            res = run_until_loop(
                self.bridge,
                knowledge=self.knowledge,
                guard=self.guard,
                days=int(args["days"]) if args.get("days") is not None else None,
                until_date=str(args["until_date"]) if args.get("until_date") else None,
                speed=int(args["speed"]) if args.get("speed") is not None else None,
                max_seconds=float(args.get("max_seconds") or 30.0),
            )
            events_out.append(res)
            return res, events_out

        if name == "get_campaign_deltas":
            cid = derive_campaign_id(raw_state, eid)
            return self.journal.recent_deltas(campaign_id=cid, limit=int(args.get("limit") or 30)), events_out

        if name == "get_galactic_community":
            from . import projection as proj_mod

            fn = getattr(proj_mod, "project_galactic_community", None)
            if callable(fn):
                return fn(state, eid, knowledge=self.knowledge), events_out
            return {"supported": False, "diagnostic": "project_galactic_community not yet available"}, events_out

        if name == "get_diplomacy":
            from . import projection as proj_mod

            fn = getattr(proj_mod, "project_diplomacy_and_federations", None)
            if callable(fn):
                return fn(state, eid, knowledge=self.knowledge), events_out
            emp = state.empires.get(eid)
            return {
                "supported": False,
                "incoming_actions": list(emp.incoming_actions) if emp else [],
                "agreements": list(emp.agreements) if emp else [],
                "relations": list(emp.relations) if emp else [],
            }, events_out

        if name == "get_fleets_wars":
            from . import projection as proj_mod

            fn = getattr(proj_mod, "project_fleets_and_wars", None)
            if callable(fn):
                return fn(state, eid, knowledge=self.knowledge), events_out
            emp = state.empires.get(eid)
            return {
                "supported": False,
                "fleets": [f.__dict__ for f in emp.fleets.values()] if emp else [],
                "wars": list(state.wars or []),
            }, events_out

        if name == "queue_buildable":
            b_kind = str(args.get("kind") or "building")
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
            payload = dict(args)
            payload["key"] = str(args.get("key") or "")
            act = Action(
                turn=state.turn,
                empire_id=eid,
                kind=kind_map.get(b_kind, "queue_building"),
                planet_id=str(args["planet_id"]) if args.get("planet_id") else None,
                payload=payload,
                rationale=str(args.get("rationale") or f"queue_buildable {b_kind}"),
                actor="llm_strategist",
            )
            if args.get("dry_run"):
                res = self.bridge.execute(act)
                return {"dry_run": True, "ok": res.ok, "detail": res.detail}, events_out
            out = self.submit_action(act, summary=f"建造 {b_kind}:{args.get('key')}", source="llm")
            events_out.append(out)
            return out, events_out

        if name == "dry_run_action":
            fn = getattr(self.bridge, "dry_run_command", None)
            if callable(fn):
                return fn(str(args.get("command_class") or ""), dict(args.get("fields") or {})), events_out
            return {"valid": False, "command": str(args.get("command_class") or ""), "reason": "dry_run_command_unavailable"}, events_out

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
        max_steps: Optional[int] = None,
        ui_context: Optional[Dict[str, Any]] = None,
        *,
        regenerate: bool = False,
        truncate_to_user_turn: Optional[int] = None,
    ) -> Dict[str, Any]:
        final_payload: Optional[Dict[str, Any]] = None
        for ev in self.chat_and_act_stream(
            user_message,
            target_empire_id=target_empire_id,
            max_steps=max_steps,
            ui_context=ui_context,
            regenerate=regenerate,
            truncate_to_user_turn=truncate_to_user_turn,
            raise_on_error=True,
        ):
            if ev.get("type") == "done":
                final_payload = {k: v for k, v in ev.items() if k != "type"}
        if final_payload is None:
            raise RuntimeError("Empty strategist stream")
        return final_payload

    def chat_and_act_stream(
        self,
        user_message: str,
        target_empire_id: Optional[str] = None,
        max_steps: Optional[int] = None,
        ui_context: Optional[Dict[str, Any]] = None,
        *,
        regenerate: bool = False,
        truncate_to_user_turn: Optional[int] = None,
        raise_on_error: bool = False,
    ) -> Iterator[Dict[str, Any]]:
        prev_history_snapshot = list(self.chat_history)
        committed = False
        try:
            raw_state = self._read_shared()
            state = apply_fog_of_war(raw_state, raw_state.player_id)
            eid = target_empire_id or state.player_id or "0"
            if eid not in state.empires:
                eid = state.player_id or "0"
            bi = self.bridge.bridge_info() if hasattr(self.bridge, "bridge_info") else {}
            eff_mode = self.effective_session_mode(bi)
            active_tools = LIVE_COMMAND_TOOLS if eff_mode == "live_command" else REVIEW_TOOLS
            effective_max_steps = max_steps if max_steps is not None else (6 if eff_mode == "live_command" else 4)

            ctx_line = ""
            if ui_context:
                ctx_line = f"\n用户当前打开的子窗口上下文：{json.dumps(ui_context, ensure_ascii=False)}"

            if truncate_to_user_turn is not None and truncate_to_user_turn >= 0:
                seen_u = 0
                cut_idx = len(self.chat_history)
                for idx, h in enumerate(self.chat_history):
                    if h.get("role") == "user":
                        if seen_u == truncate_to_user_turn:
                            cut_idx = idx
                            break
                        seen_u += 1
                self.chat_history = self.chat_history[:cut_idx]

            if regenerate:
                while self.chat_history and self.chat_history[-1].get("role") == "assistant":
                    self.chat_history.pop()
                if self.chat_history and self.chat_history[-1].get("role") == "user":
                    user_message = str(self.chat_history[-1].get("content") or user_message)
                elif user_message:
                    self.chat_history.append({"role": "user", "content": user_message})
                else:
                    raise RuntimeError("没有可重新生成的上一条用户消息。")
            else:
                self.chat_history.append({"role": "user", "content": user_message})

            user_turn_index = max(0, sum(1 for h in self.chat_history if h.get("role") == "user") - 1)
            campaign_id = derive_campaign_id(raw_state, eid)
            try:
                self.journal.record_snapshot(raw_state, eid)
                if not regenerate:
                    self.journal.record_user_intent(campaign_id, sanitize_ai_reply(user_message))
            except Exception:
                pass
            client = self._get_client()

            tool_traces: List[Dict[str, Any]] = []
            action_results: List[Dict[str, Any]] = []

            briefing = build_strategic_briefing(
                raw_state,
                state,
                eid,
                knowledge=self.knowledge,
                guard=self.guard,
                bridge_info=bi,
                journal=self.journal,
                lang=self.ui_language,
                session_mode=eff_mode,
            )

            mode_label = (
                "offline_advisor"
                if not client.config.is_configured()
                else f"llm:{client.config.provider}:{client.config.model}"
            )
            yield {
                "type": "meta",
                "mode": mode_label,
                "session_mode": eff_mode,
                "briefing_tokens": briefing["token_estimate"],
                "target_empire_id": eid,
                "provider": client.config.provider,
                "model": client.config.model,
                "user_turn_index": user_turn_index,
            }

            if not client.config.is_configured():
                t0 = time.monotonic()
                reply = self._offline_briefing(raw_state, eid, user_message, tool_traces)
                for idx, tr in enumerate(tool_traces):
                    cid = f"offline_{idx}"
                    yield {
                        "type": "tool_start",
                        "step": 1,
                        "call_id": cid,
                        "tool": tr["tool"],
                        "args": tr.get("args") or {},
                    }
                    yield {
                        "type": "tool_end",
                        "step": 1,
                        "call_id": cid,
                        "tool": tr["tool"],
                        "args": tr.get("args") or {},
                        "summary": tr.get("summary") or "",
                        "result_preview": "",
                        "duration_ms": 1,
                        "circuit_breaker": False,
                    }
                yield {"type": "answer_delta", "step": 1, "text": reply}
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                self.chat_history.append({"role": "assistant", "content": reply})
                committed = True
                yield {
                    "type": "done",
                    "reply": reply,
                    "thinking": "",
                    "thinking_ms": elapsed_ms,
                    "mode": "offline_advisor",
                    "session_mode": eff_mode,
                    "briefing_tokens": briefing["token_estimate"],
                    "target_empire_id": eid,
                    "user_turn_index": user_turn_index,
                    "tool_traces": tool_traces,
                    "actions": action_results,
                    "pending_actions": [p.as_dict() for p in self.pending_actions.values()],
                }
                return

            playbook_block = compile_playbook_prompt(self.playbooks_enabled, self.ui_language)
            intent_lines = []
            try:
                for it in self.journal.load_user_intents(campaign_id, limit=6):
                    intent_lines.append(f"- {sanitize_ai_reply(it.get('text') or '')}")
            except Exception:
                pass
            intent_block = (
                "\n\n用户近期意图备忘（已脱敏易变数值）：\n" + "\n".join(intent_lines)
                if intent_lines
                else ""
            )

            lang_rule = (
                "Respond clearly and concisely in English using clean Markdown."
                if self.ui_language.startswith("en")
                else "用清晰简洁的中文（合理使用 Markdown 标题、表格、加粗或列表）向用户汇报依据、战略权衡、已执行/待确认操作与潜在风险。"
            )
            mode_rules = (
                "当前为【离线复盘与战略讨论模式】（游戏未启动）：\n"
                "- 下方《战略态势简报》已完整预注入帝国身份、经济贸易安全、殖民地、在研科技、内阁议程百分比、巨构/环世界与附近未殖民宜居星球空间索引（含方位与跳数）、外交情报与近期变化。\n"
                "- **请优先直接基于简报回答讨论（目标 0–2 次工具调用）！** 不要为了查基础信息去挨个枚举星系；仅在简报未覆盖某个具体细节、事件脚本或 Wiki 机制时再精准调用工具。\n"
                "- 不要尝试执行游戏内变更操作。"
                if eff_mode == "review"
                else "当前为【实时指挥模式】（游戏运行中）：\n"
                "- 下方《战略态势简报》已完整预注入基础总览，请勿重复拉取基础信息。\n"
                "- 需要操作游戏时直接调用玩家合法的原生指令工具；高风险或破坏性动作（及未知 Mod 事件）会自动暂停并等待玩家批准。"
            )
            system_prompt = (
                f"你是《群星》（Stellaris v4.6.2，macOS 原生注入桥）的最高帝国战略议会 AI。\n"
                f"用户执政方针：{self.doctrine.doctrine_text}\n"
                f"当前托管执行模式：{self.doctrine.execution_mode}\n"
                f"已委托托管的电脑帝国：{json.dumps(self.doctrine.managed_ai_empires, ensure_ascii=False)}"
                f"{ctx_line}\n\n"
                f"{mode_rules}\n"
                "通用铁律：\n"
                "1. 严格遵守玩家可见视角，绝不猜测未探索星系、未建交帝国或隐藏事件计时器。\n"
                "2. 提出建设、卖矿、殖民或附庸方案时，务必核对下方简报里的月结贸易安全、思潮/政体限制与帝国规模成本。\n"
                "3. 若发现启动台本身有 bug 或功能缺失，可用 `inspect_console_code` / `search_console_code` + `propose_self_evolution` 提交 diff 提议等待批准。\n"
                f"4. {lang_rule}\n\n"
                f"{briefing['text']}"
                + intent_block
                + (f"\n\n{playbook_block}" if playbook_block else "")
            )

            messages: List[Dict[str, Any]] = [{"role": "system", "content": system_prompt}]
            for h in self.chat_history[-10:]:
                messages.append(h)

            final_text = ""
            thinking_chunks: List[str] = []
            t_start = time.monotonic()
            seen_calls: set[tuple[str, str]] = set()
            tool_counts: Dict[str, int] = {}
            total_tool_calls = 0
            MAX_TOTAL_TOOLS = 10
            MAX_SYSTEM_DETAILS = 4

            def _run_llm_turn(step_num: int, turn_tools: Optional[List[Dict[str, Any]]]) -> Iterator[Dict[str, Any]]:
                if hasattr(client, "chat_stream"):
                    for ev in client.chat_stream(messages, tools=turn_tools):
                        etype = ev.get("type")
                        if etype == "thinking_delta":
                            txt = str(ev.get("text") or "")
                            if txt:
                                thinking_chunks.append(txt)
                                yield {"type": "thinking_delta", "step": step_num, "text": txt}
                        elif etype == "content_delta":
                            txt = str(ev.get("text") or "")
                            if txt:
                                yield {"type": "answer_delta", "step": step_num, "text": txt}
                        elif etype == "response":
                            yield ev
                else:
                    resp = client.chat(messages, tools=turn_tools)
                    th = str(getattr(resp, "thinking", "") or "")
                    if th:
                        thinking_chunks.append(th)
                        yield {"type": "thinking_delta", "step": step_num, "text": th}
                    if resp.content and not resp.tool_calls:
                        yield {"type": "answer_delta", "step": step_num, "text": str(resp.content)}
                    yield {"type": "response", "response": resp}

            for step_idx in range(1, effective_max_steps + 1):
                resp = None
                step_answer_chunks: List[str] = []
                for ev in _run_llm_turn(step_idx, active_tools):
                    if ev.get("type") == "response":
                        resp = ev["response"]
                    else:
                        if ev.get("type") == "answer_delta":
                            step_answer_chunks.append(str(ev.get("text") or ""))
                        yield ev

                if resp is None:
                    final_text = "".join(step_answer_chunks).strip() or "已完成分析。"
                    break

                if not resp.tool_calls:
                    final_text = (resp.content or "".join(step_answer_chunks)).strip() or "已完成分析。"
                    break

                if step_answer_chunks:
                    commentary = "".join(step_answer_chunks)
                    if commentary.strip():
                        yield {"type": "step_commentary_reset", "step": step_idx, "text": commentary}

                messages.append(resp.raw_message or {"role": "assistant", "content": resp.content})
                for tc in resp.tool_calls:
                    canon_args = json.dumps(tc.arguments or {}, ensure_ascii=False, sort_keys=True)
                    call_sig = (tc.name, canon_args)
                    cur_count = tool_counts.get(tc.name, 0)
                    yield {
                        "type": "tool_start",
                        "step": step_idx,
                        "call_id": tc.id,
                        "tool": tc.name,
                        "args": tc.arguments or {},
                    }
                    t_tool = time.monotonic()
                    is_cb = False
                    acts: List[Dict[str, Any]] = []

                    # Circuit breakers against duplicate & thrashing tool loops
                    if call_sig in seen_calls:
                        result: Any = {"notice": "本轮已调用过完全相同的工具参数，请直接使用已有结果并给出分析结论。"}
                        is_cb = True
                    elif total_tool_calls >= MAX_TOTAL_TOOLS:
                        result = {"notice": f"本轮已达到工具调用上限（{MAX_TOTAL_TOOLS} 次），请停止继续查表并立刻基于已有信息给出完整战略建议。"}
                        is_cb = True
                    elif tc.name == "get_system_detail" and cur_count >= MAX_SYSTEM_DETAILS:
                        result = {"notice": f"单轮最多查看 {MAX_SYSTEM_DETAILS} 个星系详情，其余星系与附近宜居球已在预注入简报或 search_known_systems 中列出，请直接综合回答。"}
                        is_cb = True
                    else:
                        seen_calls.add(call_sig)
                        tool_counts[tc.name] = cur_count + 1
                        total_tool_calls += 1
                        result, acts = self._run_tool(tc.name, tc.arguments, eid)
                        action_results.extend(acts)
                        tool_traces.append(
                            {
                                "tool": tc.name,
                                "args": tc.arguments,
                                "summary": _summarize_tool_result(tc.name, result),
                            }
                        )

                    duration_ms = int((time.monotonic() - t_tool) * 1000)
                    summary = (
                        str(result.get("notice") or "已去重熔断")
                        if is_cb and isinstance(result, dict)
                        else _summarize_tool_result(tc.name, result)
                    )
                    preview = json.dumps(result, ensure_ascii=False)[:600]
                    for act_out in acts:
                        yield {
                            "type": "action",
                            "action": act_out,
                            "pending_actions": [p.as_dict() for p in self.pending_actions.values()],
                        }
                    yield {
                        "type": "tool_end",
                        "step": step_idx,
                        "call_id": tc.id,
                        "tool": tc.name,
                        "args": tc.arguments or {},
                        "summary": summary,
                        "result_preview": preview,
                        "duration_ms": duration_ms,
                        "circuit_breaker": is_cb,
                    }

                    tool_text = json.dumps(result, ensure_ascii=False)[:6000]
                    if eff_mode == "live_command":
                        try:
                            cur_raw = self._read_shared()
                            cur_masked = apply_fog_of_war(cur_raw, cur_raw.player_id)
                            att = build_attention_snapshot(cur_masked, self.bridge, knowledge=self.knowledge, guard=self.guard, empire_id=eid)
                            note = format_attention_note(att)
                            if note:
                                tool_text = f"{tool_text}\n\n{note}"
                        except Exception:
                            pass
                    tool_msg: Dict[str, Any] = {
                        "role": "tool",
                        "tool_call_id": tc.id,
                        "name": tc.name,
                        "content": tool_text,
                    }
                    if getattr(tc, "provider_call_id", ""):
                        tool_msg["gemini_call_id"] = tc.provider_call_id
                    messages.append(tool_msg)
            else:
                # Guaranteed Final Synthesis (no more dead-end max-step error message!)
                synth_note = (
                    "Stop calling tools now. Synthesize a clear, direct, structured final answer using all pre-injected briefing data and tool results gathered above."
                    if self.ui_language.startswith("en")
                    else "请立即停止调用工具，直接结合上方预注入《战略态势简报》与已查询到的全部工具结果，给出清晰、有条理的最终战略分析与建议。"
                )
                messages.append({"role": "user", "content": synth_note})
                synth_resp = None
                synth_chunks: List[str] = []
                for ev in _run_llm_turn(effective_max_steps + 1, None):
                    if ev.get("type") == "response":
                        synth_resp = ev["response"]
                    else:
                        if ev.get("type") == "answer_delta":
                            synth_chunks.append(str(ev.get("text") or ""))
                        yield ev
                final_text = (
                    ((synth_resp.content if synth_resp else "") or "".join(synth_chunks)).strip()
                    or "已汇总当前简报与工具结果，请查看上方轨迹。"
                )

            thinking_ms = int((time.monotonic() - t_start) * 1000)
            self.chat_history.append({"role": "assistant", "content": final_text})
            committed = True
            yield {
                "type": "done",
                "reply": final_text,
                "thinking": "".join(thinking_chunks),
                "thinking_ms": thinking_ms,
                "mode": mode_label,
                "session_mode": eff_mode,
                "briefing_tokens": briefing["token_estimate"],
                "target_empire_id": eid,
                "user_turn_index": user_turn_index,
                "tool_traces": tool_traces,
                "actions": action_results,
                "pending_actions": [p.as_dict() for p in self.pending_actions.values()],
            }
        except Exception as exc:
            self.chat_history[:] = prev_history_snapshot
            if raise_on_error:
                raise
            err_str = str(exc)
            yield {
                "type": "error",
                "error": err_str,
                "hint": _friendly_error_hint(err_str),
            }
        finally:
            if not committed:
                self.chat_history[:] = prev_history_snapshot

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
            f"【离线参谋简报 · {emp.name} · {state.date}】",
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
            lines.append("▸ 已建交电脑帝国：")
            for ai in ais[:4]:
                pwr = f"军力 {ai['military_power']}" if ai["military_power"] is not None else f"相对军力 {ai['relative_military']}"
                lines.append(
                    f"   - {ai['name']}（{ai['behavior']}，情报 {ai['intel']}）{pwr}，威胁度 {ai['threat_score']}"
                )
        if emp.active_events:
            lines.append(f"▸ 待关注线索（POI）：{len(emp.active_events)} 项")

        return "\n".join(lines)


Tuple_Dict_Events = Any


def _summarize_tool_result(tool_name: str, result: Any) -> str:
    if isinstance(result, dict):
        if "error" in result:
            return f"错误: {result['error']}"
        if tool_name == "get_live_clock_and_schedule":
            ag = (result.get("council_agenda") or {})
            return (
                f"议程 {ag.get('agenda_label') or '无'} ({ag.get('progress', 0)}%), "
                f"局势 {len(result.get('situations', []))}, 待办外交 {len(result.get('incoming_actions', []))}, "
                f"队列 {len(result.get('build_queues', []))}"
            )
        if tool_name == "control_game_clock":
            return f"{result.get('status')}: {result.get('detail') or result.get('synced_via') or ''}"
        if tool_name == "get_system_detail":
            return f"星系 {result.get('name', result.get('id', ''))}"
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
