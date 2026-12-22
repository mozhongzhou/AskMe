"""Composable learning strategies: one primary mode + optional enhancement modifiers."""
from __future__ import annotations

import json
from typing import Any

from .engine_base import BaseStrategyEngine, load_question_state, load_question_data
from .registry import ENGINES, STRATEGIES, get_engine
from .types import DEFAULT_STRATEGY_ID

MODIFIERS_KEY = "learning.strategy_modifiers"
MAX_MODIFIERS = 3
COMPOSABLE_MODIFIERS = (
    "scaffolding", "feynman_teachback", "mastery", "socratic",
    "retrieval_spaced", "metacognition", "contrastive",
)


def normalize_modifiers(base_id: str, raw: Any) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    for item in raw:
        sid = str(item or "").strip()
        if not sid or sid == base_id or sid == DEFAULT_STRATEGY_ID or sid not in STRATEGIES:
            continue
        if sid not in COMPOSABLE_MODIFIERS:
            continue
        if sid not in out:
            out.append(sid)
        if len(out) >= MAX_MODIFIERS:
            break
    return out


def load_task_modifiers(uow, task_id: str) -> list[str]:
    row = uow.query_one(
        "SELECT value_json FROM task_settings WHERE task_id=? AND key=?", (task_id, MODIFIERS_KEY)
    )
    if row is None:
        return []
    try:
        raw = json.loads(row["value_json"])
    except Exception:
        return []
    base = DEFAULT_STRATEGY_ID
    try:
        brow = uow.query_one(
            "SELECT value_json FROM task_settings WHERE task_id=? AND key='learning.strategy'", (task_id,)
        )
        if brow:
            base = str(json.loads(brow["value_json"]) or DEFAULT_STRATEGY_ID)
    except Exception:
        pass
    return normalize_modifiers(base, raw)


class CompositeEngine(BaseStrategyEngine):
    """Wrap a primary engine with one or more modifier engines.

    - on_analysis: modifiers run first, primary mode runs last so its next_move wins;
      each modifier still persists its own per-question state/strategy_data_json.
    - context_state: primary keys + nested ``modifiers`` map + merged guidance.
    - plan: primary plan + modifier state/chips (bounded) and composite identifiers.
    """

    def __init__(self, base_id: str, modifier_ids: list[str]):
        self.base_id = base_id
        self.modifier_ids = list(modifier_ids)
        self.strategy_id = base_id + ("+" + "+".join(self.modifier_ids) if self.modifier_ids else "")
        self.name = " + ".join([STRATEGIES[base_id].name] + [STRATEGIES[m].name for m in self.modifier_ids])
        self.base_engine = get_engine(base_id)
        self.modifier_engines = [(m, get_engine(m)) for m in self.modifier_ids]

    def on_question_created(self, uow, task_id, question_id, parent_question_id, candidate, source_analysis_id, now):
        for _mid, eng in self.modifier_engines:
            eng.on_question_created(uow, task_id, question_id, parent_question_id, candidate, source_analysis_id, now)
        self.base_engine.on_question_created(uow, task_id, question_id, parent_question_id, candidate, source_analysis_id, now)

    def on_analysis(self, uow, task_id, question_id, signal, delta, now):
        for _mid, eng in self.modifier_engines:
            eng.on_analysis(uow, task_id, question_id, signal, delta, now)
        self.base_engine.on_analysis(uow, task_id, question_id, signal, delta, now)

    def context_state(self, uow, task_id):
        base_state = dict(self.base_engine.context_state(uow, task_id) or {})
        mod_states = {}
        guidances = []
        for mid, eng in self.modifier_engines:
            st = eng.context_state(uow, task_id) or {}
            mod_states[mid] = st
            g = st.get("guidance") or st.get("advice")
            if g:
                guidances.append(f"[{STRATEGIES[mid].name}] {g}")
        out = dict(base_state)
        out["modifiers"] = mod_states
        if guidances:
            base_g = str(out.get("guidance") or "").strip()
            out["guidance"] = (base_g + " " if base_g else "") + " ".join(guidances)
        return out

    def plan(self, uow, task_id):
        plan = dict(self.base_engine.plan(uow, task_id) or {})
        plan["strategy_id"] = self.strategy_id
        plan["base_strategy_id"] = self.base_id
        plan["modifiers"] = [{"id": mid, "name": STRATEGIES[mid].name} for mid in self.modifier_ids]
        state = dict(plan.get("state") or {})
        state["modifiers"] = {}
        summary = plan.get("summary") or {}
        chips = list(summary.get("chips") or [])
        specs = list(summary.get("chip_specs") or [])
        for mid, eng in self.modifier_engines:
            mp = eng.plan(uow, task_id) or {}
            mstate = mp.get("state")
            if mstate:
                state["modifiers"][mid] = mstate
            msummary = mp.get("summary") or {}
            mchips = list(msummary.get("chips") or [])[:2]
            mspecs = list(msummary.get("chip_specs") or [])
            for idx, chip in enumerate(mchips):
                inner = mspecs[idx] if idx < len(mspecs) and isinstance(mspecs[idx], dict) else {
                    "key": "", "params": {}, "text": chip,
                }
                text = f"+{STRATEGIES[mid].name}: {chip}"
                chips.append(text)
                specs.append({"key": "enhancer", "params": {"strategy": mid, "inner": inner}, "text": text})
        plan["state"] = state
        summary["chips"] = chips[:12]
        summary["chip_specs"] = specs[:12]
        plan["summary"] = summary
        return plan


def get_task_engine(uow, task_id: str) -> BaseStrategyEngine:
    """Resolve the active engine for a task, wrapping modifiers when configured."""
    from .engine_base import task_strategy_id
    base = task_strategy_id(uow, task_id)
    if base not in STRATEGIES:
        base = DEFAULT_STRATEGY_ID
    mods = load_task_modifiers(uow, task_id)
    if not mods:
        return get_engine(base)
    return CompositeEngine(base, mods)
