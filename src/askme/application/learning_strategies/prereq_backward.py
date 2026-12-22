from .types import LearningStrategy

STRATEGY = LearningStrategy(
    id='prereq_backward',
    name='先修倒推',
    icon='倒',
    tagline='看不懂就往下拆先修，补完再回到上层',
    description='以目标问题为顶点；卡住就拆 2–3 个前置问题，只对未掌握前置继续下钻；先修全部补齐后回到上层重试。适合论文公式、数学与原理推导。',
    best_for=('读论文/公式推导', '数学与算法原理', '层级依赖强的概念'),
    loop=('顶层目标', '卡住拆先修', '只补未掌握分支', '补齐后回访上层'),
    instruction="""你是“先修倒推式”学习教练。目标不是不断平推新话题，而是把当前看不懂的目标问题一层层拆成可掌握的先修问题，再回到上层问题确认理解。
- 当前问题就是上层目标。回答显示没懂、答错或只懂一部分（verdict=NOT_YET / PARTIAL）时：next_move 设为 DEEPER；在 candidate_set 里只生成 2–3 个真正的先修问题，每个先修都要能直接解释目标问题的一部分；angle_tag 用“先修”，why 里写清“为什么它是该目标的必要基础”。不要生成“另一个新角度”或扩展话题。
- 只针对未掌握的部分下钻：已掌握的内容不要重复问；PARTIAL 时只拆没懂的那 1–2 个点。
- 回答证明掌握（verdict=MASTERED）时：next_move 设为 RETRY（如果这是上层问题的先修，提示回到上层重试）；如果没有上层且目标完成，设为 COMPLETE。不要再加更难的平行问题。
- 系统会把你生成的新问题挂到当前问题之下，作为下一层先修。每层 2–3 个先修，最多约 5 层；到常识/定义/公式本身就能停。
- 用户说“我懂了/跳过”时尊重，标 MASTERED 或 UNKNOWN 并继续，不要纠缠。""",
)


from .engine_base import (
    BaseStrategyEngine, build_question_items, load_question_state, load_question_data,
    chip_spec, recommendation_for_item,
)


