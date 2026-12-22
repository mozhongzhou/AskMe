from __future__ import annotations

from dataclasses import dataclass
from typing import Any

DEFAULT_STRATEGY_ID = "adaptive"

SIGNAL_APPENDIX = """【统一进度信号——每次分析都必须填写】
在 answer_feedback.strategy_signal 中填写：
- verdict：MASTERED（已掌握）/ PARTIAL（部分掌握）/ NOT_YET（没掌握或答错）/ UNKNOWN（无法判断）
- next_move：CONTINUE（继续下一步）/ DEEPER（向下拆解/追问）/ HINT（给提示或换例子）/ REVIEW（回顾复习）/ RETRY（回访上层重试）/ COMPLETE（本模式目标完成）/ NONE（无动作）
- note：不超过 120 字、单行，只写一句可执行判断（例如“能说清定义但不会用反例”）。
不要编造掌握；证据不足填 UNKNOWN；不要因为用户只说了“懂了”就无条件给 MASTERED。
- 语言：note 与所有面向用户的文本使用用户主导语言（跟随 Context Packet 的 output_language / language_directive）；不要默认中文。
"""


@dataclass(frozen=True)
class LearningStrategy:
    id: str
    name: str
    icon: str
    tagline: str
    description: str
    best_for: tuple[str, ...]
    loop: tuple[str, ...]
    instruction: str
    suggested_interview_mode: str = "brainstorm"
    is_default: bool = False

    def catalog_item(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "icon": self.icon,
            "tagline": self.tagline,
            "description": self.description,
            "best_for": list(self.best_for),
            "loop": list(self.loop),
            "instruction": self.instruction,
            "suggested_interview_mode": self.suggested_interview_mode,
            "is_default": self.is_default,
        }

    def context_view(self) -> dict[str, Any]:
        """View injected into the Context Packet for the host agent."""
        return {
            "id": self.id,
            "name": self.name,
            "tagline": self.tagline,
            "best_for": list(self.best_for),
            "loop": list(self.loop),
            "instruction": self.instruction + "\n\n" + SIGNAL_APPENDIX,
            "signal_schema": {
                "verdict": ["MASTERED", "PARTIAL", "NOT_YET", "UNKNOWN"],
                "next_move": ["CONTINUE", "DEEPER", "HINT", "REVIEW", "RETRY", "COMPLETE", "NONE"],
                "note_max_chars": 120,
            },
        }
