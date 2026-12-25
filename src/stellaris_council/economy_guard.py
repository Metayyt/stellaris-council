"""Monthly-tick trade-deal & resource safety guard.

Stellaris recalculates budgets and cancels diplomatic trade deals on the monthly
tick. Because mid-month actions (building queues, edicts, market sells, policy
shifts, fleet reinforcement) spend stockpiles or alter upkeep *before* the next
monthly budget snapshot refreshes, a naive LLM can accidentally drain a resource
promised in an active trade deal and break the deal.

This module tracks:
  1. All active recurring monthly outflows from ``state.trade_deals`` per empire.
  2. An in-month ``UnrefreshedSpendLedger`` keyed by ``(empire_id, YYYY.MM)``
     that resets automatically when the save date's month advances.
  3. Safe reserve floors and spendable headroom per resource.
  4. Hard pre-execution blocking for any action that would endanger a trade deal
     or push a critical resource below its bankruptcy safety buffer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .models import Action, Empire, GameState

RARE_RESOURCES = {
    "volatile_motes",
    "exotic_gases",
    "rare_crystals",
    "living_metal",
    "sr_living_metal",
    "zro",
    "sr_zro",
    "dark_matter",
    "sr_dark_matter",
    "nanites",
    "minor_artifacts",
    "astral_threads",
}

# Conservative heuristic costs for pre-flight safety estimation when the engine
# hasn't refreshed the monthly ledger yet.
ESTIMATED_BUILDING_COST: Dict[str, float] = {"minerals": 400.0}
ESTIMATED_BUILDING_UPKEEP: Dict[str, float] = {"energy": -2.0}
ESTIMATED_DISTRICT_COST: Dict[str, float] = {"minerals": 300.0}
ESTIMATED_DISTRICT_UPKEEP: Dict[str, float] = {"energy": -1.0}
ESTIMATED_EDICT_UPKEEP: Dict[str, float] = {"unity": -15.0}


def _month_key(date_str: str) -> str:
    parts = date_str.split(".")
    if len(parts) >= 2:
        return f"{parts[0]}.{parts[1]}"
    return date_str or "unknown"


@dataclass
class SpendEntry:
    upfront_cost: Dict[str, float] = field(default_factory=dict)
    monthly_delta: Dict[str, float] = field(default_factory=dict)


@dataclass
class GuardVerdict:
    allowed: bool
    risk_level: str  # "safe" | "caution" | "blocked"
    reason: str
    endangered_deals: List[str] = field(default_factory=list)
    estimated_cost: Dict[str, float] = field(default_factory=dict)
    estimated_monthly_delta: Dict[str, float] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "allowed": self.allowed,
            "risk_level": self.risk_level,
            "reason": self.reason,
            "endangered_deals": list(self.endangered_deals),
            "estimated_cost": dict(self.estimated_cost),
            "estimated_monthly_delta": dict(self.estimated_monthly_delta),
        }


class EconomyAndTradeGuard:
    """Protects active monthly trade deals across mid-month unrefreshed spends."""

    def __init__(self) -> None:
        # (empire_id, YYYY.MM) -> SpendEntry
        self._ledger: Dict[Tuple[str, str], SpendEntry] = {}

    def _entry_for(self, empire_id: str, date_str: str) -> SpendEntry:
        key = (empire_id, _month_key(date_str))
        # Prune stale months for this empire when the month ticks over
        stale = [k for k in self._ledger if k[0] == empire_id and k[1] != key[1]]
        for k in stale:
            del self._ledger[k]
        return self._ledger.setdefault(key, SpendEntry())

    def record_action_spend(
        self,
        empire_id: str,
        date_str: str,
        upfront_cost: Dict[str, float],
        monthly_delta: Dict[str, float],
    ) -> None:
        entry = self._entry_for(empire_id, date_str)
        for res, amt in upfront_cost.items():
            if amt > 0:
                entry.upfront_cost[res] = entry.upfront_cost.get(res, 0.0) + float(amt)
        for res, delta in monthly_delta.items():
            if delta != 0:
                entry.monthly_delta[res] = entry.monthly_delta.get(res, 0.0) + float(delta)

    def committed_trade_outflows(
        self, state: GameState, empire_id: str
    ) -> Tuple[Dict[str, float], Dict[str, List[str]]]:
        """Return (total_outflow_by_res, deal_ids_by_res) for active trade deals."""
        totals: Dict[str, float] = {}
        deals_by_res: Dict[str, List[str]] = {}
        for td_id, td in state.trade_deals.items():
            outflow = td.outflow_for(empire_id)
            for res, amt in outflow.items():
                if amt > 0:
                    totals[res] = totals.get(res, 0.0) + float(amt)
                    deals_by_res.setdefault(res, []).append(td_id)
        return totals, deals_by_res

    def minimum_safe_reserve(
        self, resource: str, committed_outflow: float, projected_monthly_net: float
    ) -> float:
        """Compute minimum stockpile buffer before a resource risks breaking deals."""
        deficit = max(0.0, -projected_monthly_net)
        if committed_outflow > 0:
            floor = 15.0 if (resource in RARE_RESOURCES or resource == "alloys") else 50.0
            return max(3.0 * committed_outflow, 2.0 * deficit + committed_outflow, floor)
        if deficit > 0:
            return max(2.0 * deficit, 10.0)
        return 0.0

    def report(self, state: GameState, empire_id: Optional[str] = None) -> Dict[str, Any]:
        eid = empire_id or state.player_id or ""
        empire = state.empires.get(eid)
        if empire is None:
            return {"empire_id": eid, "error": f"unknown empire {eid!r}", "resources": {}, "deals": [], "alerts": []}

        entry = self._entry_for(eid, state.date)
        outflows, deals_by_res = self.committed_trade_outflows(state, eid)

        all_res = sorted(
            set(empire.stockpiles.keys())
            | set(empire.monthly_balance.keys())
            | set(empire.resources.keys())
            | set(outflows.keys())
            | set(entry.upfront_cost.keys())
        )

        resources_report: Dict[str, Dict[str, Any]] = {}
        alerts: List[Dict[str, Any]] = []
        for res in all_res:
            stock = float(empire.stockpiles.get(res, 0.0))
            base_net = float(empire.monthly_balance.get(res, empire.resources.get(res, 0.0)))
            spent = float(entry.upfront_cost.get(res, 0.0))
            delta = float(entry.monthly_delta.get(res, 0.0))
            eff_stock = stock - spent
            proj_net = base_net + delta
            committed = float(outflows.get(res, 0.0))
            min_res = self.minimum_safe_reserve(res, committed, proj_net)
            spendable = max(0.0, eff_stock - min_res)
            months_to_zero: Optional[float] = None
            if proj_net < -0.01:
                months_to_zero = round(max(0.0, eff_stock) / abs(proj_net), 1)

            status = "safe"
            if committed > 0 and eff_stock < min_res:
                status = "danger"
                alerts.append(
                    {
                        "severity": "danger",
                        "resource": res,
                        "message": f"{res} 有效库存 {eff_stock:.1f} 低于贸易协定安全底线 {min_res:.1f}（月流出承诺 {committed:.1f}）",
                        "deals": deals_by_res.get(res, []),
                    }
                )
            elif proj_net < 0 and eff_stock + proj_net * 2 < 0:
                status = "warning"
                alerts.append(
                    {
                        "severity": "warning",
                        "resource": res,
                        "message": f"{res} 当前月净值 {proj_net:.1f} 为负，预计 {months_to_zero} 个月后耗尽",
                        "deals": deals_by_res.get(res, []),
                    }
                )
            elif committed > 0 and proj_net < 0:
                status = "caution"
                alerts.append(
                    {
                        "severity": "caution",
                        "resource": res,
                        "message": f"{res} 存在贸易协定月支出 {committed:.1f} 且月净值为负 ({proj_net:.1f})，请避免继续追加消耗",
                        "deals": deals_by_res.get(res, []),
                    }
                )

            resources_report[res] = {
                "resource": res,
                "stockpile": round(stock, 2),
                "mid_month_spent": round(spent, 2),
                "effective_stockpile": round(eff_stock, 2),
                "reported_monthly_net": round(base_net, 2),
                "mid_month_net_delta": round(delta, 2),
                "projected_monthly_net": round(proj_net, 2),
                "committed_trade_outflow": round(committed, 2),
                "endangered_deal_ids": deals_by_res.get(res, []),
                "minimum_safe_reserve": round(min_res, 2),
                "safe_spendable": round(spendable, 2),
                "months_to_zero": months_to_zero,
                "status": status,
            }

        deals_summary: List[Dict[str, Any]] = []
        for td_id, td in state.trade_deals.items():
            cp = td.counterparty_for(eid)
            if cp is None:
                continue
            deals_summary.append(
                {
                    "id": td_id,
                    "counterparty_id": cp,
                    "counterparty_name": state.empires[cp].name if cp in state.empires else cp,
                    "outflow": td.outflow_for(eid),
                    "inflow": td.inflow_for(eid),
                    "date": td.date,
                    "length": td.length,
                }
            )

        return {
            "empire_id": eid,
            "date": state.date,
            "month_key": _month_key(state.date),
            "deals": deals_summary,
            "resources": resources_report,
            "alerts": alerts,
        }

    def estimate_action_impact(
        self, action: Action
    ) -> Tuple[Dict[str, float], Dict[str, float]]:
        """Estimate (upfront_cost, monthly_delta) for one Action."""
        p = action.payload or {}
        if "estimated_cost" in p or "estimated_monthly_delta" in p:
            cost = {str(k): float(v) for k, v in (p.get("estimated_cost") or {}).items()}
            delta = {str(k): float(v) for k, v in (p.get("estimated_monthly_delta") or {}).items()}
            return cost, delta

        kind = action.kind
        if kind == "queue_building":
            return dict(ESTIMATED_BUILDING_COST), dict(ESTIMATED_BUILDING_UPKEEP)
        if kind == "build_amenity":
            return {"minerals": 400.0}, {"energy": -2.0, "consumer_goods": -2.0}
        if kind == "queue_district":
            return dict(ESTIMATED_DISTRICT_COST), dict(ESTIMATED_DISTRICT_UPKEEP)
        if kind in ("add_edict", "toggle_edict"):
            enabling = p.get("enable", True)
            if enabling:
                return {}, dict(ESTIMATED_EDICT_UPKEEP)
            return {}, {}
        if kind == "market_sell":
            res = str(p.get("resource") or "")
            amt = float(p.get("amount") or 0.0)
            if res and amt > 0:
                return {res: amt}, {}
        if kind == "add_monthly_trade":
            res = str(p.get("resource") or "")
            amt = float(p.get("amount") or 0.0)
            if res and amt > 0:
                if p.get("side", "sell") == "sell":
                    return {}, {res: -amt}
        if kind == "reinforce_fleet":
            return {"alloys": float(p.get("estimated_alloys") or 200.0)}, {"energy": -2.0}
        if kind == "enact_decision":
            res = p.get("cost_resource")
            amt = float(p.get("cost_amount") or 0.0)
            if res and amt > 0:
                return {str(res): amt}, {}
        return {}, {}

    def validate_action(self, state: GameState, action: Action) -> GuardVerdict:
        """Check whether executing ``action`` is safe under active trade deals."""
        cost, delta = self.estimate_action_impact(action)
        force_override = bool((action.payload or {}).get("force_override", False))

        # Non-economic control actions always pass
        if not cost and not delta and action.kind not in ("set_policy", "propose_diplomacy"):
            return GuardVerdict(allowed=True, risk_level="safe", reason="无直接资源消耗")

        empire = state.empires.get(action.empire_id)
        if empire is None:
            return GuardVerdict(allowed=True, risk_level="safe", reason="帝国未在快照中找到，跳过资源预估")

        entry = self._entry_for(action.empire_id, state.date)
        outflows, deals_by_res = self.committed_trade_outflows(state, action.empire_id)

        # Policy shift warning when trade commitments exist
        if action.kind == "set_policy":
            policy = str(action.payload.get("policy") or "")
            if policy in ("trade_policy", "economic_policy", "diplomatic_stance") and outflows:
                if not force_override:
                    all_deals = sorted({d for ds in deals_by_res.values() for d in ds})
                    return GuardVerdict(
                        allowed=True,
                        risk_level="caution",
                        reason=f"调整政策 {policy} 可能影响月度资源净值（当前存在 {len(all_deals)} 份贸易协定），请确认不会导致断约",
                        endangered_deals=all_deals,
                        estimated_cost=cost,
                        estimated_monthly_delta=delta,
                    )

        endangered: List[str] = []
        block_reasons: List[str] = []
        caution_reasons: List[str] = []

        # Only enforce hard floor when empire has real stockpile telemetry (live/4.x saves)
        has_stockpiles = bool(empire.stockpiles)
        if has_stockpiles:
            for res in sorted(set(cost.keys()) | set(delta.keys())):
                stock = float(empire.stockpiles.get(res, 0.0))
                spent = float(entry.upfront_cost.get(res, 0.0)) + float(cost.get(res, 0.0))
                base_net = float(empire.monthly_balance.get(res, empire.resources.get(res, 0.0)))
                proj_net = base_net + float(entry.monthly_delta.get(res, 0.0)) + float(delta.get(res, 0.0))
                eff_after = stock - spent
                committed = float(outflows.get(res, 0.0))
                min_res = self.minimum_safe_reserve(res, committed, proj_net)

                if committed > 0 and (eff_after < min_res or (proj_net < 0 and eff_after + proj_net < committed)):
                    endangered.extend(deals_by_res.get(res, []))
                    block_reasons.append(
                        f"{res}: 执行后有效库存预计 {eff_after:.1f} < 贸易安全底线 {min_res:.1f} (月承诺流出 {committed:.1f})"
                    )
                elif eff_after < 0:
                    block_reasons.append(f"{res}: 执行后库存预计透支 ({eff_after:.1f} < 0)")
                elif proj_net < 0 and eff_after + proj_net * 2 < 0:
                    caution_reasons.append(
                        f"{res}: 月净值预计 {proj_net:.1f}，可能于 2 个月内耗尽"
                    )

        endangered = sorted(set(endangered))
        if block_reasons and not force_override:
            return GuardVerdict(
                allowed=False,
                risk_level="blocked",
                reason="；".join(block_reasons),
                endangered_deals=endangered,
                estimated_cost=cost,
                estimated_monthly_delta=delta,
            )
        if caution_reasons or (block_reasons and force_override):
            msg = "；".join(caution_reasons or block_reasons)
            if force_override and block_reasons:
                msg = f"[已人工强制放行] {msg}"
            return GuardVerdict(
                allowed=True,
                risk_level="caution",
                reason=msg,
                endangered_deals=endangered,
                estimated_cost=cost,
                estimated_monthly_delta=delta,
            )
        return GuardVerdict(
            allowed=True,
            risk_level="safe",
            reason="通过月度贸易防断与资源安全校验",
            estimated_cost=cost,
            estimated_monthly_delta=delta,
        )
