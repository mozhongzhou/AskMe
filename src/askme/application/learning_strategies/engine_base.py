"""Deterministic engine base for pluggable learning strategies.

The module-level ``STRATEGY`` tells the host agent *how* to teach; the
``ENGINE`` decides deterministic state transitions, scheduling and UI plan
recommendations.  Engines only use data already persisted by AskMe.
"""
from __future__ import annotations

import json
from typing import Any, Mapping

from ...timeutil import now_iso

STRATEGY_SETTING_KEY = "learning.strategy"
MAX_PLAN_QUESTIONS = 400
MAX_DEPTH = 20


def task_strategy_id(uow, task_id: str) -> str:
    row = uow.query_one(
        "SELECT value_json FROM task_settings WHERE task_id=? AND key='learning.strategy'",
        (task_id,),
    )
    if row is None:
        return "adaptive"
    try:
        val = json.loads(row["value_json"])
    except Exception:
        return "adaptive"
    return str(val) if isinstance(val, str) and val else "adaptive"


def load_task_state(uow, task_id: str, strategy_id: str) -> dict[str, Any]:
    row = uow.query_one(
        "SELECT strategy_id, state_json FROM task_learning_states WHERE task_id=?", (task_id,)
    )
    if row is None or row["strategy_id"] != strategy_id:
        return {}
    try:
        state = json.loads(row["state_json"])
        return state if isinstance(state, dict) else {}
    except Exception:
        return {}


def save_task_state(uow, task_id: str, strategy_id: str, state: Mapping[str, Any], now: str | None = None) -> None:
    now = now or now_iso()
    uow.execute(
        "INSERT INTO task_learning_states(task_id, strategy_id, state_json, updated_at) VALUES (?,?,?,?) "
        "ON CONFLICT(task_id) DO UPDATE SET strategy_id=excluded.strategy_id, state_json=excluded.state_json, updated_at=excluded.updated_at",
        (task_id, strategy_id, json.dumps(dict(state), ensure_ascii=False, sort_keys=True), now),
    )


def load_question_state(uow, question_id: str) -> dict[str, Any] | None:
    row = uow.query_one("SELECT * FROM question_learning_states WHERE question_id=?", (question_id,))
    return dict(row) if row is not None else None


def load_question_data(row: Mapping[str, Any] | None) -> dict[str, Any]:
    if not row:
        return {}
    raw = row.get("strategy_data_json") if hasattr(row, "get") else None
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_question_data(uow, question_id: str, data: Mapping[str, Any]) -> None:
    uow.execute(
        "UPDATE question_learning_states SET strategy_data_json=? WHERE question_id=?",
        (json.dumps(dict(data), ensure_ascii=False, sort_keys=True), question_id),
    )


def question_rows(uow, task_id: str, limit: int | None = MAX_PLAN_QUESTIONS) -> list[dict[str, Any]]:
    """Load at most ``limit`` most-recent questions (bounded for large tasks)."""
    cap = MAX_PLAN_QUESTIONS if limit is None else max(0, min(MAX_PLAN_QUESTIONS, int(limit)))
    if cap <= 0:
        return []
    # Select the most recent cap rows, then return oldest-first for stable plans.
    rows = list(uow.query(
        "SELECT * FROM ("
        "SELECT q.id, q.text, q.status, q.parent_question_id, q.created_at, "
        "q.latest_answer_id, q.activated_at, q.answered_at, "
        "ls.verdict AS learn_verdict, ls.next_move AS learn_next_move, ls.note AS learn_note, "
        "ls.strategy_data_json AS strategy_data_json, ls.updated_at AS learn_updated_at "
        "FROM question_nodes q LEFT JOIN question_learning_states ls ON ls.question_id = q.id "
        "WHERE q.task_id=? ORDER BY q.created_at DESC, q.id DESC LIMIT ?"
        ") sub ORDER BY created_at ASC, id ASC",
        (task_id, cap),
    ))
    return [dict(r) for r in rows]


def prerequisite_rows(uow, task_id: str) -> list[dict[str, Any]]:
    try:
        return [dict(r) for r in uow.query(
            "SELECT * FROM question_prerequisites WHERE task_id=? ORDER BY created_at, id", (task_id,)
        )]
    except Exception:
        return []


