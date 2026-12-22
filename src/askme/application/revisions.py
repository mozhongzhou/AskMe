"""Revision helpers shared by B4 services (graph/branch/question revisions)."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping

from ..ids import new_id
from ..timeutil import now_iso


def ensure_task_root_branch(uow: Any, task: Mapping[str, Any]) -> Any:
    """Return the legacy TASK_ROOT branch for a task, creating it additively if absent."""
    task_id = task["id"]
    row = uow.query_one(
        "SELECT * FROM interview_branches WHERE task_id=? AND origin_kind='TASK_ROOT' "
        "ORDER BY created_at, id LIMIT 1",
        (task_id,),
    )
    if row is not None:
        return row
    now = now_iso()
    branch_id = new_id("br")
    keys = task.keys() if hasattr(task, "keys") else ()
    created_at = task["created_at"] if "created_at" in keys else now
    updated_at = task["updated_at"] if "updated_at" in keys else now
    uow.execute(
        "INSERT INTO interview_branches(id, workspace_id, task_id, parent_branch_id, origin_kind, "
        "origin_question_id, origin_analysis_id, origin_candidate_id, label, angle_tag, status, revision, "
        "created_at, updated_at, closed_at) VALUES (?,?,?,NULL,'TASK_ROOT',NULL,NULL,NULL,?,?,?,?,?,?,NULL)",
        (
            branch_id, task["workspace_id"], task_id, "Task root", "GENERAL",
            "OPEN", 1, created_at or now, updated_at or now,
        ),
    )
    return uow.query_one("SELECT * FROM interview_branches WHERE id=?", (branch_id,))


def bump_graph_revision(uow: Any, task_id: str) -> int:
    """Increment tasks.graph_revision (semantic graph changes only) and return the new value."""
    uow.execute(
        "UPDATE tasks SET graph_revision = COALESCE(graph_revision, 0) + 1 WHERE id=?",
        (task_id,),
    )
    row = uow.query_one("SELECT graph_revision FROM tasks WHERE id=?", (task_id,))
    return int(row["graph_revision"]) if row is not None else 0


def bump_branch_revision(uow: Any, branch_id: str) -> int:
    uow.execute(
        "UPDATE interview_branches SET revision = COALESCE(revision, 0) + 1, updated_at=? WHERE id=?",
        (now_iso(), branch_id),
    )
    row = uow.query_one("SELECT revision FROM interview_branches WHERE id=?", (branch_id,))
    return int(row["revision"]) if row is not None else 0


def bump_question_revision(uow: Any, question_id: str) -> int:
    uow.execute(
        "UPDATE question_nodes SET revision = COALESCE(revision, 0) + 1 WHERE id=?",
        (question_id,),
    )
    row = uow.query_one("SELECT revision FROM question_nodes WHERE id=?", (question_id,))
    return int(row["revision"]) if row is not None else 0


def graph_hash(uow: Any, task_id: str) -> str:
    """Deterministic digest of semantic graph state (excludes host/runtime state)."""
    def rows(sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        return [dict(r) for r in uow.query(sql, params)]

    task = uow.query_one(
        "SELECT head_question, description, task_kind, task_kind_source, main_axis FROM tasks WHERE id=?",
        (task_id,),
    )
    semantic = {
        "task": dict(task) if task is not None else None,
        "branches": rows(
            "SELECT id, parent_branch_id, origin_kind, origin_question_id, origin_analysis_id, origin_candidate_id, "
            "label, angle_tag, status, closed_at FROM interview_branches WHERE task_id=? "
            "ORDER BY id", (task_id,),
        ),
        "questions": rows(
            "SELECT id, parent_question_id, branch_id, candidate_set_id, source_candidate_id, generation_mode, "
            "queue_position, text, why_purpose, why_wanted_info, why_helps_with, options_json, status, "
            "latest_answer_id, closed_at FROM question_nodes WHERE task_id=? ORDER BY id", (task_id,),
        ),
        "answers": rows(
            "SELECT id, branch_id, question_id, exit_kind, raw_text, selected_option_index, structured_json, "
            "content_quality, origin_type, supersedes_answer_id FROM answers WHERE task_id=? ORDER BY id",
            (task_id,),
        ),
        "analyses": rows(
            "SELECT id, branch_id, answer_id, status, feedback_json, coverage_json, committed_at "
            "FROM analyses WHERE task_id=? AND status='COMMITTED' ORDER BY id", (task_id,),
        ),
        "info_nodes": rows(
            "SELECT id, origin_task_id, scope, kind, sensitivity, current_version_id, deleted_at "
            "FROM info_nodes WHERE workspace_id=(SELECT workspace_id FROM tasks WHERE id=?) "
            "AND (origin_task_id=? OR id IN (SELECT info_node_id FROM task_info_references WHERE task_id=?)) "
            "ORDER BY id", (task_id, task_id, task_id),
        ),
        "info_versions": rows(
            "SELECT v.id, v.info_node_id, v.version_no, v.content, v.verification, v.volatility, "
            "v.applicable_scope, v.origin_type, v.content_form, v.source_refs_json "
            "FROM info_node_versions v JOIN info_nodes n ON n.id=v.info_node_id "
            "WHERE n.workspace_id=(SELECT workspace_id FROM tasks WHERE id=?) "
            "AND (n.origin_task_id=? OR n.id IN (SELECT info_node_id FROM task_info_references WHERE task_id=?)) "
            "ORDER BY v.id", (task_id, task_id, task_id),
        ),
        "references": rows(
            "SELECT info_node_id, info_node_version_id, activation_state, activation_reason, context_visible "
            "FROM task_info_references WHERE task_id=? ORDER BY info_node_id", (task_id,),
        ),
        "relations": rows(
            "SELECT id, from_type, from_id, to_type, to_id, relation, support_level, rationale "
            "FROM info_relations WHERE task_id=? ORDER BY id", (task_id,),
        ),
        "conflicts": rows(
            "SELECT id, status, conflict_kind, description, conditions, node_refs_json, source_refs_json, "
            "resolution_kind, resolution_note FROM conflicts WHERE task_id=? ORDER BY id", (task_id,),
        ),
        "coverage": rows(
            "SELECT branch_id, touched_areas_json, open_questions_json, last_analysis_id "
            "FROM branch_coverage WHERE task_id=? ORDER BY branch_id", (task_id,),
        ),
    }
    material = json.dumps(semantic, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()
