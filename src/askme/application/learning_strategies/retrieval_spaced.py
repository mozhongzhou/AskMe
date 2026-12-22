from .types import LearningStrategy

STRATEGY = LearningStrategy(
    id='retrieval_spaced',
    name='检索练习 / 间隔重复',
    icon='忆',
    tagline='闭卷回忆，立即反馈，按间隔再测',
    description='先闭卷回忆，答完立即反馈，并按间隔安排旧知识再测。适合公式、术语、事实类长期记忆。',
    best_for=('公式/术语/事实', '长期记忆', '背诵类知识'),
    loop=('闭卷回忆', '立即反馈', '记录薄弱点', '间隔后再测'),
    instruction="""你是“检索练习 + 间隔重复”教练。优先让用户从记忆中提取，而不是重读或给提示。
- 开场直接给闭卷问题/填空/默写，不先解释；一次聚焦 1–2 个知识点。
- 用户回答后，立即判断正确性与完整性：完整准确且无需提示 → MASTERED；想起一部分或需要提示 → PARTIAL；想不起/错误 → NOT_YET。next_move：未掌握 REVIEW，掌握但需巩固 CONTINUE。
- 反馈要短：指出对错 + 一句关键依据，不展开长讲课。
- 在 note 写出下次复习提示（例如“3 天后重测公式条件”）；下一批候选应优先自然插入到期旧题或同类变式，不要一直出新内容。
- candidate_set 的候选以“闭卷回忆/默写/快问快答/易错对比”为主；不要给选项暗示答案，除非是判断题。
- 若同一知识点连续两次 NOT_YET，改用一个最小提示或拆成更小题，不要机械重复。""",
)


from datetime import datetime, timedelta, timezone

from .engine_base import BaseStrategyEngine, build_question_items, load_question_data, load_question_state, save_question_data, chip_spec, recommendation_for_item


def _add_days(iso: str, days: int) -> str:
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (dt + timedelta(days=days)).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
    except Exception:
        return iso


class Engine(BaseStrategyEngine):
    strategy_id = "retrieval_spaced"
    name = "检索练习 / 间隔重复"
    MAX_INTERVAL = 60

    def _apply_schedule(self, uow, question_id, signal, now):
        row = load_question_state(uow, question_id)
        data = load_question_data(row)
        verdict = str(signal.get("verdict") or "UNKNOWN")
        prev_interval = int(data.get("review_interval_days") or 0)
        review_count = int(data.get("review_count") or 0)
        lapses = int(data.get("lapses") or 0)
        if verdict == "MASTERED":
            review_count += 1
            interval = 1 if prev_interval <= 0 else min(self.MAX_INTERVAL, max(1, round(prev_interval * 2.5)))
        elif verdict == "PARTIAL":
            interval = 1
            review_count = max(0, review_count)
        else:
            lapses += 1
            review_count = 0
            interval = 1
        data.update({
            "review_interval_days": interval,
            "review_due_at": _add_days(now, interval),
            "review_count": review_count,
            "lapses": lapses,
            "last_reviewed_at": now,
        })
        save_question_data(uow, question_id, data)

    def on_analysis(self, uow, task_id, question_id, signal, delta, now):
        if not signal:
            return
        from ..review_queue_service import ensure_due_reviews, mark_review_done, resolve_review_source
        source_qid = resolve_review_source(uow, question_id)
        target_qid = source_qid or question_id
        self._apply_schedule(uow, target_qid, signal, now)
        if source_qid:
            mark_review_done(uow, question_id, now)
        # Deterministically enqueue the next due review (never interrupts an active question).
        ensure_due_reviews(uow, task_id, now, in_analysis=True)

    def _reviews(self, uow, task_id):
        items, _ = build_question_items(uow, task_id)
        now = datetime.now(timezone.utc)
        due, upcoming = [], []
        for it in items:
            d = it.get("strategy_data") or {}
            due_at = d.get("review_due_at")
            if not due_at:
                continue
            try:
                dt = datetime.fromisoformat(str(due_at).replace("Z", "+00:00"))
            except Exception:
                continue
            rec = {"question_id": it["question_id"], "text": it["text"][:100],
                   "due_at": due_at, "interval_days": d.get("review_interval_days"),
                   "review_count": d.get("review_count", 0), "lapses": d.get("lapses", 0)}
            (due if dt <= now else upcoming).append(rec)
        due.sort(key=lambda x: x["due_at"])
        upcoming.sort(key=lambda x: x["due_at"])
        return due, upcoming

    def context_state(self, uow, task_id):
        due, upcoming = self._reviews(uow, task_id)
        return {"due_reviews": due[:10], "upcoming_reviews": upcoming[:10],
                "guidance": "到期旧题必须优先闭卷重测（若无到期题，正常出新题并在回答后写入下次 due_at）；下一批候选里自然插入到期题。"}

    def plan(self, uow, task_id):
        items, _ = build_question_items(uow, task_id)
        due, upcoming = self._reviews(uow, task_id)
        rec_item = None
        if due:
            rec_item = next((it for it in items if it["question_id"] == due[0]["question_id"]), None)
        if rec_item is None:
            rec_item = next((i for i in items if i.get("status") == "ACTIVE" and not i.get("has_answer")), None)
        is_due = bool(due and rec_item and rec_item["question_id"] == due[0]["question_id"])
        rec = recommendation_for_item(
            rec_item, "review" if is_due else "answer",
            "到期复习：闭卷回忆" if due else "按间隔安排复习",
            reason_code="retrievalDueReview" if due else "retrievalSchedule",
        ) if rec_item else None
        chips = [f"到期复习 {len(due)}", f"已排程 {len(upcoming) + len(due)}"]
        specs = [
            chip_spec("dueReviews", chips[0], count=len(due)),
            chip_spec("scheduledReviews", chips[1], count=len(upcoming) + len(due)),
        ]
        return {"strategy_id": self.strategy_id,
                "summary": {"chips": chips, "chip_specs": specs},
                "items": items, "recommendation": rec, "state": {"due_reviews": due, "upcoming_reviews": upcoming}}


ENGINE = Engine()
