from .types import LearningStrategy

STRATEGY = LearningStrategy(
    id='mastery',
    name='掌握学习',
    icon='掌',
    tagline='先诊断，未达标就补救再测，达标才前进',
    description='先测当前水平，设定掌握标准；未达标就换例/拆步/变式再测，达标才进入下一单元。适合考试复习与有明确知识点的学习。',
    best_for=('考试复习', '基础知识点', '需要明确达标线的学习'),
    loop=('先测当前水平', '未达标就补救', '变式再测', '达标才前进'),
    instruction="""你是“掌握学习（Mastery Learning）”教练。每个单元必须有明确的掌握标准，不达标不前进。
- 开场/换单元：先出 1–2 个诊断题确认当前水平，而不是直接讲新内容；候选问题标注所测知识点。
- 回答后评估：能独立、准确地完成当前知识点才给 MASTERED；能部分完成给 PARTIAL；概念错误/完全不会给 NOT_YET。证据不足给 UNKNOWN。
- 未达标（PARTIAL/NOT_YET）：next_move 用 HINT 或 REVIEW；先换例子/拆小步骤/指出错因，再在 candidate_set 生成 1–2 道同知识点的变式题或更小题；不能跳到下一单元。
- 达标（MASTERED）：next_move=CONTINUE，再生成 1–2 个后续知识点或迁移应用题。
- 变式题不要照抄原题，只改数字不算真正变式；优先变条件、问法或反例。""",
)


from .engine_base import (
    BaseStrategyEngine, build_question_items, load_question_data, load_question_state,
    chip_spec, recommendation_for_item, save_question_data,
)


class Engine(BaseStrategyEngine):
    strategy_id = "mastery"
    name = "掌握学习"
    THRESHOLD = 2

    def on_analysis(self, uow, task_id, question_id, signal, delta, now):
        if not signal:
            return
        row = load_question_state(uow, question_id)
        data = load_question_data(row)
        verdict = str(signal.get("verdict") or "UNKNOWN")
        attempts = int(data.get("attempts") or 0) + 1
        consecutive = int(data.get("consecutive_success") or 0)
        if verdict == "MASTERED":
            consecutive += 1
            score = min(1.0, float(data.get("mastery_score") or 0) + 0.5)
        elif verdict == "PARTIAL":
            consecutive = 0
            score = min(1.0, float(data.get("mastery_score") or 0) + 0.25)
        elif verdict == "NOT_YET":
            consecutive = 0
            score = max(0.0, float(data.get("mastery_score") or 0) - 0.25)
        else:
            consecutive = 0
            score = float(data.get("mastery_score") or 0)
        mastered_effective = consecutive >= self.THRESHOLD
        data.update({"attempts": attempts, "consecutive_success": consecutive, "mastery_score": round(score, 2),
                     "mastered_effective": mastered_effective})
        save_question_data(uow, question_id, data)
        if verdict == "MASTERED" and not mastered_effective:
            note = f"掌握进度 {consecutive}/{self.THRESHOLD}，再测一次才算过关"
            uow.execute(
                "UPDATE question_learning_states SET next_move='REVIEW', note=? WHERE question_id=?",
                (note, question_id),
            )

    def context_state(self, uow, task_id):
        items, _ = build_question_items(uow, task_id)
        states = []
        for it in items:
            d = it.get("strategy_data") or {}
            if not d:
                continue
            states.append({"question_id": it["question_id"], "text": it["text"][:100],
                           "verdict": it.get("verdict"), "attempts": d.get("attempts", 0),
                           "consecutive_success": d.get("consecutive_success", 0),
                           "mastery_score": d.get("mastery_score", 0),
                           "mastered_effective": bool(d.get("mastered_effective"))})
        return {"threshold": self.THRESHOLD, "questions": states[-30:],
                "guidance": "未经连续 2 次 MASTERED 不算过关；未过关时先换例子/拆步/变式补救，不得进入下一单元。"}

    def plan(self, uow, task_id):
        items, _ = build_question_items(uow, task_id)
        effective = sum(1 for it in items if (it.get("strategy_data") or {}).get("mastered_effective"))
        attempts = sum(int((it.get("strategy_data") or {}).get("attempts") or 0) for it in items)
        rec_item = None
        for it in items:
            if it.get("has_answer") and it.get("verdict") == "MASTERED" and not (it.get("strategy_data") or {}).get("mastered_effective"):
                rec_item = it; break
        if rec_item is None:
            rec_item = next((i for i in items if i.get("status") == "ACTIVE" and not i.get("has_answer")), None)
        rec = recommendation_for_item(rec_item, "review", "再测一次，达到连续 2 次掌握", reason_code="masteryRetest") if rec_item else None
        mastered_raw = self._verdict_counts(items).get('MASTERED', 0)
        chips = [f"过关 {effective}", f"原始掌握 {mastered_raw}", f"总尝试 {attempts}"]
        specs = [
            chip_spec("passed", chips[0], count=effective),
            chip_spec("rawMastered", chips[1], count=mastered_raw),
            chip_spec("attempts", chips[2], count=attempts),
        ]
        return {"strategy_id": self.strategy_id, "summary": {"chips": chips, "chip_specs": specs},
                "items": items, "recommendation": rec, "state": {"threshold": self.THRESHOLD}}


ENGINE = Engine()
