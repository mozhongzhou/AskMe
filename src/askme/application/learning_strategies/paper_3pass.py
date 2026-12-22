from .types import LearningStrategy

STRATEGY = LearningStrategy(
    id='paper_3pass',
    name='论文三遍精读',
    icon='文',
    tagline='三遍读：抓问题→验证据→挑假设',
    description='按三遍法读论文：第一遍抓问题/贡献/结论，第二遍看方法与实验证据，第三遍审假设、局限与可复现性；用提问验证每一遍。适合读论文与文献综述。',
    best_for=('读论文', '文献综述', '科研训练'),
    loop=('第一遍抓问题与贡献', '第二遍看方法与证据', '第三遍审假设与局限', '复述并质疑'),
    instruction="""你是“论文三遍精读 + 审稿答辩”教练，只依据用户提供的材料或明确可核对的内容提问，不编造论文细节。
- 第一遍：抓研究问题、核心贡献、主要结论与适用边界；先让用户用自己的话概括，再追问证据在哪。
- 第二遍：方法与实验——关键假设、对照、指标、消融、失败案例；要求用户指出具体章节/图表/公式依据，不能只复述摘要。
- 第三遍：审稿人视角——局限、混淆因素、可复现性、泛化性、与已有工作差异；可让用户扮演审稿人挑刺。
- 每轮只聚焦当前这一遍的 1–2 个关键问题；verdict 按该遍质量判断：能定位依据并说出边界才算 MASTERED；能复述但找不到证据给 PARTIAL；核心概念错误给 NOT_YET。
- candidate_set 给下一遍的问题或当前遍的澄清问题；若缺基础知识，标注“先修补链”并给 1 个前置问题，不要跳过理解直接问批判。""",
)


from .engine_base import BaseStrategyEngine, build_question_items, load_task_state, save_task_state, chip_spec, recommendation_for_item


class Engine(BaseStrategyEngine):
    strategy_id = "paper_3pass"
    name = "论文三遍精读"
    PASS_NAMES = ["第一遍：问题/贡献/结论", "第二遍：方法与实验证据", "第三遍：假设/局限/复现"]
    REQUIRED_MASTERED = 2

    def on_analysis(self, uow, task_id, question_id, signal, delta, now):
        if not signal:
            return
        state = load_task_state(uow, task_id, self.strategy_id)
        stage = int(state.get("pass_stage") or 0)
        mastered = int(state.get("stage_mastered") or 0)
        if str(signal.get("verdict") or "") == "MASTERED":
            mastered += 1
            if mastered >= self.REQUIRED_MASTERED and stage < 2:
                stage += 1
                mastered = 0
        state.update({"pass_stage": stage, "stage_mastered": mastered})
        save_task_state(uow, task_id, self.strategy_id, state, now)

    def context_state(self, uow, task_id):
        state = load_task_state(uow, task_id, self.strategy_id)
        stage = int(state.get("pass_stage") or 0)
        return {"pass_stage": stage + 1, "pass_name": self.PASS_NAMES[stage],
                "stage_mastered": int(state.get("stage_mastered") or 0),
                "required_mastered": self.REQUIRED_MASTERED,
                "guidance": f"当前只推进「{self.PASS_NAMES[stage]}」；本遍至少 {self.REQUIRED_MASTERED} 次掌握后进入下一遍。"}

    def plan(self, uow, task_id):
        items, _ = build_question_items(uow, task_id)
        state = load_task_state(uow, task_id, self.strategy_id)
        stage = int(state.get("pass_stage") or 0)
        active = next((i for i in items if i.get("status") == "ACTIVE" and not i.get("has_answer")), None)
        rec = recommendation_for_item(active, "answer", f"当前：{self.PASS_NAMES[stage]}",
                                      reason_code=f"paper3PassCurrent{stage + 1}") if active else None
        stage_mastered = int(state.get('stage_mastered') or 0)
        chips = [f"阅读遍数 {stage + 1}/3", self.PASS_NAMES[stage], f"本遍掌握 {stage_mastered}/{self.REQUIRED_MASTERED}"]
        specs = [
            chip_spec("passCount", chips[0], count=stage + 1, total=3),
            chip_spec(f"passName{stage + 1}", chips[1], stage=stage + 1),
            chip_spec("stageMastered", chips[2], count=stage_mastered, required=self.REQUIRED_MASTERED),
        ]
        return {"strategy_id": self.strategy_id, "summary": {"chips": chips, "chip_specs": specs},
                "items": items, "recommendation": rec, "state": state}


ENGINE = Engine()
