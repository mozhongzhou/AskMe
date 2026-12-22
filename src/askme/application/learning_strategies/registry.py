from __future__ import annotations

from .types import DEFAULT_STRATEGY_ID, LearningStrategy
from . import (
    adaptive, prereq_backward, mastery, scaffolding, socratic, feynman_teachback,
    paper_3pass, case_pbl, project_based, inquiry, contrastive,
    retrieval_spaced, interleaving, concept_map, metacognition, exam_drill,
)
from .engine_base import BaseStrategyEngine

_MODULES = [
    adaptive, prereq_backward, mastery, scaffolding, socratic, feynman_teachback,
    paper_3pass, case_pbl, project_based, inquiry, contrastive,
    retrieval_spaced, interleaving, concept_map, metacognition, exam_drill,
]

STRATEGIES: dict[str, LearningStrategy] = {}
for _m in _MODULES:
    _s: LearningStrategy = _m.STRATEGY
    if _s.id in STRATEGIES:
        raise RuntimeError(f"duplicate learning strategy id: {_s.id}")
    STRATEGIES[_s.id] = _s

if DEFAULT_STRATEGY_ID not in STRATEGIES:
    raise RuntimeError("default learning strategy missing")


def strategy_ids() -> list[str]:
    return list(STRATEGIES)


def list_strategies() -> list[dict]:
    """Catalog items in UI order (default first, then modes)."""
    ordered = [STRATEGIES[DEFAULT_STRATEGY_ID]] + [
        s for sid, s in STRATEGIES.items() if sid != DEFAULT_STRATEGY_ID
    ]
    return [s.catalog_item() for s in ordered]


def get_strategy(strategy_id: str | None) -> LearningStrategy:
    return STRATEGIES.get(str(strategy_id or "").strip()) or STRATEGIES[DEFAULT_STRATEGY_ID]


ENGINES = {}
for _m in _MODULES:
    _e = getattr(_m, "ENGINE", None)
    if _e is None:
        _e = BaseStrategyEngine()
        _e.strategy_id = _m.STRATEGY.id
        _e.name = _m.STRATEGY.name
    ENGINES[_e.strategy_id] = _e


def get_engine(strategy_id: str | None):
    sid = str(strategy_id or "").strip()
    return ENGINES.get(sid) or ENGINES[DEFAULT_STRATEGY_ID]
