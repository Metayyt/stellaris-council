"""SQLite campaign journal: snapshot diffs, detected events, and sanitized intents.

Tracks meaningful campaign deltas across snapshots without leaking volatile
numeric claims back into LLM system prompts.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .models import GameState

DEFAULT_JOURNAL_PATH = Path.home() / ".config" / "stellaris-council" / "campaign_journal.sqlite3"

_VOLATILE_NUMBER_PATTERNS = (
    # Resource / fleet / pop numeric claims (e.g. "能量 1234", "energy: 500", "军力 12,345", "1234.5/月")
    re.compile(
        r"(?i)(能量|矿物|合金|消费品|凝聚力|科研|食物|贸易|影响力|舰队|军力|人口|库存|"
        r"energy|minerals|alloys|consumer_goods|unity|food|influence|trade|research|fleet\s*power|military\s*power|stockpile|balance)"
        r"\s*[:：=约]?\s*[+\-]?\d[\d,.]*(?:\s*(?:k|m|/|月|per\s*month))?",
    ),
    # Bare signed monthly rates like "+45.2" or "-12"
    re.compile(r"(?<!\w)[+\-]\d[\d,.]*(?:/月|/mo)?(?!\w)"),
    # Standalone large counts (>= 3 digits) that are likely volatile telemetry
    re.compile(r"(?<!\d)\d{3,}(?:[.,]\d+)?(?!\d)"),
)


def sanitize_ai_reply(text: str) -> str:
    """Strip volatile numeric claims from persisted AI notes so stale numbers aren't replayed."""
    if not text:
        return ""
    cleaned = str(text)
    for pat in _VOLATILE_NUMBER_PATTERNS:
        cleaned = pat.sub("[redacted]", cleaned)
    # Collapse repeated redactions cleanly
    cleaned = re.sub(r"(?:\[redacted\]\s*){2,}", "[redacted] ", cleaned)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned


def derive_campaign_id(state: GameState, empire_id: Optional[str] = None) -> str:
    eid = str(empire_id or state.player_id or "0")
    emp = state.empires.get(eid)
    name = (emp.name if emp else "campaign").strip()
    safe_name = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+", "_", name).strip("_") or "campaign"
    return f"{eid}:{safe_name}"


def _build_lightweight_snapshot(state: GameState, eid: str) -> Dict[str, Any]:
    emp = state.empires.get(eid)
    wars: Dict[str, str] = {}
    for idx, w in enumerate(state.wars or []):
        if not isinstance(w, dict):
            continue
        wid = str(w.get("id") or idx)
        attackers = [str(x) for x in (w.get("attackers") or [])]
        defenders = [str(x) for x in (w.get("defenders") or [])]
        if eid in attackers or eid in defenders:
            wars[wid] = str(w.get("name") or wid)

    if emp is None:
        return {
            "wars": wars,
            "techs": [],
            "traditions": [],
            "perks": [],
            "deficits": [],
            "colonies": {},
            "relics": [],
            "deals": {},
            "leaders": {},
            "ruler_id": "",
        }

    deficits = sorted(
        k for k, v in (emp.monthly_balance or {}).items() if isinstance(v, (int, float)) and float(v) < 0.0
    )
    colonies = {pid: p.name for pid, p in sorted(emp.planets.items())}
    deals: Dict[str, str] = {}
    for td_id, td in sorted((state.trade_deals or {}).items()):
        cp = td.counterparty_for(eid)
        if cp is not None:
            deals[str(td_id)] = str(cp)

    leaders: Dict[str, str] = {}
    ruler_id = ""
    for ld in emp.leaders or []:
        if not isinstance(ld, dict):
            continue
        lid = str(ld.get("id") or ld.get("name") or "")
        if not lid:
            continue
        leaders[lid] = f"{ld.get('name') or lid} ({ld.get('class') or ''})"
        if ld.get("is_ruler"):
            ruler_id = lid

    return {
        "wars": wars,
        "techs": sorted(set(emp.researched_techs or [])),
        "traditions": sorted(set(emp.traditions or [])),
        "perks": sorted(set(emp.ascension_perks or [])),
        "deficits": deficits,
        "colonies": colonies,
        "relics": sorted(set(emp.relics or [])),
        "deals": deals,
        "leaders": leaders,
        "ruler_id": ruler_id,
    }


