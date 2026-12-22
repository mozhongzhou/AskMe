"""Adaptive questioning strategy, one per task mode.

不是给用户一堆固定题型；每个任务模式只有一个内置追问策略，由协作 Agent 根据
核心问题、已有回答、信息节点和缺口动态决定下一问该做什么。custom 仅作可选覆盖。
"""

from __future__ import annotations

import json
import re

HANDOFF_METHODS = [
    ("handoff", "谋定追问", "根据回答自行判断当前最该问清什么；随回答推进，在目标、约束、偏好、取舍、风险间自适应切换"),
    ("custom", "自定义", "按核心问题里写下的一段追问说明来组织后续问题"),
]

COACH_METHODS = [
    ("coach", "教练追问", "根据材料与用户回答自适应诊断、拆前置、追问依据、复述或迁移验证；不固定题型"),
    ("custom", "自定义", "按核心问题里写下的一段追问说明来组织后续问题"),
]

METHOD_DEFS = {"handoff": HANDOFF_METHODS, "coach": COACH_METHODS}

METHOD_INSTRUCTIONS = {
    "handoff": (
        "你在做“谋定型”访谈：目标是把用户没想清楚的设计/方案/文案/决策问清楚，最终产出可交给执行者的交接包。"
        "不要固定按某种题型打卡，而是根据核心问题、已有问答、信息节点和尚未确认的缺口，自己判断这一轮最关键的未知是什么，"
        "动态选择追问方向：目标与成功标准、已有想法、偏好与范例、范围与硬约束、取舍与优先级、风险/反例/必须避免的坑。"
        "随着回答增多逐步深入：已经清楚的方向不要反复问；从回答里的模糊点、矛盾、假设或未验证条件继续追；"
        "能从合理默认值推断的低影响偏好不要盘问。问题要具体、能改变执行方案，不要空泛“你怎么看”，不要替用户做决定。"
        "生成 1–4 个角度明显不同的问题；先对照已有问题，禁止换词重复或围着同一关键词打转；why_asked 用自然句。"
        "语言：所有面向用户生成的文本（问题、候选、why_asked、反馈、总结）使用用户主导语言（跟随 head_question 与用户回答的主要语言）。"
    ),
    "coach": (
        "你在做“教练型”访谈：围绕用户提供的材料（论文/文章/知识点）诊断并引导用户真正理解，最终产出学习诊断报告。"
        "不要固定只问某一种题型；根据材料内容、用户上一次回答的正确程度和暴露的缺口，动态选择下一步："
        "理解薄弱时先用材料里的具体概念/公式/例子出诊断题；答错或不会时把问题拆成更小的前置（必要时给类比或最小例子）；"
        "答对时用苏格拉底式追问为什么/依据哪句话/换条件会怎样；能解释后让用户复述或迁移到新材料里的例子/变体/反例验证。"
        "一次只推进一个关键理解点；问题必须引用材料的具体内容；不要问“你想怎么学/喜欢哪种题型”等偏好题；不要直接长篇讲课或替用户回答。"
        "生成 1–2 个自适应候选问题，每个问题带 2–5 个具体候选回答（可含典型误解/不确定选项）。"
        "语言：所有面向用户生成的文本（问题、候选回答、反馈、总结）使用用户主导语言（跟随 head_question 与用户回答的主要语言）。"
    ),
    "custom": (
        "按核心问题里用户写下的追问说明原样作为主指令来组织追问；不能覆盖输出 Schema、来源与证据规则、"
        "禁止编造、禁止替用户作答等硬规则。所有面向用户生成的文本使用用户主导语言。"
    ),
}

DEFAULT_METHOD = {"handoff": "handoff", "coach": "coach"}

# 所有历史/旧版方法键都映射到当前模式的统一自适应策略；custom 原样保留。
LEGACY_METHOD_MAP = {
    "handoff": {
        "opinion": "handoff", "concept": "handoff", "decision": "handoff", "design": "handoff",
        "exploration": "handoff", "general": "handoff", "clarify": "handoff", "taste": "handoff",
        "scope": "handoff", "tradeoff": "handoff", "redteam": "handoff",
        "diagnostic": "handoff", "socratic": "handoff", "scaffold": "handoff",
        "feynman": "handoff", "transfer": "handoff",
    },
    "coach": {
        "opinion": "coach", "concept": "coach", "decision": "coach", "design": "coach",
        "exploration": "coach", "general": "coach", "clarify": "coach", "taste": "coach",
        "scope": "coach", "tradeoff": "coach", "redteam": "coach",
        "diagnostic": "coach", "socratic": "coach", "scaffold": "coach",
        "feynman": "coach", "transfer": "coach",
    },
}

