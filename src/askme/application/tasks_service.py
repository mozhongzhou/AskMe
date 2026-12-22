"""Task and workspace services + shared view builders (Phase 1)."""

from __future__ import annotations

import base64
import json
from typing import Any, Mapping

from ..config import Config
from ..domain.events import EventWriter
from ..domain.state_machines import assert_task_transition, derive_turn
from ..errors import (
    StateTransitionError,
    TaskNotFoundError,
    ValidationError,
    WorkspaceNotFoundError,
)
from ..ids import new_id
from ..policy.loader import resolve_policy
from ..timeutil import now_iso
from .material_reader import (
    MAX_COACH_MATERIAL_CHARS,
    extract_text_from_path,
    looks_like_local_path,
    normalize_local_path,
)
from .recovery import CheckpointWriter
from .revisions import ensure_task_root_branch
from .tx import UnitOfWork, request_fingerprint


# ---------------------------------------------------------------------------
# View builders (shared by other services and transports)
# ---------------------------------------------------------------------------

def _json_load(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except Exception:
        return default


def why_asked_from_row(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "purpose": row["why_purpose"],
        "wanted_info": row["why_wanted_info"],
        "helps_with": row["why_helps_with"],
    }


def question_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "question_id": row["id"],
        "task_id": row["task_id"],
        "branch_id": row["branch_id"] if "branch_id" in row.keys() else None,
        "parent_question_id": row["parent_question_id"],
        "candidate_set_id": row["candidate_set_id"],
        "source_candidate_id": row["source_candidate_id"],
        "text": row["text"],
        "why_asked": why_asked_from_row(row),
        "options": _json_load(row["options_json"], []),
        "status": row["status"],
        "generation_mode": row["generation_mode"],
        "queue_position": row["queue_position"],
        "activated_at": row["activated_at"],
        "answered_at": row["answered_at"],
        "latest_answer_id": row["latest_answer_id"],
        "questioning_method": row["questioning_method"] if "questioning_method" in row.keys() else None,
    }


def candidate_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "candidate_id": row["id"],
        "candidate_set_id": row["candidate_set_id"],
        "text": row["text"],
        "angle_tag": row["angle_tag"],
        "why_asked": why_asked_from_row(row),
        "options": _json_load(row["options_json"], []),
        "source_refs": _json_load(row["source_refs_json"], []),
        "recommended_order": row["recommended_order"],
        "status": row["status"],
        "created_question_id": row["created_question_id"],
    }


def candidate_set_view(uow: UnitOfWork, candidate_set_id: str) -> dict[str, Any]:
    cs = uow.query_one("SELECT * FROM candidate_sets WHERE id=?", (candidate_set_id,))
    if cs is None:
        raise ValidationError(f"candidate set not found: {candidate_set_id}")
    rows = uow.query(
        "SELECT * FROM question_candidates WHERE candidate_set_id=? "
        "ORDER BY CASE WHEN recommended_order IS NULL THEN 1 ELSE 0 END, recommended_order, id",
        (candidate_set_id,),
    )
    return {
        "candidate_set_id": cs["id"],
        "task_id": cs["task_id"],
        "trigger_answer_id": cs["trigger_answer_id"],
        "source_analysis_id": cs["source_analysis_id"],
        "generation_mode": cs["generation_mode"],
        "status": cs["status"],
        "created_at": cs["created_at"],
        "resolved_at": cs["resolved_at"],
        "candidates": [candidate_view(r) for r in rows],
    }


def analysis_summary(uow: UnitOfWork, analysis_id: str) -> dict[str, Any]:
    row = uow.query_one(
        "SELECT a.*, ans.question_id AS question_id FROM analyses a "
        "JOIN answers ans ON ans.id = a.answer_id WHERE a.id=?",
        (analysis_id,),
    )
    if row is None:
        raise ValidationError(f"analysis not found: {analysis_id}")
    status_map = {
        "PENDING": "ANALYSIS_PENDING",
        "COMMITTED": "ANALYSIS_COMMITTED",
        "FAILED": "ANALYSIS_FAILED",
        "CANCELLED": "ANALYSIS_CANCELLED",
    }
    last_error = _json_load(row["last_error_json"], None)
    if last_error is not None and isinstance(last_error, dict):
        last_error = {
            "code": str(last_error.get("code", "UNKNOWN"))[:64],
            "path": (str(last_error["path"])[:256] if last_error.get("path") is not None else None),
            "message": str(last_error.get("message", ""))[:500],
        }
    return {
        "analysis_id": row["id"],
        "answer_id": row["answer_id"],
        "question_id": row["question_id"],
        "status": status_map.get(row["status"], "ANALYSIS_PENDING"),
        "attempt_count": int(row["attempt_count"]),
        "based_on_task_revision": int(row["based_on_task_revision"]),
        "last_error": last_error,
        "committed_at": row["committed_at"],
        "candidate_set_id": row["candidate_set_id"],
    }