def _depth_map(rows: list[dict[str, Any]], prereq_rows: list[dict[str, Any]]) -> dict[str, int]:
    """Iterative depth calculation with a hard MAX_DEPTH cap (no recursion)."""
    parent = {r["id"]: r.get("parent_question_id") for r in rows}
    # If explicit prerequisite rows exist and parent is absent, derive parent from goal -> prerequisite.
    for pr in prereq_rows:
        pid, gid = pr["prerequisite_question_id"], pr["goal_question_id"]
        if parent.get(pid) is None and gid in parent:
            parent[pid] = gid
    depths: dict[str, int] = {}
    for r in rows:
        qid = r["id"]
        if qid in depths:
            continue
        chain: list[str] = []
        seen: set[str] = set()
        cur = qid
        base = 0
        while len(chain) < MAX_DEPTH:
            if cur in depths:
                base = depths[cur]
                break
            if cur in seen:
                break
            seen.add(cur)
            p = parent.get(cur)
            if not p or p not in parent:
                base = 0
                break
            chain.append(cur)
            cur = p
        if len(chain) >= MAX_DEPTH:
            # Hard cap: chain members get depths descending from MAX_DEPTH; cycles stop.
            base = max(0, MAX_DEPTH - len(chain))
        d = min(MAX_DEPTH, base)
        for node in reversed(chain):
            d = min(MAX_DEPTH, d + 1)
            depths[node] = d
        depths.setdefault(qid, d if chain else min(MAX_DEPTH, base))
    return depths


def build_question_items(uow, task_id: str, limit: int | None = MAX_PLAN_QUESTIONS) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows = question_rows(uow, task_id, limit=limit)
    prereqs = prerequisite_rows(uow, task_id)
    depths = _depth_map(rows, prereqs)
    by_goal: dict[str, list[str]] = {}
    by_prereq: dict[str, list[str]] = {}
    for pr in prereqs:
        by_goal.setdefault(pr["goal_question_id"], []).append(pr["prerequisite_question_id"])
        by_prereq.setdefault(pr["prerequisite_question_id"], []).append(pr["goal_question_id"])
    items: list[dict[str, Any]] = []
    for r in rows:
        qid = r["id"]
        data = load_question_data(r)
        items.append({
            "question_id": qid,
            "text": str(r.get("text") or ""),
            "status": r.get("status"),
            "parent_question_id": r.get("parent_question_id"),
            "depth": depths.get(qid, 0),
            "verdict": r.get("learn_verdict"),
            "next_move": r.get("learn_next_move"),
            "note": r.get("learn_note"),
            "prerequisites": by_goal.get(qid, []),
            "prerequisite_for": by_prereq.get(qid, []),
            "strategy_data": data,
            "has_answer": bool(r.get("latest_answer_id")),
            "created_at": r.get("created_at"),
        })
    return items, prereqs


def chip_spec(key: str, text: str, **params: Any) -> dict[str, Any]:
    """Structured chip for frontend localization; ``text`` keeps the legacy Chinese fallback."""
    return {"key": key, "params": params, "text": text}