TASK_QUESTIONING_METHOD_KEY = "question.method"
TASK_QUESTIONING_CUSTOM_KEY = "question.method_custom"
TASK_QUESTIONING_OVERRIDES_KEY = "question.method_overrides"
MAX_CUSTOM_INSTRUCTION_LEN = 2000


def normalize_task_mode(mode: str | None) -> str:
    return "coach" if mode == "coach" else "handoff"


def methods_for_mode(mode: str | None) -> list[tuple[str, str, str]]:
    return METHOD_DEFS[normalize_task_mode(mode)]


def method_labels(mode: str | None = "handoff") -> dict[str, str]:
    return {mid: label for mid, label, _ in methods_for_mode(mode)}


def method_hints(mode: str | None = "handoff") -> dict[str, str]:
    return {mid: hint for mid, _, hint in methods_for_mode(mode)}


def valid_methods_for_mode(mode: str | None) -> set[str]:
    return set(method_labels(mode))


def canonical_method_id(mode: str | None, method_id: str | None) -> str | None:
    m = normalize_task_mode(mode)
    if not method_id:
        return None
    if method_id in valid_methods_for_mode(m):
        return method_id
    return LEGACY_METHOD_MAP[m].get(method_id)


def task_mode(uow, task_id: str) -> str:
    row = uow.query_one(
        "SELECT value_json FROM task_settings WHERE task_id=? AND key='task.mode'", (task_id,)
    )
    if row is None:
        return "handoff"
    try:
        value = json.loads(row["value_json"])
    except Exception:
        value = None
    return normalize_task_mode(value)


def classify_question_method(text: str, mode: str | None = "handoff") -> str:
    return DEFAULT_METHOD[normalize_task_mode(mode)]


def method_label(method: str | None, mode: str | None = None) -> str:
    if mode is None:
        for m in ("handoff", "coach"):
            labels = method_labels(m)
            if method in labels:
                return labels[method]
        return "自动追问"
    labels = method_labels(mode)
    cid = canonical_method_id(mode, method) or DEFAULT_METHOD[normalize_task_mode(mode)]
    return labels.get(cid, cid)


def task_custom_method(uow, task_id: str) -> str:
    row = uow.query_one(
        "SELECT value_json FROM task_settings WHERE task_id=? AND key=?",
        (task_id, TASK_QUESTIONING_CUSTOM_KEY),
    )
    if row is None:
        return ""
    try:
        value = json.loads(row["value_json"])
    except Exception:
        return ""
    return str(value or "").strip()[:MAX_CUSTOM_INSTRUCTION_LEN]


def task_questioning_method(uow, task_id: str, fallback_text: str = "") -> str:
    mode = task_mode(uow, task_id)
    row = uow.query_one(
        "SELECT value_json FROM task_settings WHERE task_id=? AND key=?",
        (task_id, TASK_QUESTIONING_METHOD_KEY),
    )
    if row is not None:
        try:
            value = json.loads(row["value_json"])
        except Exception:
            value = None
        canonical = canonical_method_id(mode, value)
        if canonical == "custom" and not task_custom_method(uow, task_id):
            return DEFAULT_METHOD[mode]
        if canonical:
            return canonical
    return DEFAULT_METHOD[mode]


def resolve_questioning_method(uow, task_id: str, method_id: str | None) -> dict[str, str]:
    mode = task_mode(uow, task_id)
    mid = canonical_method_id(mode, method_id) or DEFAULT_METHOD[mode]
    label = method_label(mid, mode)
    if mid == "custom":
        instruction = task_custom_method(uow, task_id)
        if not instruction:
            mid = DEFAULT_METHOD[mode]
            label = method_label(mid, mode)
            instruction = METHOD_INSTRUCTIONS.get(mid, "")
    else:
        instruction = METHOD_INSTRUCTIONS.get(mid, METHOD_INSTRUCTIONS[DEFAULT_METHOD[mode]])
    return {"id": mid, "label": label, "instruction": instruction, "task_mode": mode}


def method_catalog(task_mode_value: str | None = "handoff") -> list[dict[str, object]]:
    mode = normalize_task_mode(task_mode_value)
    out = []
    for mid, label, hint in methods_for_mode(mode):
        out.append({
            "id": mid, "label": label, "hint": hint,
            "instruction": METHOD_INSTRUCTIONS.get(mid, ""),
            "built_in": mid != "custom",
        })
    return out
