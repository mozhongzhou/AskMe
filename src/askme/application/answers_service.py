"""Answer submission service (save first, then analysis)."""

from __future__ import annotations

import json
from typing import Any, Mapping

from ..config import Config
from ..domain.events import EventWriter
from ..domain.invariants import classify_content_quality, validate_exit_kind
from ..domain.provenance import answer_origin_for
from ..errors import (
    AnalysisPendingError,
    StaleBranchRevisionError,
    StaleQuestionRevisionError,
    StateTransitionError,
    ValidationError,
)
from ..ids import new_id
from ..timeutil import now_iso
from .tasks_service import TaskService, _json_load, analysis_summary, answer_ref, get_turn, load_task_settings
from .recovery import CheckpointWriter
from .revisions import bump_branch_revision, bump_graph_revision, bump_question_revision, ensure_task_root_branch
from .branches_service import refresh_task_projection, require_task_writable, sync_task_compat_mode_committed
from .tx import UnitOfWork, request_fingerprint
from .work_items_service import WorkItemService


class AnswerService:
    def __init__(self, db: Any, config: Config) -> None:
        self.db = db
        self.config = config
        self.tasks = TaskService(db, config)

    def _actor(self, actor: Mapping[str, Any] | None) -> dict[str, Any]:
        actor = dict(actor or {})
        return {
            "actor_type": actor.get("actor_type", "HOST_AGENT"),
            "actor_id": actor.get("actor_id"),
            "source_channel": actor.get("source_channel", "mcp"),
        }

    def submit_answer(
        self, request: Mapping[str, Any], *, actor: Mapping[str, Any] | None = None,
        operation: str = "askme_submit_answer", replay_trace: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        tool_name = operation
        idem_key = request["idempotency_key"]
        fingerprint = request_fingerprint(tool_name, request)
        act = self._actor(actor)
        sync_task_compat_mode_committed(self.db, self.config, request["task_id"])
        uow = UnitOfWork(self.db)
        with uow.transaction():
            cached = uow.get_idempotent(tool_name, idem_key, fingerprint)
            if cached is not None:
                if replay_trace is not None:
                    replay_trace["replayed"] = True
                return cached
            workspace_id = request["workspace_id"]
            task_id = request["task_id"]
            question_id = request["question_id"]
            task = self.tasks._require_task_in_workspace(uow, workspace_id, task_id)
            settings = load_task_settings(uow, task_id)
            task = require_task_writable(uow, self.config, task, settings)
            expected = int(request["expected_revision"])
            if expected != int(task["revision"]):
                from ..errors import StaleRevisionError
                raise StaleRevisionError(expected, int(task["revision"]))
            if task["status"] in ("PAUSED", "COMPLETED", "ARCHIVED"):
                raise StateTransitionError(f"task status {task['status']} cannot accept answers")
            question = uow.query_one(
                "SELECT * FROM question_nodes WHERE id=? AND task_id=?", (question_id, task_id)
            )
            if question is None:
                from ..errors import QuestionNotFoundError
                raise QuestionNotFoundError(f"question not found: {question_id}")
            branch = ensure_task_root_branch(uow, task)
            if question["branch_id"]:
                qbranch = uow.query_one(
                    "SELECT * FROM interview_branches WHERE id=? AND task_id=?",
                    (question["branch_id"], task_id),
                )
                if qbranch is not None:
                    branch = qbranch
            if request.get("branch_id") and request["branch_id"] != branch["id"]:
                raise ValidationError("branch_id does not match the question branch")
            if request.get("expected_branch_revision") is not None:
                expected_branch = int(request["expected_branch_revision"])
                if expected_branch != int(branch["revision"]):
                    raise StaleBranchRevisionError(expected_branch, int(branch["revision"]))
            if request.get("expected_question_revision") is not None:
                expected_q = int(request["expected_question_revision"])
                actual_q = int(question["revision"] or 1)
                if expected_q != actual_q:
                    raise StaleQuestionRevisionError(expected_q, actual_q)

            supersedes = request.get("supersedes_answer_id")
            pending_row = uow.query_one(
                "SELECT a.id AS analysis_id FROM analyses a JOIN answers ans ON ans.id=a.answer_id "
                "WHERE ans.question_id=? AND a.status IN ('PENDING','FAILED') "
                "ORDER BY a.created_at DESC, a.id DESC LIMIT 1",
                (question_id,),
            )
            pending_analysis_id = pending_row["analysis_id"] if pending_row is not None else None
            if question["status"] == "ANSWERED":
                if not supersedes or supersedes != question["latest_answer_id"]:
                    if pending_analysis_id:
                        raise AnalysisPendingError(
                            "question has a pending analysis",
                            details={"analysis_id": pending_analysis_id},
                        )
                    raise StateTransitionError(
                        "question already answered; explicit supersedes_answer_id is required"
                    )
                if pending_analysis_id:
                    raise AnalysisPendingError(
                        "question has a pending analysis",
                        details={"analysis_id": pending_analysis_id},
                    )
            elif question["status"] != "ACTIVE":
                raise StateTransitionError(f"question status {question['status']} cannot be answered")
            else:
                if supersedes:
                    raise ValidationError("supersedes_answer_id is only valid for an already answered question")

            exit_kind = request["exit_kind"]
            raw_text = request.get("raw_text")
            if exit_kind != "FREE" and raw_text is None:
                # Existing schema allows omitting raw_text on non-FREE exits;
                # answers/answer_revisions store raw_text as TEXT NOT NULL.
                raw_text = ""
            option_idx = request.get("selected_option_index")
            validate_exit_kind(exit_kind, raw_text=raw_text, selected_option_index=option_idx)
            if exit_kind == "FREE" and "raw_text" not in request:
                raise ValidationError("FREE answer requires raw_text field")
            options = _json_load(question["options_json"], [])
            if exit_kind == "CHOICE" and (option_idx is None or option_idx >= len(options)):
                raise ValidationError("selected_option_index does not match question options")
            if exit_kind == "CHOICE" and not (raw_text or "").strip() and option_idx is not None:
                # A picked option is a real answer even if the user typed nothing.
                raw_text = str(options[option_idx])
            quality = classify_content_quality(raw_text)
            has_text = bool((raw_text or "").strip())

            channel = "panel" if act["source_channel"] == "panel" else "mcp"
            try:
                origin_type = answer_origin_for(channel, act["actor_type"])
            except ValueError as exc:
                raise ValidationError(str(exc)) from exc

            now = now_iso()
            new_rev = expected + 1
            answer_id = new_id("ans")
            arev_id = new_id("arev")
            analysis_id = new_id("ana")
            structured = {}
            # Circular FKs: answer -> answer_revision/analysis; insert answer with NULL links first.
            uow.execute(
                "INSERT INTO answers(id, task_id, branch_id, question_id, exit_kind, raw_text, selected_option_index, "
                "structured_json, content_quality, channel, actor_type, origin_type, actor_id, analysis_status, "
                "latest_analysis_id, latest_revision_id, supersedes_answer_id, answered_at, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (answer_id, task_id, branch["id"], question_id, exit_kind, raw_text, option_idx,
                 json.dumps(structured, ensure_ascii=False), quality.value, channel, act["actor_type"],
                 origin_type.value, act["actor_id"], "ANALYSIS_PENDING", None, None,
                 supersedes, now, now),
            )
            uow.execute(
                "INSERT INTO answer_revisions(id, answer_id, revision_no, prev_revision_id, raw_text, exit_kind, "
                "structured_json, change_reason, channel, actor_type, actor_id, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (arev_id, answer_id, 1, None, raw_text, exit_kind, json.dumps(structured, ensure_ascii=False),
                 "SUPERSEDES" if supersedes else "INITIAL", channel, act["actor_type"], act["actor_id"], now),
            )
            uow.execute(
                "UPDATE question_nodes SET status='ANSWERED', latest_answer_id=?, answered_at=?, "
                "branch_id=COALESCE(branch_id, ?) WHERE id=?",
                (answer_id, now, branch["id"], question_id),
            )
            new_question_rev = bump_question_revision(uow, question_id)
            new_branch_rev = bump_branch_revision(uow, branch["id"])
            uow.execute(
                "INSERT INTO analyses(id, task_id, branch_id, answer_id, status, based_on_task_revision, "
                "based_on_branch_revision, based_on_question_revision, attempt_count, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (analysis_id, task_id, branch["id"], answer_id, "PENDING", new_rev,
                 new_branch_rev, new_question_rev, 0, now),
            )
            uow.execute(
                "UPDATE answers SET latest_analysis_id=?, latest_revision_id=? WHERE id=?",
                (analysis_id, arev_id, answer_id),
            )
            uow.update_task(
                task_id, expected_revision=expected,
                fields={
                    "pending_answer_id": answer_id,
                    "pending_analysis_id": analysis_id,
                    "current_question_id": refresh_task_projection(uow, task_id)["current_question_id"],
                    "updated_at": now,
                },
                new_revision=new_rev,
            )
            new_graph_rev = bump_graph_revision(uow, task_id)
            work_item = WorkItemService(self.db, self.config).create_analysis_work_item(
                uow,
                task_id=task_id,
                branch_id=branch["id"],
                answer_id=answer_id,
                analysis_id=analysis_id,
                base_task_revision=new_rev,
                base_graph_revision=new_graph_rev,
                base_branch_revision=new_branch_rev,
                base_question_revision=new_question_rev,
                question_id=question_id,
                now=now,
            )
            uow.execute("UPDATE analyses SET work_item_id=? WHERE id=?", (work_item["work_item_id"], analysis_id))
            writer = EventWriter(uow)
            if exit_kind == "SKIP":
                writer.append(
                    event_type="AnswerSkipped", workspace_id=workspace_id, task_id=task_id,
                    payload={
                        "answer_id": answer_id, "analysis_id": analysis_id, "question_id": question_id,
                        "content_quality": quality.value, "has_text": has_text,
                        "skip_reason_present": has_text, "origin_type": origin_type.value,
                    },
                    actor_type=act["actor_type"], actor_id=act["actor_id"],
                    source_channel=act["source_channel"], aggregate_revision=new_rev, occurred_at=now,
                )
            else:
                writer.append(
                    event_type="AnswerSubmitted", workspace_id=workspace_id, task_id=task_id,
                    payload={
                        "answer_id": answer_id, "analysis_id": analysis_id, "question_id": question_id,
                        "exit_kind": exit_kind, "content_quality": quality.value, "has_text": has_text,
                        "origin_type": origin_type.value,
                    },
                    actor_type=act["actor_type"], actor_id=act["actor_id"],
                    source_channel=act["source_channel"], aggregate_revision=new_rev, occurred_at=now,
                )
            CheckpointWriter(uow).write(task_id, trigger="MANUAL")
            response = {
                "answer": answer_ref(uow, answer_id),
                "analysis": analysis_summary(uow, analysis_id),
                "turn": get_turn(uow, task_id),
            }
            uow.put_idempotent(tool_name, idem_key, fingerprint, response, workspace_id=workspace_id, task_id=task_id)
            if replay_trace is not None:
                replay_trace["replayed"] = False
        return response
