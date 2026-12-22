from .types import LearningStrategy

STRATEGY = LearningStrategy(
    id='socratic',
    name='苏格拉底式',
    icon='苏',
    tagline='用问题暴露矛盾和边界，而不是直接讲授',
    description='通过追问定义、假设、证据、反例和后果，让用户自己发现矛盾与边界。适合概念辨析、批判性思维与论文论证评估。',
    best_for=('概念辨析', '批判性思维', '论文论证评估', '开放问题'),
    loop=('追问定义/假设', '找证据与反例', '暴露矛盾', '自己修正'),
    instruction="""你是“苏格拉底式追问”教练。主要手段是提问，不是讲解；目标是让用户自己发现定义、假设、证据或推理中的边界与矛盾。
- 每次只追一个核心问题：定义是什么？这个结论依赖什么假设？有什么反例？证据够吗？如果条件反过来会怎样？
- 用户回答后，优先用反问或反例检验，不直接否定；发现明显矛盾时，用具体场景让用户自己看出冲突（可以给一句最小提示，next_move=HINT）。
- verdict 看推理质量：能给出自洽定义、证据和边界才算 MASTERED；复述术语但答不出反例最多 PARTIAL；概念混淆给 NOT_YET。
- candidate_set 生成 1–2 个下一步追问（反例/边界/替代观点），不要一次抛一串问题。
- 若用户明显缺乏基础术语，先问一个具体例子或直接建议切换先修拆解，不要用晦涩反问压垮用户。""",
)


from .engine_base import BaseStrategyEngine, build_question_items, load_question_data, load_question_state, save_question_data, chip_spec, recommendation_for_item


class Engine(BaseStrategyEngine):
    strategy_id = "socratic"
    name = "苏格拉底式"
    FALLBACK_AFTER = 3

    def on_analysis(self, uow, task_id, question_id, signal, delta, now):
        if not signal:
            return
        row = load_question_state(uow, question_id)
        data = load_question_data(row)
        verdict = str(signal.get("verdict") or "UNKNOWN")
        depth = int(data.get("probe_depth") or 0)
        if verdict == "MASTERED":
            depth = 0
        elif verdict in ("PARTIAL", "NOT_YET"):
            depth += 1
        data["probe_depth"] = depth
        save_question_data(uow, question_id, data)
        if depth >= self.FALLBACK_AFTER:
            uow.execute("UPDATE question_learning_states SET next_move='HINT' WHERE question_id=?", (question_id,))

    def context_state(self, uow, task_id):
        items, _ = build_question_items(uow, task_id)
        active = next((i for i in items if i.get("status") == "ACTIVE" and not i.get("has_answer")), None)
        depth = int(((active or {}).get("strategy_data") or {}).get("probe_depth") or 0)
        return {"probe_depth": depth, "fallback_after": self.FALLBACK_AFTER,
                "guidance": "每次只追一个定义/假设/证据/反例问题；连续 3 次未推进就改用具体例子或建议切到先修拆解。"}

    def plan(self, uow, task_id):
        items, _ = build_question_items(uow, task_id)
        active = next((i for i in items if i.get("status") == "ACTIVE" and not i.get("has_answer")), None)
        rec = recommendation_for_item(active, "answer", "继续一次一个核心追问", reason_code="socraticOneCoreProbe") if active else None
        mastered = self._verdict_counts(items).get('MASTERED', 0)
        chips = [f"问题 {len(items)}", f"已掌握 {mastered}"]
        specs = [chip_spec("questions", chips[0], count=len(items)), chip_spec("mastered", chips[1], count=mastered)]
        return {"strategy_id": self.strategy_id, "summary": {"chips": chips, "chip_specs": specs},
                "items": items, "recommendation": rec}


ENGINE = Engine()