def recommendation_for_item(
    item: Mapping[str, Any] | None, action: str, reason: str,
    *, reason_code: str | None = None, reason_params: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    if item is None:
        return None
    out: dict[str, Any] = {
        "question_id": item["question_id"], "text": item["text"], "action": action, "reason": reason,
    }
    if reason_code:
        out["reason_code"] = reason_code
        if reason_params:
            out["reason_params"] = dict(reason_params)
    return out


def with_chip_specs(summary: Mapping[str, Any] | None, specs: list[dict[str, Any]]) -> dict[str, Any]:
    out = dict(summary or {})
    out["chip_specs"] = specs
    return out


class BaseStrategyEngine:
    """Default no-op engine; mode-specific engines override hooks."""

    strategy_id = "adaptive"
    name = "自适应追问"

    def on_question_created(self, uow, task_id: str, question_id: str, parent_question_id: str | None,
                            candidate: Mapping[str, Any], source_analysis_id: str | None, now: str) -> None:
        return None

    def on_analysis(self, uow, task_id: str, question_id: str, signal: Mapping[str, Any] | None,
                    delta: Mapping[str, Any], now: str) -> None:
        return None

    def context_state(self, uow, task_id: str) -> dict[str, Any]:
        return {}

    def plan(self, uow, task_id: str) -> dict[str, Any]:
        items, _ = build_question_items(uow, task_id)
        active = next((i for i in items if i["status"] == "ACTIVE"), None)
        queued = next((i for i in items if i["status"] == "QUEUED"), None)
        rec = recommendation_for_item(active or queued, "answer", "打开当前待回答的问题", reason_code="openActive")
        counts = self._verdict_counts(items)
        return {
            "strategy_id": self.strategy_id,
            "summary": {"chips": self.chips(counts, items), "chip_specs": self.chip_specs(counts, items)},
            "items": items,
            "recommendation": rec,
        }

    @staticmethod
    def _verdict_counts(items: list[dict[str, Any]]) -> dict[str, int]:
        out = {"MASTERED": 0, "PARTIAL": 0, "NOT_YET": 0, "UNKNOWN": 0, "UNANSWERED": 0}
        for it in items:
            if not it.get("has_answer"):
                out["UNANSWERED"] += 1
            else:
                v = it.get("verdict") or "UNKNOWN"
                out[v] = out.get(v, 0) + 1
        return out

    def chips(self, counts: dict[str, int], items: list[dict[str, Any]]) -> list[str]:
        return [spec["text"] for spec in self.chip_specs(counts, items)]

    def chip_specs(self, counts: dict[str, int], items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        specs = []
        for key, verdict, label in (
            ("mastered", "MASTERED", "已掌握"),
            ("partial", "PARTIAL", "部分"),
            ("notYet", "NOT_YET", "未掌握"),
            ("unanswered", "UNANSWERED", "未答"),
        ):
            n = counts.get(verdict, 0)
            specs.append(chip_spec(key, f"{label} {n}", count=n))
        return specs

    def _save_state(self, uow, task_id: str, state: Mapping[str, Any], now: str | None = None) -> None:
        save_task_state(uow, task_id, self.strategy_id, state, now)


class CounterEngine(BaseStrategyEngine):
    """Reusable engine for modes that count completed milestones/rounds."""

    counter_key = "rounds"
    total: int | None = None
    counter_label = "进度"
    counter_chip_key = "progress"
    advance_on = ("MASTERED",)
    advice: str = ""

    def _increment(self, uow, task_id: str, signal: Mapping[str, Any] | None, now: str) -> None:
        verdict = str((signal or {}).get("verdict") or "UNKNOWN")
        if verdict not in self.advance_on:
            return
        state = load_task_state(uow, task_id, self.strategy_id)
        val = int(state.get(self.counter_key) or 0) + 1
        if self.total is not None:
            val = min(val, self.total)
        state[self.counter_key] = val
        state["last_advanced_at"] = now
        self._save_state(uow, task_id, state, now)

    def on_analysis(self, uow, task_id: str, question_id: str, signal: Mapping[str, Any] | None,
                    delta: Mapping[str, Any], now: str) -> None:
        self._increment(uow, task_id, signal, now)

    def context_state(self, uow, task_id: str) -> dict[str, Any]:
        state = load_task_state(uow, task_id, self.strategy_id)
        cur = int(state.get(self.counter_key) or 0)
        out: dict[str, Any] = {self.counter_key: cur}
        if self.total is not None:
            out["total"] = self.total
            out["remaining"] = max(0, self.total - cur)
        if self.advice:
            out["guidance"] = self.advice
        return out

    def chips(self, counts: dict[str, int], items: list[dict[str, Any]]) -> list[str]:
        state_items = self.plan_state_chips()
        return state_items + [f"已掌握 {counts.get('MASTERED', 0)}"]

    def chip_specs(self, counts: dict[str, int], items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        mastered = counts.get("MASTERED", 0)
        specs = self.plan_state_chip_specs()
        specs.append(chip_spec("mastered", f"已掌握 {mastered}", count=mastered))
        return specs

    def plan_state_chips(self) -> list[str]:
        return [spec["text"] for spec in self.plan_state_chip_specs()]

    def plan_state_chip_specs(self) -> list[dict[str, Any]]:
        return []

    def counter_chip_spec(self, cur: int) -> dict[str, Any]:
        chip = f"{self.counter_label} {cur}" + (f"/{self.total}" if self.total else "")
        key = self.counter_chip_key
        params: dict[str, Any] = {"count": cur}
        if self.total:
            key = f"{key}WithTotal"
            params["total"] = self.total
        return chip_spec(key, chip, **params)

    def plan(self, uow, task_id: str) -> dict[str, Any]:
        result = super().plan(uow, task_id)
        state = load_task_state(uow, task_id, self.strategy_id)
        cur = int(state.get(self.counter_key) or 0)
        spec = self.counter_chip_spec(cur)
        result["summary"]["chips"] = [spec["text"]] + result["summary"]["chips"]
        result["summary"]["chip_specs"] = [spec] + result["summary"].get("chip_specs", [])
        result["state"] = state
        return result
