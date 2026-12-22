"""Branches service for AskMe (P2-04 B6).

Branch is the unit of parallel exploration. ACTIVE-question uniqueness is
enforced per branch by the partial unique index from migration 0003.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from ..errors import LegacyReadOnlyError, NotFoundError, ValidationError
from ..ids import new_id
from ..timeutil import now_iso
from .revisions import bump_branch_revision, ensure_task_root_branch
from .tx import UnitOfWork


def multi_branch_enabled(config: Any, settings: Mapping[str, Any] | None = None) -> bool:
    return bool(config.effective("product.branch.multi_branch_enabled", settings or {}))


def _loads(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def branch_question_counts(uow: UnitOfWork, branch_id: str) -> dict[str, int]:
    rows = list(uow.query(
        "SELECT status, COUNT(*) AS c FROM question_nodes WHERE branch_id=? GROUP BY status",
        (branch_id,),
    ))
    counts = {str(r["status"]).lower(): int(r["c"]) for r in rows}
    counts["total"] = sum(counts.values())
    return counts


def branch_view(uow: UnitOfWork, row: Mapping[str, Any], *, task: Mapping[str, Any] | None = None) -> dict[str, Any]:
    task_row = task
    if task_row is None:
        task_row = uow.query_one("SELECT * FROM tasks WHERE id=?", (row["task_id"],))
    cov = uow.query_one("SELECT * FROM branch_coverage WHERE branch_id=?", (row["id"],))
    active = uow.query_one(
        "SELECT * FROM question_nodes WHERE branch_id=? AND status='ACTIVE' "
        "ORDER BY queue_position, id LIMIT 1",
        (row["id"],),
    )
    counts = branch_question_counts(uow, row["id"])
    origin_q = None
    if row["origin_question_id"]:
        q = uow.query_one("SELECT id, text, status FROM question_nodes WHERE id=?", (row["origin_question_id"],))
        if q is not None:
            origin_q = {"question_id": q["id"], "text": q["text"], "status": q["status"]}
    parent = None
    if row["parent_branch_id"]:
        p = uow.query_one("SELECT id, label FROM interview_branches WHERE id=?", (row["parent_branch_id"],))
        if p is not None:
            parent = {"branch_id": p["id"], "label": p["label"]}
    return {
        "branch_id": row["id"],
        "task_id": row["task_id"],
        "parent_branch_id": row["parent_branch_id"],
        "parent": parent,
        "origin_kind": row["origin_kind"],
        "origin_question_id": row["origin_question_id"],
        "origin_question": origin_q,
        "origin_analysis_id": row["origin_analysis_id"],
        "origin_candidate_id": row["origin_candidate_id"],
        "label": row["label"],
        "angle_tag": row["angle_tag"],
        "status": row["status"],
        "revision": int(row["revision"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "closed_at": row["closed_at"],
        "coverage": {
            "touched_areas": _loads(cov["touched_areas_json"], []) if cov else [],
            "open_questions": _loads(cov["open_questions_json"], []) if cov else [],
        } if cov else {"touched_areas": [], "open_questions": []},
        "question_counts": counts,
        "active_question": None if active is None else {
            "question_id": active["id"],
            "text": active["text"],
            "revision": int(active["revision"]) if active["revision"] is not None else 1,
            "queue_position": int(active["queue_position"]),
        },
        "read_only": bool(task_row is not None and task_row["compat_mode"] == "LEGACY_READ_ONLY"),
    }


def list_branches(uow: UnitOfWork, task_id: str) -> list[dict[str, Any]]:
    task = uow.query_one("SELECT * FROM tasks WHERE id=?", (task_id,))
    if task is None:
        raise NotFoundError(f"task not found: {task_id}")
    ensure_task_root_branch(uow, task)
    rows = list(uow.query(
        "SELECT * FROM interview_branches WHERE task_id=? ORDER BY created_at, id", (task_id,)
    ))
    return [branch_view(uow, r, task=task) for r in rows]


def _is_multi_branch_pattern(uow: UnitOfWork, task_id: str) -> bool:
    active = uow.query_one(
        "SELECT COUNT(*) AS c FROM question_nodes WHERE task_id=? AND status='ACTIVE'", (task_id,)
    )
    if int(active["c"]) > 1:
        return True
    branch_count = uow.query_one(
        "SELECT COUNT(DISTINCT branch_id) AS c FROM question_nodes "
        "WHERE task_id=? AND branch_id IS NOT NULL",
        (task_id,),
    )
    if int(branch_count["c"]) > 1:
        return True
    branches = uow.query_one(
        "SELECT COUNT(*) AS c FROM interview_branches WHERE task_id=? ", (task_id,)
    )
    return int(branches["c"]) > 1


def _consistency_ok(uow: UnitOfWork, task_id: str) -> bool:
    bad_q = uow.query_one(
        "SELECT COUNT(*) AS c FROM question_nodes q "
        "LEFT JOIN interview_branches b ON b.id=q.branch_id "
        "WHERE q.task_id=? AND (q.branch_id IS NULL OR b.id IS NULL OR b.task_id<>q.task_id)",
        (task_id,),
    )
    if int(bad_q["c"]) > 0:
        return False
    dup = uow.query_one(
        "SELECT branch_id, COUNT(*) AS c FROM question_nodes "
        "WHERE task_id=? AND status='ACTIVE' AND branch_id IS NOT NULL "
        "GROUP BY branch_id HAVING COUNT(*) > 1 LIMIT 1",
        (task_id,),
    )
    return dup is None


def _load_settings(uow: UnitOfWork, task_id: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for row in uow.query("SELECT key, value_json FROM task_settings WHERE task_id=?", (task_id,)):
        out[row["key"]] = _loads(row["value_json"], None)
    return out


def sync_task_compat_mode_committed(db: Any, config: Any, task_id: str) -> None:
    """Persist compat_mode sync in its own transaction (survives a later write rejection)."""
    uow = UnitOfWork(db)
    with uow.transaction():
        task = uow.get_task(task_id)
        if task is None:
            return
        sync_task_compat_mode(uow, task, config, _load_settings(uow, task_id))


def sync_task_compat_mode(uow: UnitOfWork, task: Mapping[str, Any], config: Any,
                          settings: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
    """Synchronize compat_mode with the feature flag before a write/read decision.

    - Flag off + multi-branch pattern => task becomes LEGACY_READ_ONLY.
    - Flag on does NOT auto-clear LEGACY_READ_ONLY; explicit reconcile is required
      after doctor/consistency verification.
    """
    if multi_branch_enabled(config, settings):
        return task
    if task["compat_mode"] == "LEGACY_READ_ONLY":
        return task
    if _is_multi_branch_pattern(uow, task["id"]):
        now = now_iso()
        uow.execute(
            "UPDATE tasks SET compat_mode='LEGACY_READ_ONLY', updated_at=? WHERE id=?",
            (now, task["id"]),
        )
        row = uow.query_one("SELECT * FROM tasks WHERE id=?", (task["id"],))
        return row if row is not None else task
    return task


def require_task_writable(uow: UnitOfWork, config: Any, task: Mapping[str, Any],
                          settings: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
    row = sync_task_compat_mode(uow, task, config, settings)
    if row["compat_mode"] == "LEGACY_READ_ONLY":
        raise LegacyReadOnlyError(
            "task is read-only because multi-branch mode was disabled while multiple "
            "branches/ACTIVE questions existed; re-enable multi-branch and reconcile first",
            details={"task_id": row["id"], "compat_mode": row["compat_mode"]},
        )
    return row


def reconcile_task_compat_mode(uow: UnitOfWork, task_id: str, config: Any) -> dict[str, Any]:
    """Doctor-style reconcile: only clears LEGACY_READ_ONLY when flag is on and graph is consistent."""
    task = uow.query_one("SELECT * FROM tasks WHERE id=?", (task_id,))
    if task is None:
        raise NotFoundError(f"task not found: {task_id}")
    enabled = multi_branch_enabled(config)
    before = task["compat_mode"]
    if not enabled:
        row = sync_task_compat_mode(uow, task, config)
        return {"task_id": task_id, "flag_enabled": False, "before": before,
                "after": row["compat_mode"], "reset": False}
    if before == "LEGACY_READ_ONLY":
        if not _consistency_ok(uow, task_id):
            return {"task_id": task_id, "flag_enabled": True, "before": before,
                    "after": before, "reset": False, "reason": "INCONSISTENT_BRANCH_DATA"}
        uow.execute(
            "UPDATE tasks SET compat_mode='NORMAL', updated_at=? WHERE id=?",
            (now_iso(), task_id),
        )
        return {"task_id": task_id, "flag_enabled": True, "before": before,
                "after": "NORMAL", "reset": True}
    return {"task_id": task_id, "flag_enabled": True, "before": before,
            "after": before, "reset": False}


def reconcile_all_compat_modes(db: Any, config: Any) -> dict[str, Any]:
    uow = UnitOfWork(db)
    with uow.transaction():
        tasks = list(uow.query("SELECT id FROM tasks ORDER BY id"))
        results = [reconcile_task_compat_mode(uow, t["id"], config) for t in tasks]
    return {
        "flag_enabled": multi_branch_enabled(config),
        "tasks": results,
        "read_only_count": sum(1 for r in results if r["after"] == "LEGACY_READ_ONLY"),
        "reset_count": sum(1 for r in results if r.get("reset")),
    }


def create_branch(
    uow: UnitOfWork,
    task: Mapping[str, Any],
    *,
    origin_kind: str,
    parent_branch_id: str | None = None,
    origin_question_id: str | None = None,
    origin_analysis_id: str | None = None,
    origin_candidate_id: str | None = None,
    label: str | None = None,
    angle_tag: str | None = None,
) -> Mapping[str, Any]:
    if origin_kind not in ("TASK_ROOT", "QUESTION"):
        raise ValidationError("origin_kind must be TASK_ROOT or QUESTION")
    if origin_kind == "TASK_ROOT":
        if parent_branch_id is not None or origin_question_id is not None or origin_analysis_id is not None:
            raise ValidationError("TASK_ROOT branch cannot have parent/origin question/origin analysis")
    else:
        if not origin_question_id:
            raise ValidationError("QUESTION branch requires origin_question_id")
    now = now_iso()
    bid = new_id("br")
    uow.execute(
        "INSERT INTO interview_branches(id, workspace_id, task_id, parent_branch_id, origin_kind, "
        "origin_question_id, origin_analysis_id, origin_candidate_id, label, angle_tag, status, revision, "
        "created_at, updated_at, closed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
        (
            bid, task["workspace_id"], task["id"], parent_branch_id, origin_kind,
            origin_question_id, origin_analysis_id, origin_candidate_id,
            label or "Branch", angle_tag, "OPEN", 1, now, now,
        ),
    )
    row = uow.query_one("SELECT * FROM interview_branches WHERE id=?", (bid,))
    return row


def next_queue_position(uow: UnitOfWork, branch_id: str) -> int:
    row = uow.query_one(
        "SELECT COALESCE(MAX(queue_position), -1) AS m FROM question_nodes WHERE branch_id=?",
        (branch_id,),
    )
    return int(row["m"]) + 1 if row is not None else 0


def branch_active_question(uow: UnitOfWork, branch_id: str) -> Any:
    return uow.query_one(
        "SELECT * FROM question_nodes WHERE branch_id=? AND status='ACTIVE' "
        "ORDER BY queue_position, id LIMIT 1",
        (branch_id,),
    )


def activate_next_queued_in_branch(uow: UnitOfWork, branch_id: str, now: str) -> Any:
    """Activate the next queued question only if this branch has no ACTIVE question."""
    if branch_active_question(uow, branch_id) is not None:
        return None
    nxt = uow.query_one(
        "SELECT * FROM question_nodes WHERE branch_id=? AND status='QUEUED' "
        "ORDER BY queue_position, id LIMIT 1",
        (branch_id,),
    )
    if nxt is None:
        return None
    uow.execute(
        "UPDATE question_nodes SET status='ACTIVE', activated_at=?, revision=COALESCE(revision,0)+1 WHERE id=?",
        (now, nxt["id"]),
    )
    bump_branch_revision(uow, branch_id)
    return uow.query_one("SELECT * FROM question_nodes WHERE id=?", (nxt["id"],))


def refresh_task_projection(uow: UnitOfWork, task_id: str) -> dict[str, Any]:
    """Recompute legacy compatibility pointers from branch-aware tables.

    Returns dict with pending_answer_id, pending_analysis_id, current_question_id.
    """
    pending = uow.query_one(
        "SELECT a.id AS analysis_id, a.answer_id FROM analyses a "
        "WHERE a.task_id=? AND a.status IN ('PENDING','FAILED') "
        "ORDER BY a.created_at DESC, a.id DESC LIMIT 1",
        (task_id,),
    )
    active = uow.query_one(
        "SELECT id FROM question_nodes WHERE task_id=? AND status='ACTIVE' "
        "ORDER BY queue_position, created_at, id LIMIT 1",
        (task_id,),
    )
    return {
        "pending_answer_id": pending["answer_id"] if pending is not None else None,
        "pending_analysis_id": pending["analysis_id"] if pending is not None else None,
        "current_question_id": active["id"] if active is not None else None,
    }
