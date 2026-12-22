"""Checkpoint writer and structural verification helpers."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from ..errors import AskMeError
from ..ids import new_id
from ..timeutil import now_iso


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_json(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def build_state_snapshot(uow_or_db: Any, task_id: str) -> dict[str, Any]:
    """Build a deterministic structural snapshot of a task (no content bodies)."""
    u = uow_or_db
    task = u.query_one("SELECT * FROM tasks WHERE id=?", (task_id,))
    if task is None:
        raise AskMeError(f"task not found: {task_id}")
    questions = u.query(
        "SELECT id, status, queue_position, candidate_set_id FROM question_nodes "
        "WHERE task_id=? ORDER BY queue_position, id",
        (task_id,),
    )
    candidate_sets = u.query(
        "SELECT id, status, generation_mode FROM candidate_sets WHERE task_id=? ORDER BY id",
        (task_id,),
    )
    refs = u.query(
        "SELECT id, info_node_id, info_node_version_id, activation_state, context_visible "
        "FROM task_info_references WHERE task_id=? ORDER BY id",
        (task_id,),
    )
    conflicts = u.query(
        "SELECT id, status FROM conflicts WHERE task_id=? ORDER BY id", (task_id,)
    )
    analyses = u.query(
        "SELECT id, status, answer_id FROM analyses WHERE task_id=? ORDER BY id", (task_id,)
    )
    info_nodes = u.query(
        "SELECT id, current_version_id, scope, deleted_at FROM info_nodes "
        "WHERE origin_task_id=? ORDER BY id",
        (task_id,),
    )
    state = {
        "task": {
            "id": task["id"],
            "status": task["status"],
            "revision": task["revision"],
            "current_question_id": task["current_question_id"],
            "active_candidate_set_id": task["active_candidate_set_id"],
            "pending_answer_id": task["pending_answer_id"],
            "pending_analysis_id": task["pending_analysis_id"],
            "last_event_seq": task["last_event_seq"],
        },
        "questions": [dict(r) for r in questions],
        "candidate_sets": [dict(r) for r in candidate_sets],
        "info_references": [dict(r) for r in refs],
        "conflicts": [dict(r) for r in conflicts],
        "analyses": [dict(r) for r in analyses],
        "info_nodes": [dict(r) for r in info_nodes],
    }
    return state


class CheckpointWriter:
    def __init__(self, uow: Any) -> None:
        self.uow = uow

    def write(
        self,
        task_id: str,
        *,
        trigger: str = "ANALYSIS_COMMITTED",
        runtime_record_id: str | None = None,
        policy_binding_id: str | None = None,
        checkpoint_id: str | None = None,
    ) -> dict[str, Any]:
        task = self.uow.query_one("SELECT * FROM tasks WHERE id=?", (task_id,))
        if task is None:
            raise AskMeError(f"task not found: {task_id}")
        state = build_state_snapshot(self.uow, task_id)
        state_json = canonical_json(state)
        state_hash = hashlib.sha256(state_json.encode("utf-8")).hexdigest()
        row = self.uow.query_one(
            "SELECT COALESCE(MAX(checkpoint_seq), 0) AS m FROM checkpoints WHERE task_id=?",
            (task_id,),
        )
        seq = int(row["m"]) + 1
        ckpt_id = checkpoint_id or new_id("ckpt")
        self.uow.execute(
            "INSERT INTO checkpoints(id, task_id, checkpoint_seq, task_revision, event_seq, "
            "state_json, state_hash, trigger, runtime_record_id, policy_binding_id, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                ckpt_id, task_id, seq, int(task["revision"]), int(task["last_event_seq"]),
                state_json, state_hash, trigger, runtime_record_id, policy_binding_id, now_iso(),
            ),
        )
        return {"checkpoint_id": ckpt_id, "checkpoint_seq": seq, "state_hash": state_hash}


def verify_checkpoint_consistency(uow_or_db: Any, task_id: str) -> list[dict[str, Any]]:
    """Return structural consistency issues for a task (empty = ok)."""
    u = uow_or_db
    issues: list[dict[str, Any]] = []
    task = u.query_one("SELECT * FROM tasks WHERE id=?", (task_id,))
    if task is None:
        return [{"code": "TASK_MISSING", "task_id": task_id}]
    # events seq continuity
    rows = u.query(
        "SELECT task_seq FROM events WHERE task_id=? ORDER BY task_seq", (task_id,)
    )
    seqs = [int(r["task_seq"]) for r in rows]
    expected = list(range(1, len(seqs) + 1))
    if seqs != expected:
        issues.append({"code": "EVENT_SEQ_GAP", "task_id": task_id, "seqs": seqs[:20]})
    if int(task["last_event_seq"]) != (seqs[-1] if seqs else 0):
        issues.append({
            "code": "TASK_LAST_EVENT_SEQ_MISMATCH",
            "task_id": task_id,
            "last_event_seq": task["last_event_seq"],
            "events_max": seqs[-1] if seqs else 0,
        })
    # version pointers
    bad = u.query(
        "SELECT n.id AS node_id, n.current_version_id, v.info_node_id AS v_node "
        "FROM info_nodes n LEFT JOIN info_node_versions v ON v.id = n.current_version_id "
        "WHERE n.current_version_id IS NOT NULL AND (v.id IS NULL OR v_node != n.id)"
    )
    for r in bad:
        issues.append({"code": "INFONODE_CURRENT_VERSION_INVALID", "info_node_id": r["node_id"]})
    bad_refs = u.query(
        "SELECT r.id AS ref_id, r.info_node_id, r.info_node_version_id, v.info_node_id AS v_node "
        "FROM task_info_references r LEFT JOIN info_node_versions v ON v.id = r.info_node_version_id "
        "WHERE v.id IS NULL OR v_node != r.info_node_id"
    )
    for r in bad_refs:
        issues.append({"code": "INFO_REFERENCE_VERSION_INVALID", "reference_id": r["ref_id"]})
    # last checkpoint consistency
    ckpt = u.query_one(
        "SELECT * FROM checkpoints WHERE task_id=? ORDER BY checkpoint_seq DESC LIMIT 1",
        (task_id,),
    )
    if ckpt is None:
        if int(task["last_event_seq"]) > 0:
            issues.append({"code": "CHECKPOINT_MISSING", "task_id": task_id})
    else:
        import hashlib
        actual = hashlib.sha256(str(ckpt["state_json"]).encode("utf-8")).hexdigest()
        if actual != ckpt["state_hash"]:
            issues.append({"code": "CHECKPOINT_HASH_MISMATCH", "checkpoint_id": ckpt["id"]})
        if int(ckpt["task_revision"]) != int(task["revision"]):
            issues.append({
                "code": "CHECKPOINT_STALE_REVISION",
                "checkpoint_id": ckpt["id"],
                "checkpoint_revision": ckpt["task_revision"],
                "task_revision": task["revision"],
            })
        if int(ckpt["event_seq"]) != int(task["last_event_seq"]):
            issues.append({
                "code": "CHECKPOINT_STALE_EVENT_SEQ",
                "checkpoint_id": ckpt["id"],
                "checkpoint_event_seq": ckpt["event_seq"],
                "task_event_seq": task["last_event_seq"],
            })
        state = json.loads(ckpt["state_json"])
        current = build_state_snapshot(u, task_id)
        if state != current:
            issues.append({"code": "CHECKPOINT_STATE_MISMATCH", "checkpoint_id": ckpt["id"]})
    return issues


def doctor_verify(uow_or_db: Any) -> dict[str, Any]:
    u = uow_or_db
    tasks = u.query("SELECT id FROM tasks ORDER BY id")
    issues: list[dict[str, Any]] = []
    for t in tasks:
        issues.extend(verify_checkpoint_consistency(u, t["id"]))
    orphan_events = u.query(
        "SELECT e.id FROM events e LEFT JOIN tasks t ON t.id = e.task_id "
        "WHERE e.task_id IS NOT NULL AND t.id IS NULL"
    )
    for r in orphan_events:
        issues.append({"code": "EVENT_ORPHAN_TASK", "event_id": r["id"]})
    return {"ok": not issues, "tasks": len(tasks), "issues": issues}