def answer_ref(uow: UnitOfWork, answer_id: str) -> dict[str, Any]:
    row = uow.query_one("SELECT * FROM answers WHERE id=?", (answer_id,))
    if row is None:
        raise ValidationError(f"answer not found: {answer_id}")
    return {
        "answer_id": row["id"],
        "task_id": row["task_id"],
        "question_id": row["question_id"],
        "exit_kind": row["exit_kind"],
        "origin_type": row["origin_type"],
        "content_quality": row["content_quality"],
        "analysis_status": row["analysis_status"],
        "answered_at": row["answered_at"],
        "latest_revision_id": row["latest_revision_id"],
    }


def load_task_settings(uow: UnitOfWork, task_id: str) -> dict[str, Any]:
    rows = uow.query("SELECT key, value_json FROM task_settings WHERE task_id=?", (task_id,))
    return {r["key"]: _json_load(r["value_json"], None) for r in rows}


def get_turn(uow: UnitOfWork, task_id: str) -> dict[str, str]:
    task = uow.get_task(task_id)
    if task is None:
        raise TaskNotFoundError(f"task not found: {task_id}")
    analysis = None
    pending_analysis_id = task["pending_analysis_id"]
    if pending_analysis_id:
        analysis = uow.query_one("SELECT * FROM analyses WHERE id=?", (pending_analysis_id,))
    question = None
    if task["current_question_id"]:
        question = uow.query_one("SELECT * FROM question_nodes WHERE id=?", (task["current_question_id"],))
    candidate_set = None
    if task["active_candidate_set_id"]:
        candidate_set = uow.query_one("SELECT * FROM candidate_sets WHERE id=?", (task["active_candidate_set_id"],))
    count_row = uow.query_one("SELECT COUNT(*) AS c FROM candidate_sets WHERE task_id=?", (task_id,))
    return derive_turn(
        dict(task),
        analysis=dict(analysis) if analysis is not None else None,
        current_question=dict(question) if question is not None else None,
        active_candidate_set=dict(candidate_set) if candidate_set is not None else None,
        candidate_set_count=int(count_row["c"]) if count_row else 0,
    )


