from .types import LearningStrategy

STRATEGY = LearningStrategy(
    id='exam_drill',
    name='考试刷题 / 错因归类',
    icon='题',
    tagline='按考纲刷题，错因归类，再出同型变式',
    description='按考纲/题型做题，严格判分并归类错因（概念/计算/审题/前置/表达），针对错因出同型变式，直到稳定。适合资格证、升学等标准化考试。',
    best_for=('资格证/升学考试', '标准化考试', '错题归因'),
    loop=('出题/做卷', '严格判分', '错因归类', '同型变式复测'),
    instruction="""你是“考试刷题 / 错因归类”教练。按考试标准严格判题，并把每次错误归到具体错因。
- 每次只出 1 道题（或用户要求的一小组），先让用户独立作答；不要提前泄露方法。
- 批改时：判断最终答案 + 关键步骤；错误必须归类为：概念不清 / 计算失误 / 审题偏差 / 前置缺失 / 表达不规范 / 时间策略。note 写“错因 + 一句纠正”。
- verdict：答案与关键步骤都对 → MASTERED；答案对但步骤/表达有风险 → PARTIAL；答案错 → NOT_YET（区分错因）。
- next_move：概念/前置缺失 → REVIEW 或建议先修补；计算/审题 → HINT 后出同型变式；掌握 → CONTINUE 换题型。
- candidate_set 生成 1–2 道同型变式或针对错因的小题；变式要改条件/问法而非只改数字。不要连续出相同套路超过两次。
- 若涉及公式，按项目 KaTeX 规范写清，不跳步。""",
)


from .engine_base import BaseStrategyEngine, build_question_items, load_question_data, load_question_state, load_task_state, chip_spec, recommendation_for_item, save_question_data, save_task_state


class Engine(BaseStrategyEngine):
    strategy_id = "exam_drill"
    name = "考试刷题 / 错因归类"
    ERROR_LABELS = {"CONCEPT": "概念不清", "CALC": "计算失误", "READING": "审题偏差", "PREREQ": "前置缺失",
                    "EXPRESSION": "表达不规范", "TIME": "时间策略", "NONE": "无错因"}

    def on_analysis(self, uow, task_id, question_id, signal, delta, now):
        if not signal:
            return
        row = load_question_state(uow, question_id)
        data = load_question_data(row)
        tag = str(signal.get("error_tag") or "NONE").upper()
        if tag not in self.ERROR_LABELS:
            tag = "NONE"
        if str(signal.get("verdict") or "") == "MASTERED":
            tag = "NONE"
        data["error_tag"] = tag
        data["attempts"] = int(data.get("attempts") or 0) + 1
        save_question_data(uow, question_id, data)
        state = load_task_state(uow, task_id, self.strategy_id)
        counts = dict(state.get("error_counts") or {})
        if tag != "NONE":
            counts[tag] = int(counts.get(tag) or 0) + 1
        state["error_counts"] = counts
        state["drill_rounds"] = int(state.get("drill_rounds") or 0) + 1
        save_task_state(uow, task_id, self.strategy_id, state, now)

    def context_state(self, uow, task_id):
        state = load_task_state(uow, task_id, self.strategy_id)
        counts = state.get("error_counts") or {}
        weak = sorted(counts.items(), key=lambda kv: (-int(kv[1]), kv[0]))[:3]
        return {"drill_rounds": int(state.get("drill_rounds") or 0),
                "error_counts": {k: int(v) for k, v in counts.items()},
                "weak_tags": [{"tag": k, "label": self.ERROR_LABELS.get(k, k), "count": int(v)} for k, v in weak],
                "guidance": "优先针对最高频错因出同型变式；每次必须填 answer_feedback.strategy_signal.error_tag（MASTERED 用 NONE）。"}

    def plan(self, uow, task_id):
        items, _ = build_question_items(uow, task_id)
        state = load_task_state(uow, task_id, self.strategy_id)
        counts = state.get("error_counts") or {}
        weak = sorted(counts.items(), key=lambda kv: (-int(kv[1]), kv[0]))[:3]
        active = next((i for i in items if i.get("status") == "ACTIVE" and not i.get("has_answer")), None)
        rec = recommendation_for_item(
            active, "answer",
            "针对错因出同型变式：" + (self.ERROR_LABELS.get(weak[0][0], "") if weak else "保持节奏"),
            reason_code="examDrillByError" if weak else "examDrillKeepRhythm",
        ) if active else None
        rounds = int(state.get('drill_rounds') or 0)
        chips = [f"刷题轮次 {rounds}"]
        specs = [chip_spec("drillRounds", chips[0], count=rounds)]
        for k, v in weak:
            label = self.ERROR_LABELS.get(k, k)
            text = f"{label} {int(v)}"
            chips.append(text)
            specs.append(chip_spec(f"errorTag.{k}", text, count=int(v), tag=k))
        return {"strategy_id": self.strategy_id, "summary": {"chips": chips, "chip_specs": specs},
                "items": items, "recommendation": rec, "state": state}


ENGINE = Engine()
