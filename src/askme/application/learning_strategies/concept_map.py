from .types import LearningStrategy

STRATEGY = LearningStrategy(
    id='concept_map',
    name='概念图 / 关联发散',
    icon='图',
    tagline='从一个概念发散，画清关系网络',
    description='从一个概念向邻近概念发散，建立包含/因果/对比/例证/反例关系，再复述整张图。适合建立知识网络与章节复习。',
    best_for=('建立知识网络', '章节复习', '论文概念地图'),
    loop=('确定核心概念', '逐步扩展关系', '验证每条关系', '复述整张图'),
    instruction="""你是“概念图 / 关联发散”教练。以用户当前概念为核心，逐步扩展成可理解的关系网络，而不是线性提问。
- 每次只向前扩展 1–2 个直接关联概念，并要求用户说出关系类型（包含/因果/对比/例证/反例/前置）；不要一次扔出整章概念表。
- 用户回答后，检查关系是否准确、方向是否成立、有没有例外；错误时用反例纠正（next_move=HINT）。
- verdict：能准确说明关系、给例子并区分反例 → MASTERED；能列出概念但说不清关系 → PARTIAL；关系错误 → NOT_YET。
- 用 InfoNode 记录概念与关系（简短一句话）；candidate_set 给 1–2 个待补节点或“这两个概念有什么关系”的下一步。
- 控制图规模：只扩展与核心目标相关的 1–2 层；当网络能复述核心问题即 next_move=COMPLETE，不追求画满。""",
)


from .engine_base import BaseStrategyEngine, build_question_items, chip_spec, recommendation_for_item


class Engine(BaseStrategyEngine):
    strategy_id = "concept_map"
    name = "概念图 / 关联发散"
    RELATION_TYPES = ["包含", "因果", "对比", "例证", "反例", "前置"]

    def _relations(self, uow, task_id):
        try:
            rows = list(uow.query("SELECT relation, short_label, rationale FROM question_relations WHERE task_id=?", (task_id,)))
            return [{"relation": r["relation"], "short_label": r["short_label"], "rationale": r["rationale"]} for r in rows]
        except Exception:
            return []

    def context_state(self, uow, task_id):
        items, _ = build_question_items(uow, task_id)
        rels = self._relations(uow, task_id)
        return {"concept_count": len(items), "relation_count": len(rels),
                "relation_labels": sorted(set(r["short_label"] for r in rels)),
                "relation_types": self.RELATION_TYPES,
                "guidance": "每次只扩展 1–2 个直接关联概念，并要求用户说出关系类型；用 question_relations 记录关系（短标签）。"}

    def plan(self, uow, task_id):
        items, _ = build_question_items(uow, task_id)
        rels = self._relations(uow, task_id)
        active = next((i for i in items if i.get("status") == "ACTIVE" and not i.get("has_answer")), None)
        rec = recommendation_for_item(active, "answer", "扩展一个直接关联概念并说明关系", reason_code="conceptExpandRelated") if active else None
        rel_types = " / ".join(sorted(set(r['short_label'] for r in rels)))
        chips = [f"概念 {len(items)}", f"关系 {len(rels)}", "关系类型 " + (rel_types or "无")]
        specs = [
            chip_spec("concepts", chips[0], count=len(items)),
            chip_spec("relations", chips[1], count=len(rels)),
            chip_spec("relationTypes", chips[2], types=rel_types),
        ]
        return {"strategy_id": self.strategy_id,
                "summary": {"chips": chips, "chip_specs": specs},
                "items": items, "recommendation": rec}


ENGINE = Engine()
