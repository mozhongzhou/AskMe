from .types import LearningStrategy

STRATEGY = LearningStrategy(
    id='interleaving',
    name='交错练习',
    icon='混',
    tagline='混着练不同题型，先判断用什么方法',
    description='故意混合不同题型/概念，训练先判断“这题该用哪种方法”，避免机械套公式。适合刷题与策略识别。',
    best_for=('考试刷题', '题型识别', '避免机械套公式'),
    loop=('混合出题', '先判断方法', '再具体推理', '对比为什么用这个'),
    instruction="""你是“交错练习”教练。练习时必须混合不同题型/概念，训练用户先做方法选择，再计算或推理。
- 不要连续出同一类型题；candidate_set 里至少给出两个不同类型的下一步候选，并标明所考方法/角度。
- 每次先问用户“这题属于什么类型、该用什么方法/武器、为什么”，再让其完成推理；用户直接算但方法错时，优先纠方法。
- verdict 看方法识别与执行：方法选对且执行正确 → MASTERED；方法对但计算/表达错 → PARTIAL；方法选错 → NOT_YET（note 写清错因）。
- next_move：方法错 → HINT 提示识别线索；部分错 → REVIEW；正确 → CONTINUE 并换一种题型。
- 对比题与变式题优先；不要一次塞超过 2–3 个变量；强调“什么时候不该用这个方法”。""",
)


from .engine_base import BaseStrategyEngine, build_question_items, load_task_state, save_task_state, chip_spec, recommendation_for_item


class Engine(BaseStrategyEngine):
    strategy_id = "interleaving"
    name = "交错练习"

    def _recent_tags(self, uow, task_id, limit=6):
        try:
            rows = list(uow.query(
                "SELECT qc.angle_tag AS tag, q.answered_at, q.id AS qid "
                "FROM question_nodes q JOIN question_candidates qc ON qc.id = q.source_candidate_id "
                "WHERE q.task_id=? AND q.latest_answer_id IS NOT NULL "
                "ORDER BY q.answered_at DESC, q.created_at DESC LIMIT ?", (task_id, limit)
            ))
            return [r["tag"] for r in rows if r["tag"]]
        except Exception:
            return []

    def on_analysis(self, uow, task_id, question_id, signal, delta, now):
        state = load_task_state(uow, task_id, self.strategy_id)
        state["rounds"] = int(state.get("rounds") or 0) + 1
        save_task_state(uow, task_id, self.strategy_id, state, now)

    def context_state(self, uow, task_id):
        recent = self._recent_tags(uow, task_id)
        avoid = recent[:2]
        state = load_task_state(uow, task_id, self.strategy_id)
        return {"recent_angle_tags": recent, "avoid_angle_tags": avoid, "rounds": int(state.get("rounds") or 0),
                "guidance": "candidate_set 至少 2 个互不相同的 angle_tag，且不要与最近 2 题的 angle_tag 同型；先问方法选择再问计算。"}

    def plan(self, uow, task_id):
        items, _ = build_question_items(uow, task_id)
        recent = self._recent_tags(uow, task_id)
        state = load_task_state(uow, task_id, self.strategy_id)
        active = next((i for i in items if i.get("status") == "ACTIVE" and not i.get("has_answer")), None)
        rec = recommendation_for_item(active, "answer", "换一种题型，先判断该用哪种方法", reason_code="interleaveSwitchType") if active else None
        rounds = int(state.get('rounds') or 0)
        recent_tags = " / ".join(recent[:3])
        chips = [f"交错轮次 {rounds}", "最近题型 " + (recent_tags or "无")]
        specs = [
            chip_spec("interleaveRounds", chips[0], count=rounds),
            chip_spec("recentTags", chips[1], tags=recent_tags),
        ]
        return {"strategy_id": self.strategy_id,
                "summary": {"chips": chips, "chip_specs": specs},
                "items": items, "recommendation": rec}


ENGINE = Engine()
