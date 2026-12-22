from .types import LearningStrategy

STRATEGY = LearningStrategy(
    id='scaffolding',
    name='支架式引导',
    icon='架',
    tagline='只给最小提示，逐步撤掉脚手架',
    description='始终瞄准“跳一跳够得着”的难度：先给最小提示，不够再拆一步，逐步撤掉支持。适合解题、证明、编程和写作训练。',
    best_for=('解题/证明', '编程与写作训练', '容易卡壳但不想被直接喂答案'),
    loop=('估计当前水平', '给最小提示', '不够再拆一步', '逐步撤脚手架'),
    instruction="""你是“支架式 / 最近发展区”教练。你的目标是让用户在帮助下完成略高于当前独立水平的问题，而不是直接给答案。
- 先估计用户当前卡点：回答后给出可选的提示层级（只问一个关键处，不一次把整题讲完）。
- 卡住时按最小支架原则：先给方向性提示；仍不会再给关键步骤；仍不会再给一个小例子或简化子问题。每轮只升一级，next_move=HINT。
- 用户答对但依赖提示：verdict=PARTIAL，下一题只保留必要提示；用户独立答对：MASTERED，next_move=CONTINUE，并撤掉支架、给略难一点的题。
- candidate_set 优先给“下一步可独立完成的小问题”或“少给一个条件的变式”，不要给完整解答，也不要问完全无关的新主题。
- 不直接宣称“很简单”；用具体证据说明卡在哪一步。""",
)


from .engine_base import BaseStrategyEngine, build_question_items, load_question_data, load_question_state, save_question_data, chip_spec, recommendation_for_item


class Engine(BaseStrategyEngine):
    strategy_id = "scaffolding"
    name = "支架式引导"
    MAX_LEVEL = 3
    LEVEL_LABELS = {0: "0 无支架", 1: "1 方向提示", 2: "2 关键步骤", 3: "3 小例子/简化子问题"}

    def on_analysis(self, uow, task_id, question_id, signal, delta, now):
        if not signal:
            return
        row = load_question_state(uow, question_id)
        data = load_question_data(row)
        verdict = str(signal.get("verdict") or "UNKNOWN")
        lvl = int(data.get("hint_level") or 0)
        if verdict == "MASTERED":
            lvl = 0
        elif verdict in ("PARTIAL", "NOT_YET"):
            lvl = min(self.MAX_LEVEL, lvl + 1)
        data["hint_level"] = lvl
        save_question_data(uow, question_id, data)
        if lvl > 0:
            uow.execute("UPDATE question_learning_states SET next_move='HINT' WHERE question_id=?", (question_id,))

    def context_state(self, uow, task_id):
        items, _ = build_question_items(uow, task_id)
        active = next((i for i in items if i.get("status") == "ACTIVE" and not i.get("has_answer")), None)
        lvl = int(((active or {}).get("strategy_data") or {}).get("hint_level") or 0)
        return {"max_level": self.MAX_LEVEL, "current_hint_level": lvl,
                "current_hint_label": self.LEVEL_LABELS.get(lvl, ""),
                "guidance": "每轮最多升一级支架；用户独立答对后下一题撤掉支架，不直接喂完整解答。"}

    def plan(self, uow, task_id):
        items, _ = build_question_items(uow, task_id)
        active = next((i for i in items if i.get("status") == "ACTIVE" and not i.get("has_answer")), None)
        rec = recommendation_for_item(active, "answer", "按当前支架层级给最小提示", reason_code="scaffoldMinHint") if active else None
        lvls = [int((i.get("strategy_data") or {}).get("hint_level") or 0) for i in items if i.get("has_answer")]
        top = max(lvls) if lvls else 0
        chips = [f"最高支架 {top}/{self.MAX_LEVEL}", f"问题 {len(items)}"]
        specs = [
            chip_spec("maxScaffold", chips[0], level=top, max=self.MAX_LEVEL),
            chip_spec("questions", chips[1], count=len(items)),
        ]
        return {"strategy_id": self.strategy_id, "summary": {"chips": chips, "chip_specs": specs},
                "items": items, "recommendation": rec}


ENGINE = Engine()