def _diff_snapshots(
    prev: Dict[str, Any], cur: Dict[str, Any]
) -> List[Tuple[str, str, Dict[str, Any]]]:
    """Return list of (kind, summary, detail_dict) detected events."""
    events: List[Tuple[str, str, Dict[str, Any]]] = []

    # Wars
    p_wars, c_wars = prev.get("wars") or {}, cur.get("wars") or {}
    for wid, wname in c_wars.items():
        if wid not in p_wars:
            events.append(("war_started", f"战争爆发: {wname}", {"war_id": wid, "name": wname}))
    for wid, wname in p_wars.items():
        if wid not in c_wars:
            events.append(("war_ended", f"战争结束: {wname}", {"war_id": wid, "name": wname}))

    # Techs
    for tech in sorted(set(cur.get("techs") or []) - set(prev.get("techs") or [])):
        events.append(("tech_completed", f"科技完成: {tech}", {"tech": tech}))

    # Traditions
    for trad in sorted(set(cur.get("traditions") or []) - set(prev.get("traditions") or [])):
        events.append(("tradition_adopted", f"传统采纳: {trad}", {"tradition": trad}))

    # Ascension perks
    for perk in sorted(set(cur.get("perks") or []) - set(prev.get("perks") or [])):
        events.append(("perk_chosen", f"飞升点选: {perk}", {"perk": perk}))

    # Deficit flips
    p_def, c_def = set(prev.get("deficits") or []), set(cur.get("deficits") or [])
    for res in sorted(c_def - p_def):
        events.append(("deficit_flipped", f"资源转入赤字: {res}", {"resource": res, "state": "deficit"}))
    for res in sorted(p_def - c_def):
        events.append(("deficit_flipped", f"资源摆脱赤字: {res}", {"resource": res, "state": "surplus"}))

    # Colonies
    p_col, c_col = prev.get("colonies") or {}, cur.get("colonies") or {}
    for pid, pname in c_col.items():
        if pid not in p_col:
            events.append(("colony_gained", f"获得殖民地: {pname}", {"planet_id": pid, "name": pname}))
    for pid, pname in p_col.items():
        if pid not in c_col:
            events.append(("colony_lost", f"失去殖民地: {pname}", {"planet_id": pid, "name": pname}))

    # Relics
    for rel in sorted(set(cur.get("relics") or []) - set(prev.get("relics") or [])):
        events.append(("relic_gained", f"获得遗珍: {rel}", {"relic": rel}))

    # Trade deals
    p_deals, c_deals = prev.get("deals") or {}, cur.get("deals") or {}
    for did, cp in c_deals.items():
        if did not in p_deals:
            events.append(("deal_added", f"新增贸易协定 #{did} (对象 {cp})", {"deal_id": did, "counterparty": cp}))
    for did, cp in p_deals.items():
        if did not in c_deals:
            events.append(("deal_removed", f"移除贸易协定 #{did} (对象 {cp})", {"deal_id": did, "counterparty": cp}))

    # Leaders & ruler
    p_ld, c_ld = prev.get("leaders") or {}, cur.get("leaders") or {}
    for lid, label in c_ld.items():
        if lid not in p_ld:
            events.append(("leader_changed", f"新增领袖: {label}", {"leader_id": lid, "change": "added", "label": label}))
    for lid, label in p_ld.items():
        if lid not in c_ld:
            events.append(("leader_changed", f"领袖离任: {label}", {"leader_id": lid, "change": "removed", "label": label}))
    p_ruler, c_ruler = str(prev.get("ruler_id") or ""), str(cur.get("ruler_id") or "")
    if p_ruler != c_ruler and (p_ruler or c_ruler):
        events.append(
            (
                "leader_changed",
                f"统治者更替: {c_ld.get(c_ruler, c_ruler or '无')}",
                {"leader_id": c_ruler, "change": "ruler_changed", "previous": p_ruler},
            )
        )

    return events


