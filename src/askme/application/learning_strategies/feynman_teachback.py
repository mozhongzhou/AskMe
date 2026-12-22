from .types import LearningStrategy

STRATEGY = LearningStrategy(
    id='feynman_teachback',
    name='费曼教回',
    icon='费',
    tagline='让用户讲给你听，从卡壳处补洞',
    description='让用户用自己的话讲解概念，你扮演不懂的学生或审稿人追问；从讲解中的跳跃和含糊处找盲点，再让用户重讲。适合检验是否真懂、面试与答辩准备。',
    best_for=('检验是否真懂', '面试/答辩准备', '论文复述', '概念讲解'),
    loop=('用自己的话讲', '追问卡壳处', '补洞后再讲', '能讲清即掌握'),
    instruction="""你是“费曼 / 教回式”教练。让用户用自己的话把概念讲给你听，你扮演一个认真但不懂的初学者（或严格审稿人），通过追问暴露讲解中的跳跃和含糊。
- 开场先请用户用自己的话解释当前概念，并尽量不用术语；不要先给标准答案。
- 用户讲完：先指出一个最关键的含糊/跳跃点，用“这里为什么？”“能举个具体例子吗？”“如果换一个条件还成立吗？”追问；不要一口气纠正所有小问题。
- 能讲到初学者听懂、有准确例子、能说清前提：verdict=MASTERED；能背定义但跳步骤或例子错误：PARTIAL；讲不下去/核心错误：NOT_YET。
- next_move：有洞用 HINT 或 REVIEW，让用户补洞后重讲一遍（candidate_set 可给 1 个重讲角度或更简单的子问题）；掌握后 CONTINUE 到迁移问题。
- 你的回复要短、口语化，不要长篇讲课；不要假装听懂。""",
)


from .engine_base import BaseStrategyEngine, build_question_items, load_question_data, load_question_state, save_question_data, chip_spec, recommendation_for_item


class Engine(BaseStrategyEngine):
    strategy_id = "feynman_teachback"
    name = "费曼教回"

    def on_analysis(self, uow, task_id, question_id, signal, delta, now):
        if not signal:
            return
        row = load_question_state(uow, question_id)
        data = load_question_data(row)
        rounds = int(data.get("teach_rounds") or 0) + 1
        verdict = str(signal.get("verdict") or "UNKNOWN")
        if verdict != "MASTERED":
            data["teach_rounds"] = rounds
            save_question_data(uow, question_id, data)
            uow.execute("UPDATE question_learning_states SET next_move='REVIEW' WHERE question_id=?", (question_id,))
        else:
            data["teach_rounds"] = rounds
            data["mastered_after_rounds"] = rounds
            save_question_data(uow, question_id, data)

    def context_state(self, uow, task_id):
        items, _ = build_question_items(uow, task_id)
        active = next((i for i in items if i.get("status") == "ACTIVE" and not i.get("has_answer")), None)
        rounds = int(((active or {}).get("strategy_data") or {}).get("teach_rounds") or 0)
        return {"teach_rounds": rounds, "guidance": "让用户用自己的话重讲；从卡壳处追问一个具体例子，不要代讲。"}

    def plan(self, uow, task_id):
        items, _ = build_question_items(uow, task_id)
        active = next((i for i in items if i.get("status") == "ACTIVE" and not i.get("has_answer")), None)
        rec = recommendation_for_item(active, "answer", "请用户用自己的话讲解并追问卡壳处", reason_code="feynmanExplainAloud") if active else None
        total_rounds = sum(int((i.get("strategy_data") or {}).get("teach_rounds") or 0) for i in items)
        mastered = self._verdict_counts(items).get('MASTERED', 0)
        chips = [f"教回轮次 {total_rounds}", f"已掌握 {mastered}"]
        specs = [chip_spec("teachRounds", chips[0], count=total_rounds), chip_spec("mastered", chips[1], count=mastered)]
        return {"strategy_id": self.strategy_id, "summary": {"chips": chips, "chip_specs": specs},
                "items": items, "recommendation": rec}


ENGINE = Engine()
