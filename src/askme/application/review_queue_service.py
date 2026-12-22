"""Deterministic spaced-review queue for the retrieval_spaced strategy."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from ..ids import new_id
from ..timeutil import now_iso


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _data_of(row: Any) -> dict[str, Any]:
    raw = row["strategy_data_json"] if "strategy_data_json" in row.keys() else None
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def ensure_due_reviews(uow, task_id: str, now: str | None = None, *, in_analysis: bool = False) -> dict[str, Any] | None:
    """Create one due review question when it is safe to do so.

    - Only active for tasks whose learning.strategy is retrieval_spaced.
    - Never interrupts an already active question; returns None until the task is idle.
    - Creates a deterministic review question (ACTIVE) linked to the source question and
      records it in review_queue (ENQUEUED).  Safe to call repeatedly.
    """
    from .learning_strategies.engine_base import task_strategy_id
    now = now or now_iso()
    if task_strategy_id(uow, task_id) != "retrieval_spaced":
        return None
    task = uow.query_one("SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,))
    if task is None:
        return None
    active = uow.query_one(
        "SELECT id FROM question_nodes WHERE task_id=? AND status IN ('ACTIVE','QUEUED') LIMIT 1", (task_id,)
    )
    if active is not None:
        return None
    # Find due answered questions ordered by earliest due time.
    rows = list(uow.query(
        "SELECT q.*, ls.strategy_data_json, ls.verdict AS learn_verdict "
        "FROM question_nodes q JOIN question_learning_states ls ON ls.question_id=q.id "
        "WHERE q.task_id=? AND q.status='ANSWERED' AND ls.verdict IS NOT NULL "
        "ORDER BY q.answered_at, q.id", (task_id,)
    ))
    now_dt = _parse_iso(now) or datetime.now(timezone.utc)
    due: list[tuple[datetime, Any, dict[str, Any]]] = []
    for r in rows:
        data = _data_of(r)
        due_dt = _parse_iso(data.get("review_due_at"))
        if due_dt is None or due_dt > now_dt:
            continue
        exists = uow.query_one(
            "SELECT id, status FROM review_queue WHERE task_id=? AND source_question_id=? AND due_at=?",
            (task_id, r["id"], data.get("review_due_at")),
        )
        if exists is not None and exists["status"] in ("ENQUEUED", "DONE", "CANCELLED"):
            continue
        due.append((due_dt, r, data))
    if not due:
        return None
    due.sort(key=lambda item: (item[0], item[1]["id"]))
    _dt, src, data = due[0]
    from .branches_service import (
        ensure_task_root_branch, next_queue_position, refresh_task_projection, bump_branch_revision,
    )
    from .revisions import bump_graph_revision
    from .questioning import task_questioning_method
    root_branch = ensure_task_root_branch(uow, task)
    branch_id = (src["branch_id"] if "branch_id" in src.keys() and src["branch_id"] else root_branch["id"])
    branch = uow.query_one("SELECT * FROM interview_branches WHERE id=?", (branch_id,)) or root_branch
    qid = new_id("q")
    text = "复习：" + str(src["text"] or "")[:500]
    options_json = src["options_json"] if "options_json" in src.keys() and src["options_json"] else "[]"
    qmethod = src["questioning_method"] if "questioning_method" in src.keys() and src["questioning_method"] else task_questioning_method(uow, task_id, text)
    qpos = next_queue_position(uow, branch["id"])
    uow.execute(
        "INSERT INTO question_nodes(id, task_id, branch_id, parent_question_id, candidate_set_id, source_candidate_id, "
        "generation_mode, queue_position, text, why_purpose, why_wanted_info, why_helps_with, options_json, "
        "status, revision, created_at, activated_at, questioning_method) VALUES (?,?,?,?,NULL,NULL,?,?,?,?,?,?,?,?,?,?,?,?)",
        (qid, task_id, branch["id"], src["id"], "brainstorm", qpos, text,
         "间隔复习：闭卷回忆上次内容", "不看提示回忆并解释关键点", "巩固长期记忆并更新复习间隔",
         options_json, "ACTIVE", 1, now, now, qmethod),
    )
    row = uow.query_one(
        "SELECT id FROM review_queue WHERE task_id=? AND source_question_id=? AND due_at=?",
        (task_id, src["id"], data.get("review_due_at")),
    )
    if row is None:
        rqid = new_id("rev")
        uow.execute(
            "INSERT INTO review_queue(id, workspace_id, task_id, source_question_id, review_question_id, due_at, "
            "status, created_at, enqueued_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (rqid, task["workspace_id"], task_id, src["id"], qid, str(data.get("review_due_at")), "ENQUEUED", now, now),
        )
    else:
        rqid = row["id"]
        uow.execute(
            "UPDATE review_queue SET review_question_id=?, status='ENQUEUED', enqueued_at=? WHERE id=?",
            (qid, now, rqid),
        )
    bump_branch_revision(uow, branch["id"])
    if not in_analysis:
        projection = refresh_task_projection(uow, task_id)
        uow.execute(
            "UPDATE tasks SET current_question_id=?, graph_revision=COALESCE(graph_revision,0)+1, updated_at=? WHERE id=?",
            (projection["current_question_id"], now, task_id),
        )
    return {"review_queue_id": rqid, "question_id": qid, "source_question_id": src["id"], "due_at": data.get("review_due_at")}


def ensure_due_reviews_for_task(db, task_id: str) -> dict[str, Any] | None:
    import logging
    from .tx import UnitOfWork
    uow = UnitOfWork(db)
    try:
        with uow.transaction():
            return ensure_due_reviews(uow, task_id)
    except Exception:
        logging.getLogger(__name__).exception("due review enqueue failed")
        return None


def resolve_review_source(uow, review_question_id: str) -> str | None:
    row = uow.query_one(
        "SELECT source_question_id FROM review_queue WHERE review_question_id=? AND status='ENQUEUED' LIMIT 1",
        (review_question_id,),
    )
    return row["source_question_id"] if row is not None else None


def mark_review_done(uow, review_question_id: str, now: str) -> None:
    uow.execute(
        "UPDATE review_queue SET status='DONE', done_at=? WHERE review_question_id=? AND status IN ('ENQUEUED','PENDING')",
        (now, review_question_id),
    )