def task_full_view(uow: UnitOfWork, config: Config, task: Mapping[str, Any]) -> dict[str, Any]:
    policy = uow.query_one("SELECT * FROM policy_bindings WHERE id=?", (task["policy_binding_id"],))
    coverage_row = uow.query_one("SELECT * FROM task_coverage WHERE task_id=?", (task["id"],))
    coverage = {
        "touched_areas": _json_load(coverage_row["touched_areas_json"], []) if coverage_row else [],
        "open_questions": _json_load(coverage_row["open_questions_json"], []) if coverage_row else [],
    }
    current_question = None
    if task["current_question_id"]:
        qr = uow.query_one("SELECT * FROM question_nodes WHERE id=?", (task["current_question_id"],))
        if qr is not None:
            current_question = question_view(qr)
    pending = None
    if task["pending_analysis_id"]:
        pending = analysis_summary(uow, task["pending_analysis_id"])
    open_sets = uow.query_one(
        "SELECT COUNT(*) AS c FROM candidate_sets WHERE task_id=? "
        "AND status IN ('PROPOSED','PARTIALLY_SELECTED','DEFERRED')",
        (task["id"],),
    )["c"]
    info_count = uow.query_one(
        "SELECT COUNT(*) AS c FROM info_nodes WHERE origin_task_id=? AND deleted_at IS NULL",
        (task["id"],),
    )["c"]
    open_conflicts = uow.query_one(
        "SELECT COUNT(*) AS c FROM conflicts WHERE task_id=? AND status IN ('OPEN','EXPLAINED_UNRESOLVED')",
        (task["id"],),
    )["c"]
    settings = load_task_settings(uow, task["id"])
    task_mode = settings.get("task.mode") or "handoff"
    coach_material = str(settings.get("coach.material") or "")
    tm_row = uow.query_one("SELECT value_json FROM task_settings WHERE task_id=? AND key='question.method'", (task["id"],))
    questioning_method = _json_load(tm_row["value_json"], None) if tm_row is not None else None
    if questioning_method is not None:
        from .questioning import canonical_method_id
        questioning_method = canonical_method_id(task_mode, questioning_method) or questioning_method
    cm_row = uow.query_one("SELECT value_json FROM task_settings WHERE task_id=? AND key='question.method_custom'", (task["id"],))
    questioning_method_instruction = _json_load(cm_row["value_json"], None) if cm_row is not None else None
    opening_row = uow.query_one(
        "SELECT * FROM work_items WHERE task_id=? AND kind='OPENING' ORDER BY created_at DESC, id DESC LIMIT 1",
        (task["id"],),
    )
    opening_request = None
    if opening_row is not None:
        opening_request = {
            "work_item_id": opening_row["id"],
            "status": opening_row["status"],
            "delivery_attempt_count": int(opening_row["delivery_attempt_count"] or 0),
            "host_started_at": opening_row["host_started_at"],
            "created_at": opening_row["created_at"],
            "updated_at": opening_row["updated_at"],
            "completed_at": opening_row["completed_at"],
        }
    return {
        "task_id": task["id"],
        "questioning_method": questioning_method,
        "questioning_method_instruction": questioning_method_instruction,
        "learning_strategy": (settings.get("learning.strategy") or "adaptive"),
        "learning_strategy_modifiers": (
            __import__("askme.application.learning_strategies.composition", fromlist=["load_task_modifiers"]).load_task_modifiers(uow, task["id"])
        ),
        "opening_request": opening_request,
        "workspace_id": task["workspace_id"],
        "head_question": task["head_question"],
        "description": task["description"],
        "task_kind": task["task_kind"],
        "task_kind_source": task["task_kind_source"],
        "main_axis": task["main_axis"],
        "task_mode": task_mode,
        "coach_material_chars": len(coach_material),
        "coach_material_preview": coach_material[:200],
        "coach_material_path": str(settings.get("coach.material_path") or ""),
        "coach_source_title": str(settings.get("coach.source_title") or ""),
        "coach_source_url": str(settings.get("coach.source_url") or ""),
        "status": task["status"],
        "revision": int(task["revision"]),
        "policy_id": policy["policy_id"] if policy else "",
        "policy_version": policy["policy_version"] if policy else "",
        "config_hash": policy["config_hash"] if policy else "",
        "current_question_id": task["current_question_id"],
        "active_candidate_set_id": task["active_candidate_set_id"],
        "coverage": coverage,
        "current_question": current_question,
        "pending_analysis": pending,
        "counts": {
            "open_candidate_sets": int(open_sets),
            "info_nodes": int(info_count),
            "open_conflicts": int(open_conflicts),
            "todos_pending": 0,  # Phase 1: todos deferred to Phase 2
        },
        "created_at": task["created_at"],
        "updated_at": task["updated_at"],
    }


def task_summary(uow: UnitOfWork, task: Mapping[str, Any]) -> dict[str, Any]:
    policy = uow.query_one("SELECT * FROM policy_bindings WHERE id=?", (task["policy_binding_id"],))
    return {
        "task_id": task["id"],
        "workspace_id": task["workspace_id"],
        "head_question": task["head_question"],
        "task_kind": task["task_kind"],
        "task_kind_source": task["task_kind_source"],
        "status": task["status"],
        "revision": int(task["revision"]),
        "policy_id": policy["policy_id"] if policy else "",
        "policy_version": policy["policy_version"] if policy else "",
        "current_question_id": task["current_question_id"],
        "active_candidate_set_id": task["active_candidate_set_id"],
        "has_pending_analysis": bool(task["pending_analysis_id"]),
        "created_at": task["created_at"],
        "updated_at": task["updated_at"],
    }


# ---------------------------------------------------------------------------
# TaskService
# ---------------------------------------------------------------------------