class CampaignJournal:
    """Persistent SQLite journal tracking campaign deltas and user intent notes."""

    def __init__(self, db_path: Optional[Path | str] = None) -> None:
        if db_path is None:
            resolved = DEFAULT_JOURNAL_PATH
            resolved.parent.mkdir(parents=True, exist_ok=True)
            self.db_path = str(resolved)
            self._memory_conn: Optional[sqlite3.Connection] = None
        elif str(db_path) == ":memory:":
            self.db_path = ":memory:"
            self._memory_conn = sqlite3.connect(":memory:", check_same_thread=False)
            self._memory_conn.row_factory = sqlite3.Row
        else:
            p = Path(db_path).expanduser()
            p.parent.mkdir(parents=True, exist_ok=True)
            self.db_path = str(p)
            self._memory_conn = None
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        if self._memory_conn is not None:
            return self._memory_conn
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _close_if_needed(self, conn: sqlite3.Connection) -> None:
        if self._memory_conn is None:
            conn.close()

    def _init_schema(self) -> None:
        conn = self._connect()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    campaign_id TEXT NOT NULL,
                    date TEXT NOT NULL,
                    tick INTEGER NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_snapshots_campaign ON snapshots(campaign_id, id DESC);

                CREATE TABLE IF NOT EXISTS deltas (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    campaign_id TEXT NOT NULL,
                    date TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    detail_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_deltas_campaign ON deltas(campaign_id, id DESC);

                CREATE TABLE IF NOT EXISTS intents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    campaign_id TEXT NOT NULL,
                    text TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_intents_campaign ON intents(campaign_id, id DESC);
                """
            )
            conn.commit()
        finally:
            self._close_if_needed(conn)

    def record_snapshot(
        self, state: GameState, empire_id: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        """Persist a lightweight snapshot and return newly detected deltas."""
        eid = str(empire_id or state.player_id or "0")
        campaign_id = derive_campaign_id(state, eid)
        snap = _build_lightweight_snapshot(state, eid)
        payload_json = json.dumps(snap, ensure_ascii=False, sort_keys=True)
        now = time.time()

        conn = self._connect()
        new_deltas: List[Dict[str, Any]] = []
        try:
            row = conn.execute(
                "SELECT date, payload_json FROM snapshots WHERE campaign_id = ? ORDER BY id DESC LIMIT 1",
                (campaign_id,),
            ).fetchone()

            if row is not None and row["date"] == (state.date or "") and row["payload_json"] == payload_json:
                return []

            prev_snap: Optional[Dict[str, Any]] = None
            if row is not None:
                try:
                    prev_snap = json.loads(row["payload_json"])
                except Exception:
                    prev_snap = None

            conn.execute(
                "INSERT INTO snapshots (campaign_id, date, tick, payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (campaign_id, state.date or "", int(state.tick or 0), payload_json, now),
            )

            if prev_snap is not None:
                for kind, summary, detail in _diff_snapshots(prev_snap, snap):
                    detail_json = json.dumps(detail, ensure_ascii=False, sort_keys=True)
                    cur = conn.execute(
                        "INSERT INTO deltas (campaign_id, date, kind, summary, detail_json, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?)",
                        (campaign_id, state.date or "", kind, summary, detail_json, now),
                    )
                    new_deltas.append(
                        {
                            "id": cur.lastrowid,
                            "campaign_id": campaign_id,
                            "date": state.date or "",
                            "kind": kind,
                            "summary": summary,
                            "detail": detail,
                            "created_at": now,
                        }
                    )
            conn.commit()
        finally:
            self._close_if_needed(conn)
        return new_deltas

    def recent_deltas(
        self, campaign_id: Optional[str] = None, limit: int = 30
    ) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            lim = max(1, min(200, int(limit)))
            if campaign_id:
                rows = conn.execute(
                    "SELECT id, campaign_id, date, kind, summary, detail_json, created_at "
                    "FROM deltas WHERE campaign_id = ? ORDER BY id DESC LIMIT ?",
                    (campaign_id, lim),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, campaign_id, date, kind, summary, detail_json, created_at "
                    "FROM deltas ORDER BY id DESC LIMIT ?",
                    (lim,),
                ).fetchall()
            out: List[Dict[str, Any]] = []
            for r in rows:
                try:
                    detail = json.loads(r["detail_json"])
                except Exception:
                    detail = {}
                out.append(
                    {
                        "id": r["id"],
                        "campaign_id": r["campaign_id"],
                        "date": r["date"],
                        "kind": r["kind"],
                        "summary": r["summary"],
                        "detail": detail,
                        "created_at": r["created_at"],
                    }
                )
            return out
        finally:
            self._close_if_needed(conn)

    def record_user_intent(self, campaign_id: str, text: str) -> None:
        cleaned = (text or "").strip()
        if not cleaned:
            return
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO intents (campaign_id, text, created_at) VALUES (?, ?, ?)",
                (str(campaign_id), cleaned[:500], time.time()),
            )
            conn.commit()
        finally:
            self._close_if_needed(conn)

    def load_user_intents(self, campaign_id: str, limit: int = 12) -> List[Dict[str, Any]]:
        conn = self._connect()
        try:
            lim = max(1, min(50, int(limit)))
            rows = conn.execute(
                "SELECT id, campaign_id, text, created_at FROM intents "
                "WHERE campaign_id = ? ORDER BY id DESC LIMIT ?",
                (str(campaign_id), lim),
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "campaign_id": r["campaign_id"],
                    "text": r["text"],
                    "created_at": r["created_at"],
                }
                for r in rows
            ]
        finally:
            self._close_if_needed(conn)
