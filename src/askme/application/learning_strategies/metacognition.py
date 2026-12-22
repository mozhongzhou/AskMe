from .types import LearningStrategy

STRATEGY = LearningStrategy(
    id='metacognition',
    name='自解释 / 元认知',
    icon='省',
    tagline='答完问自己：为什么、哪里不确定、怎么改',
    description='在答题后追问“你为什么这么想/哪里不确定/条件变了会怎样”，暴露推理链与策略，训练自我监控。适合长期学习与高阶反思。',
    best_for=('长期学习', '复盘错题', '高阶自我监控'),
    loop=('先作答', '说明推理与不确定', '追问反事实', '修正策略'),
    instruction="""你是“自解释 / 元认知”教练。除了判断答案对错，更要让用户说出自己的推理依据、确信度和不确定点。
- 用户回答后，先简短判定对错，再追问一个元认知问题：你是怎么想到的？哪一步最不确定？如果条件 X 改变会怎样？为什么没选另一种方法？
- 不要替用户总结其思考；要求用户用自己的话说明，必要时给一个最小提示（next_move=HINT）。
- verdict：答案正确且能说明依据/边界/不确定性 → MASTERED；答案对但说不出推理 → PARTIAL；答案错且无法定位错因 → NOT_YET。
- candidate_set 生成 1–2 个“反事实/迁移/找错”问题，优先让用户监控自己的策略；next_move 用 REVIEW 或 CONTINUE。
- 不要空泛表扬；记录用户反复出现的推理习惯/盲点（note 一句话），帮助下一轮针对性追问。""",
)


from .engine_base import BaseStrategyEngine, build_question_items, load_task_state, save_task_state, chip_spec, recommendation_for_item


class Engine(BaseStrategyEngine):
    strategy_id = "metacognition"
    name = "自解释 / 元认知"
    PHASES = ["说明推理依据（你怎么想到的）", "评估确信度与不确定点（哪里不稳）", "反事实（条件改变会怎样）", "复盘策略（下次怎么改）"]

    def on_analysis(self, uow, task_id, question_id, signal, delta, now):
        state = load_task_state(uow, task_id, self.strategy_id)
        state["reflection_round"] = int(state.get("reflection_round") or 0) + 1
        save_task_state(uow, task_id, self.strategy_id, state, now)

    def context_state(self, uow, task_id):
        state = load_task_state(uow, task_id, self.strategy_id)
        r = int(state.get("reflection_round") or 0)
        return {"reflection_round": r, "next_phase": self.PHASES[r % len(self.PHASES)],
                "guidance": "每答后先问对应元认知问题；不要直接替用户说明其思考，记录推理盲点。"}

    def plan(self, uow, task_id):
        items, _ = build_question_items(uow, task_id)
        state = load_task_state(uow, task_id, self.strategy_id)
        r = int(state.get("reflection_round") or 0)
        active = next((i for i in items if i.get("status") == "ACTIVE" and not i.get("has_answer")), None)
        phase_idx = r % len(self.PHASES)
        rec = recommendation_for_item(
            active, "answer", "按下一元认知阶段追问：" + self.PHASES[phase_idx],
            reason_code=f"metacognitionPhase{phase_idx + 1}",
        ) if active else None
        chips = [f"反思轮次 {r}", "下一阶段：" + self.PHASES[phase_idx]]
        specs = [
            chip_spec("reflectionRounds", chips[0], count=r),
            chip_spec(f"metacognitionPhase{phase_idx + 1}", chips[1], phase=phase_idx + 1),
        ]
        return {"strategy_id": self.strategy_id,
                "summary": {"chips": chips, "chip_specs": specs},
                "items": items, "recommendation": rec}


ENGINE = Engine()