class TaskService:
    def __init__(self, db: Any, config: Config) -> None:
        self.db = db
        self.config = config

    def _actor(self, actor: Mapping[str, Any] | None) -> dict[str, Any]:
        actor = dict(actor or {})
        return {
            "actor_type": actor.get("actor_type", "HOST_AGENT"),
            "actor_id": actor.get("actor_id"),
            "source_channel": actor.get("source_channel", "mcp"),
        }

    def list_workspaces(self) -> dict[str, Any]:
        uow = UnitOfWork(self.db)
        rows = uow.query("SELECT * FROM workspaces WHERE deleted_at IS NULL ORDER BY created_at, id")
        return {
            "workspaces": [
                {
                    "workspace_id": r["id"],
                    "name": r["name"],
                    "created_at": r["created_at"],
                    "updated_at": r["updated_at"],
                }
                for r in rows
            ]
        }

    def list_tasks(
        self,
        *,
        workspace_id: str,
        status: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> dict[str, Any]:
        uow = UnitOfWork(self.db)
        ws = uow.query_one("SELECT * FROM workspaces WHERE id=? AND deleted_at IS NULL", (workspace_id,))
        if ws is None:
            raise WorkspaceNotFoundError(f"workspace not found: {workspace_id}")
        params: list[Any] = [workspace_id]
        sql = "SELECT * FROM tasks WHERE workspace_id=? AND deleted_at IS NULL"
        if status:
            sql += " AND status=?"
            params.append(status)
        if cursor:
            try:
                decoded = base64.urlsafe_b64decode(cursor.encode("ascii")).decode("utf-8")
                c_at, c_id = decoded.split("|", 1)
            except Exception as exc:
                raise ValidationError("invalid cursor") from exc
            sql += " AND (created_at < ? OR (created_at = ? AND id < ?))"
            params.extend([c_at, c_at, c_id])
        sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
        params.append(limit + 1)
        rows = uow.query(sql, params)
        has_more = len(rows) > limit
        rows = rows[:limit]
        next_cursor = None
        if has_more and rows:
            last = rows[-1]
            raw = f"{last['created_at']}|{last['id']}"
            next_cursor = base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii")
        return {"tasks": [task_summary(uow, r) for r in rows], "next_cursor": next_cursor}

    def get_task(self, *, workspace_id: str, task_id: str) -> dict[str, Any]:
        uow = UnitOfWork(self.db)
        task = self._require_task_in_workspace(uow, workspace_id, task_id)
        return {
            "task": task_full_view(uow, self.config, task),
            "turn": get_turn(uow, task_id),
            "provisional_settings": self.config.provisional_settings(load_task_settings(uow, task_id)),
        }

    def _require_task_in_workspace(self, uow: UnitOfWork, workspace_id: str, task_id: str):
        task = uow.get_task(task_id)
        if task is None or task["workspace_id"] != workspace_id or task["deleted_at"] is not None:
            raise TaskNotFoundError(f"task not found: {task_id}")
        return task

    def create_task(self, request: Mapping[str, Any], *, actor: Mapping[str, Any] | None = None) -> dict[str, Any]:
        tool_name = "askme_create_task"
        idem_key = request["idempotency_key"]
        fingerprint = request_fingerprint(tool_name, request)
        act = self._actor(actor)
        uow = UnitOfWork(self.db)
        with uow.transaction():
            cached = uow.get_idempotent(tool_name, idem_key, fingerprint)
            if cached is not None:
                return cached

            policy_id = request.get("policy_id") or self.config.get("policy.default")
            policy = resolve_policy(self.config, policy_id)
            now = now_iso()
            workspace_id = request.get("workspace_id")
            workspace_created = False
            if workspace_id:
                ws = uow.query_one("SELECT * FROM workspaces WHERE id=? AND deleted_at IS NULL", (workspace_id,))
                if ws is None:
                    raise WorkspaceNotFoundError(f"workspace not found: {workspace_id}")
                ws_name = ws["name"]
            else:
                workspace_id = new_id("ws")
                ws_name = (request.get("workspace_name") or "default")[:200]
                uow.execute(
                    "INSERT INTO workspaces(id, name, description, revision, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                    (workspace_id, ws_name, None, 1, now, now),
                )
                workspace_created = True
                EventWriter(uow).append(
                    event_type="WorkspaceCreated", workspace_id=workspace_id,
                    payload={"workspace_id": workspace_id},
                    actor_type=act["actor_type"], actor_id=act["actor_id"],
                    source_channel=act["source_channel"], aggregate_revision=1, occurred_at=now,
                )

            task_id = new_id("task")
            task_revision_id = new_id("trev")
            binding_id = new_id("pbind")
            head_question = str(request["head_question"]).strip()
            if not head_question:
                raise ValidationError("head_question must not be empty")
            description = request.get("description")
            task_kind = request.get("task_kind")
            task_kind_source = "USER_SPECIFIED" if task_kind else None
            opening_mode = request.get("opening_mode")
            if opening_mode is not None:
                from ..config import validate_value
                opening_mode = validate_value("product.opening.mode", opening_mode)
            interview_mode = request.get("interview_mode")
            if interview_mode is not None and interview_mode not in ("brainstorm", "deliberation"):
                raise ValidationError("interview_mode must be 'brainstorm' or 'deliberation'")
            task_mode = request.get("task_mode") or "handoff"
            if task_mode not in ("handoff", "coach"):
                raise ValidationError("task_mode must be 'handoff' or 'coach'")
            coach_material = str(request.get("coach_material") or "").strip()
            coach_source_title = str(request.get("coach_source_title") or "").strip()[:300]
            coach_source_url = str(request.get("coach_source_url") or "").strip()[:2000]
            coach_material_path = normalize_local_path(str(request.get("coach_material_path") or ""))[:2000]
            if coach_source_url and not coach_material_path and looks_like_local_path(coach_source_url):
                # Tolerate a local path pasted into the link field (e.g. a local PDF path).
                coach_material_path = normalize_local_path(coach_source_url)[:2000]
                coach_source_url = ""
            if len(coach_material) > MAX_COACH_MATERIAL_CHARS:
                raise ValidationError(f"coach_material is too long (max {MAX_COACH_MATERIAL_CHARS} chars)")
            if task_mode == "coach" and not (coach_material or coach_source_url or coach_material_path):
                raise ValidationError(
                    "coach mode requires coach_material text, a local material path or coach_source_url"
                )
            if coach_material_path and not coach_material:
                extracted, _truncated, coach_material_path = extract_text_from_path(coach_material_path)
                coach_material = extracted

            # Insert task first with NULL policy binding (circular FK), then binding, then update.
            uow.execute(
                "INSERT INTO tasks(id, workspace_id, head_question, description, task_kind, task_kind_source, "
                "main_axis, policy_binding_id, status, revision, last_event_seq, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (task_id, workspace_id, head_question, description, task_kind, task_kind_source,
                 None, None, "CREATED", 1, 0, now, now),
            )
            ensure_task_root_branch(uow, uow.require_task(task_id))
            uow.execute(
                "INSERT INTO policy_bindings(id, task_id, policy_id, policy_version, config_json, config_hash, bound_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (binding_id, task_id, policy.policy_id, policy.version,
                 json.dumps(policy.default_config, ensure_ascii=False, sort_keys=True),
                 policy.config_hash, now),
            )
            uow.execute("UPDATE tasks SET policy_binding_id=? WHERE id=?", (binding_id, task_id))
            uow.execute(
                "INSERT INTO task_revisions(id, task_id, revision_no, head_question, description, main_axis, "
                "task_kind, task_kind_source, change_reason, actor_type, actor_id, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (task_revision_id, task_id, 1, head_question, description, None, task_kind,
                 task_kind_source, "TASK_CREATED", act["actor_type"], act["actor_id"], now),
            )
            uow.execute(
                "INSERT INTO task_coverage(task_id, touched_areas_json, open_questions_json, updated_at) "
                "VALUES (?,?,?,?)",
                (task_id, "[]", "[]", now),
            )
            if opening_mode is not None:
                uow.execute(
                    "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?)",
                    (task_id, "product.opening.mode", json.dumps(opening_mode), now),
                )
            if interview_mode is not None:
                uow.execute(
                    "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?)",
                    (task_id, "interview.mode", json.dumps(interview_mode), now),
                )
            uow.execute(
                "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?)",
                (task_id, "task.mode", json.dumps(task_mode), now),
            )
            if coach_material:
                uow.execute(
                    "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?)",
                    (task_id, "coach.material", json.dumps(coach_material, ensure_ascii=False), now),
                )
            if coach_material_path:
                uow.execute(
                    "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?)",
                    (task_id, "coach.material_path", json.dumps(coach_material_path, ensure_ascii=False), now),
                )
            if coach_source_title:
                uow.execute(
                    "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?)",
                    (task_id, "coach.source_title", json.dumps(coach_source_title, ensure_ascii=False), now),
                )
            if coach_source_url:
                uow.execute(
                    "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?)",
                    (task_id, "coach.source_url", json.dumps(coach_source_url, ensure_ascii=False), now),
                )
            if task_mode == "coach":
                # Coach starts with knowledge-focused questions; let the user start immediately.
                uow.execute(
                    "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?)",
                    (task_id, "question.method", json.dumps("coach"), now),
                )

            writer = EventWriter(uow)
            writer.append(
                event_type="TaskCreated", workspace_id=workspace_id, task_id=task_id,
                payload={
                    "task_revision_id": task_revision_id,
                    "policy_binding_id": binding_id,
                    "policy_id": policy.policy_id,
                    "policy_version": policy.version,
                    "config_hash": policy.config_hash,
                    "task_kind": task_kind,
                    "task_kind_source": task_kind_source,
                },
                actor_type=act["actor_type"], actor_id=act["actor_id"],
                source_channel=act["source_channel"], aggregate_revision=1, occurred_at=now,
            )
            writer.append(
                event_type="PolicyBound", workspace_id=workspace_id, task_id=task_id,
                payload={
                    "binding_id": binding_id,
                    "policy_id": policy.policy_id,
                    "policy_version": policy.version,
                    "config_hash": policy.config_hash,
                    "previous_binding_id": None,
                },
                actor_type=act["actor_type"], actor_id=act["actor_id"],
                source_channel=act["source_channel"], aggregate_revision=1, occurred_at=now,
            )
            CheckpointWriter(uow).write(task_id, trigger="MANUAL")
            task_row = uow.require_task(task_id)
            response = {
                "workspace_id": workspace_id,
                "workspace_created": workspace_created,
                "task": task_full_view(uow, self.config, task_row),
                "policy": {
                    "policy_id": policy.policy_id,
                    "policy_version": policy.version,
                    "config_hash": policy.config_hash,
                },
                "turn": get_turn(uow, task_id),
                "provisional_settings": self.config.provisional_settings(load_task_settings(uow, task_id)),
            }
            uow.put_idempotent(tool_name, idem_key, fingerprint, response, workspace_id=workspace_id, task_id=task_id)
        return response

    def pause_task(self, request: Mapping[str, Any], *, actor: Mapping[str, Any] | None = None) -> dict[str, Any]:
        tool_name = "askme_pause_task"
        idem_key = request["idempotency_key"]
        fingerprint = request_fingerprint(tool_name, request)
        act = self._actor(actor)
        uow = UnitOfWork(self.db)
        with uow.transaction():
            cached = uow.get_idempotent(tool_name, idem_key, fingerprint)
            if cached is not None:
                return cached
            workspace_id = request["workspace_id"]
            task_id = request["task_id"]
            task = self._require_task_in_workspace(uow, workspace_id, task_id)
            assert_task_transition(task["status"], "PAUSED")
            expected = int(request["expected_revision"])
            reason_code = request.get("reason_code") or "USER_PAUSED"
            new_rev = uow.update_task(
                task_id, expected_revision=expected,
                fields={"status": "PAUSED", "updated_at": now_iso()},
            )
            EventWriter(uow).append(
                event_type="TaskPaused", workspace_id=workspace_id, task_id=task_id,
                payload={"reason_code": reason_code},
                actor_type=act["actor_type"], actor_id=act["actor_id"],
                source_channel=act["source_channel"], aggregate_revision=new_rev,
            )
            CheckpointWriter(uow).write(task_id, trigger="MANUAL")
            response = {"task_status": "PAUSED", "turn": get_turn(uow, task_id)}
            uow.put_idempotent(tool_name, idem_key, fingerprint, response, workspace_id=workspace_id, task_id=task_id)
        return response

    def resume_task(self, request: Mapping[str, Any], *, actor: Mapping[str, Any] | None = None) -> dict[str, Any]:
        tool_name = "askme_resume_task"
        idem_key = request["idempotency_key"]
        fingerprint = request_fingerprint(tool_name, request)
        act = self._actor(actor)
        uow = UnitOfWork(self.db)
        with uow.transaction():
            cached = uow.get_idempotent(tool_name, idem_key, fingerprint)
            if cached is not None:
                return cached
            workspace_id = request["workspace_id"]
            task_id = request["task_id"]
            task = self._require_task_in_workspace(uow, workspace_id, task_id)
            assert_task_transition(task["status"], "ACTIVE")
            expected = int(request["expected_revision"])
            new_rev = uow.update_task(
                task_id, expected_revision=expected,
                fields={"status": "ACTIVE", "updated_at": now_iso()},
            )
            EventWriter(uow).append(
                event_type="TaskResumed", workspace_id=workspace_id, task_id=task_id,
                payload={},
                actor_type=act["actor_type"], actor_id=act["actor_id"],
                source_channel=act["source_channel"], aggregate_revision=new_rev,
            )
            CheckpointWriter(uow).write(task_id, trigger="MANUAL")
            response = {"task_status": "ACTIVE", "turn": get_turn(uow, task_id)}
            uow.put_idempotent(tool_name, idem_key, fingerprint, response, workspace_id=workspace_id, task_id=task_id)
        return response
