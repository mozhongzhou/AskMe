"""Pluggable learning strategies for AskMe.

Each mode is a self-contained module exposing a ``STRATEGY`` object.  The
strategy's ``instruction`` is injected into the Context Packet so the host
agent follows that mode without needing a separate Hermes skill per mode.
"""
from .types import DEFAULT_STRATEGY_ID, LearningStrategy, SIGNAL_APPENDIX
from .registry import ENGINES, STRATEGIES, get_engine, get_strategy, list_strategies, strategy_ids

__all__ = [
    "DEFAULT_STRATEGY_ID", "LearningStrategy", "SIGNAL_APPENDIX",
    "STRATEGIES", "ENGINES", "get_strategy", "get_engine", "list_strategies", "strategy_ids",
]