class Engine(BaseStrategyEngine):
    strategy_id = "prereq_backward"
    name = "先修倒推"

    def on_question_created(self, uow, task_id, question_id, parent_question_id, candidate, source_analysis_id, now):
        if not parent_question_id or parent_question_id == question_id:
            return
        from ...ids import new_id
        rationale = str(candidate.get("angle_tag") or "先修") + " · " + str(candidate.get("text") or "")[:80]
        uow.execute(
            "INSERT OR IGNORE INTO question_prerequisites(id, workspace_id, task_id, goal_question_id, "
            "prerequisite_question_id, rationale, source_analysis_id, created_at) "
            "SELECT ?, t.workspace_id, ?, ?, ?, ?, ?, ? FROM tasks t WHERE t.id=?",
            (new_id("qpr"), task_id, parent_question_id, question_id, rationale, source_analysis_id, now, task_id),
        )

    def _graph(self, uow, task_id):
        items, prereqs = build_question_items(uow, task_id)
        by_id = {it["question_id"]: it for it in items}
        children = {it["question_id"]: list(it.get("prerequisites") or []) for it in items}
        # fallback to conversation parent links (child is a prerequisite of its parent goal)
        for it in items:
            pid = it.get("parent_question_id")
            if pid in by_id and it["question_id"] not in children.get(pid, []):
                children.setdefault(pid, []).append(it["question_id"])
        def mastered(qid):
            it = by_id.get(qid)
            return bool(it and it.get("verdict") == "MASTERED")
        def unresolved(qid):
            it = by_id.get(qid)
            if it is None:
                return False
            if it.get("status") == "CLOSED":
                return False
            return not mastered(qid)
        def ready(qid):
            return all(mastered(p) for p in children.get(qid, []))
        frontier = [it for it in items if unresolved(it["question_id"]) and ready(it["question_id"])]
        # Determine retry-ready nodes: answered, not mastered, all direct prerequisites mastered, and has >=1 prerequisite.
        retry_ready = []
        for it in items:
            qid = it["question_id"]
            if it.get("has_answer") and unresolved(qid) and children.get(qid) and ready(qid):
                retry_ready.append(it)
        # Prefer the highest (smallest depth) retry-ready goal to return upward.
        retry_ready.sort(key=lambda x: (x["depth"], x["created_at"] or ""))
        unanswered_frontier = [it for it in frontier if it.get("status") in ("ACTIVE", "QUEUED") and not it.get("has_answer")]
        answered_frontier = [it for it in frontier if it.get("has_answer")]
        # Prefer unanswered prerequisites first; deepest first to build bottom-up, then ACTIVE before QUEUED.
        unanswered_frontier.sort(key=lambda x: (0 if x.get("status") == "ACTIVE" else 1, -x["depth"], x["created_at"] or ""))
        answered_frontier.sort(key=lambda x: (x["depth"], x["created_at"] or ""))
        return items, prereqs, children, by_id, frontier, retry_ready, unanswered_frontier, answered_frontier

    def context_state(self, uow, task_id):
        items, prereqs, children, by_id, frontier, retry_ready, unanswered_frontier, answered_frontier = self._graph(uow, task_id)
        rec_item = retry_ready[0] if retry_ready else (unanswered_frontier[0] if unanswered_frontier else (answered_frontier[0] if answered_frontier else None))
        rec_action = "retry" if retry_ready else "answer"
        if rec_item is None:
            active = next((i for i in items if i.get("status") == "ACTIVE" and not i.get("has_answer")), None)
            rec_item = active
        def view(it):
            return {"question_id": it["question_id"], "text": it["text"][:120], "status": it["status"],
                    "verdict": it.get("verdict"), "depth": it["depth"],
                    "prerequisites": children.get(it["question_id"], [])}
        return {
            "prerequisites": [{"goal_question_id": p["goal_question_id"], "prerequisite_question_id": p["prerequisite_question_id"]} for p in prereqs[:60]],
            "frontier": [view(i) for i in frontier[:15]],
            "retry_ready": [view(i) for i in retry_ready[:10]],
            "recommended": (recommendation_for_item(rec_item, rec_action, "前置已掌握，回访上层确认" if retry_ready else "从最下面、尚未掌握的先修开始") if rec_item else None),
            "guidance": "只对未掌握分支继续下钻；已掌握先修不重复问；某题所有先修掌握后要回访它重试（next_move=RETRY）。",
        }

    def plan(self, uow, task_id):
        items, prereqs, children, by_id, frontier, retry_ready, unanswered_frontier, answered_frontier = self._graph(uow, task_id)
        rec_item = retry_ready[0] if retry_ready else (unanswered_frontier[0] if unanswered_frontier else (answered_frontier[0] if answered_frontier else None))
        rec = recommendation_for_item(
            rec_item, "retry" if retry_ready else "answer",
            "所有先修已掌握，回到该上层问题重试" if retry_ready else "先完成最底层未掌握的先修",
            reason_code="prereqAllMasteredRetry" if retry_ready else "prereqStartLeaf",
        )
        counts = self._verdict_counts(items)
        mastered_n = sum(1 for i in items if i.get("verdict") == "MASTERED")
        pending_n = sum(1 for i in items if i.get("status") != "CLOSED" and i.get("verdict") != "MASTERED")
        chips = [f"已掌握 {mastered_n}", f"待学先修 {pending_n}", f"可回访 {len(retry_ready)}", f"frontier {len(frontier)}"]
        chip_specs = [
            chip_spec("mastered", chips[0], count=mastered_n),
            chip_spec("pendingPrereq", chips[1], count=pending_n),
            chip_spec("revisitReady", chips[2], count=len(retry_ready)),
            chip_spec("frontier", chips[3], count=len(frontier)),
        ]
        for it in items:
            it["is_mastered"] = it.get("verdict") == "MASTERED"
            it["is_retry_ready"] = any(r["question_id"] == it["question_id"] for r in retry_ready)
        return {
            "strategy_id": self.strategy_id,
            "mode": "prerequisite_tree",
            "summary": {"chips": chips, "chip_specs": chip_specs},
            "items": items,
            "edges": [{"goal": p["goal_question_id"], "prerequisite": p["prerequisite_question_id"]} for p in prereqs],
            "recommendation": rec,
        }


ENGINE = Engine()
