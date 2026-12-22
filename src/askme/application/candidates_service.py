"""Initial candidates, candidate selection and deferral services (Phase 1)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any, Mapping

import jsonschema

from ..config import Config, PROJECT_ROOT
from ..domain.events import EventWriter
from ..domain.refs import validate_refs
from ..domain.state_machines import can_transition_candidate, can_transition_candidate_set
from ..errors import (
    StateTransitionError,
    ValidationError,
)
from ..ids import new_id
from ..timeutil import now_iso, utcnow
from .questioning import task_questioning_method
from .tasks_service import (
    TaskService,
    _json_load,
    candidate_set_view,
    get_turn,
    load_task_settings,
    question_view,
)
from .recovery import CheckpointWriter
from .revisions import bump_branch_revision, bump_graph_revision, ensure_task_root_branch
from .branches_service import (
    create_branch,
    multi_branch_enabled,
    next_queue_position,
    require_task_writable,
    sync_task_compat_mode_committed,
)
from .tx import UnitOfWork, request_fingerprint
from .learning_strategies.composition import get_task_engine
from .work_items_service import WorkItemService


def _normalize_text(text: str) -> str:
    return " ".join(str(text).split()).casefold()


def _load_schema(name: str) -> dict[str, Any]:
    return json.loads((PROJECT_ROOT / "schemas" / name).read_text(encoding="utf-8"))


def validate_initial_candidates(document: Mapping[str, Any]) -> None:
    schema = _load_schema("initial-candidates.v1.1.schema.json")
    try:
        jsonschema.validate(document, schema)
    except jsonschema.ValidationError as exc:
        raise ValidationError(f"initial candidates schema invalid: {exc.message}") from exc
    for idx, cand in enumerate(document.get("candidates", [])):
        _validate_question_options(cand, f"candidates[{idx}].options")


def _validate_question_options(cand: Mapping[str, Any], path: str) -> None:
    import os
    options = cand.get("options")
    if os.environ.get("ASKME_RELAX_OPTIONS_VALIDATION") == "1" and not options:
        return
    if not isinstance(options, list) or not (2 <= len(options) <= 5):
        raise ValidationError(
            f"{path}: 每个问题必须提供 2–5 个推荐回答选项（当前 {len(options) if isinstance(options, list) else 0} 个）"
        )
    for j, opt in enumerate(options):
        if not isinstance(opt, str) or not opt.strip():
            raise ValidationError(f"{path}[{j}]: 推荐回答选项必须是非空字符串")


class CandidateService:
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

    def commit_initial_candidates(self, request: Mapping[str, Any], *, actor: Mapping[str, Any] | None = None) -> dict[str, Any]:
        tool_name = "askme_commit_initial_candidates"
        idem_key = request["idempotency_key"]
        fingerprint = request_fingerprint(tool_name, request)
        act = self._actor(actor)
        document = request["candidates"]
        validate_initial_candidates(document)
        work_item_id = request.get("work_item_id")

        uow = UnitOfWork(self.db)
        response: dict[str, Any]
        with uow.transaction():
            cached = uow.get_idempotent(tool_name, idem_key, fingerprint)
            if cached is not None:
                response = cached
            else:
                workspace_id = request["workspace_id"]
                task_id = request["task_id"]
                task = self.tasks._require_task_in_workspace(uow, workspace_id, task_id)
                if not work_item_id:
                    opening_row = uow.query_one(
                        "SELECT id FROM work_items WHERE task_id=? AND kind='OPENING'", (task_id,)
                    )
                    if opening_row is not None:
                        work_item_id = opening_row["id"]
                if work_item_id:
                    wi = uow.query_one(
                        "SELECT * FROM work_items WHERE id=? AND task_id=?", (work_item_id, task_id)
                    )
                    if wi is None or wi["kind"] != "OPENING":
                        raise ValidationError("work_item_id must reference an OPENING work item in this task")
                    if wi["status"] == "CANCELLED":
                        raise StateTransitionError("opening work item was cancelled")
                if document.get("task_id") != task_id:
                    raise ValidationError("candidates.task_id must match task_id")
                if int(document.get("based_on_task_revision")) != int(task["revision"]):
                    raise ValidationError("candidates.based_on_task_revision is stale")
                existing = uow.query_one("SELECT COUNT(*) AS c FROM candidate_sets WHERE task_id=?", (task_id,))
                if int(existing["c"]) > 0:
                    raise StateTransitionError("initial candidates already committed for this task")
                if task["status"] != "CREATED":
                    raise StateTransitionError(f"task status {task['status']} cannot accept initial candidates")
                if int(request["expected_revision"]) != int(task["revision"]):
                    from ..errors import StaleRevisionError
                    raise StaleRevisionError(int(request["expected_revision"]), int(task["revision"]))

                settings = load_task_settings(uow, task_id)
                opening_mode = self.config.effective("product.opening.mode", settings)
                opening_size = int(self.config.get("product.opening.opening_set_size"))
                legacy_mode = document.get("opening_mode_echo")
                if legacy_mode and legacy_mode != opening_mode:
                    raise ValidationError("opening_mode_echo does not match effective opening mode")
                candidates = list(document["candidates"])
                if opening_mode == "anchor_then_expand":
                    if len(candidates) != 1:
                        raise ValidationError("anchor_then_expand requires exactly 1 initial candidate")
                else:
                    if not (1 <= len(candidates) <= opening_size):
                        raise ValidationError(f"opening_set allows 1..{opening_size} initial candidates")

                normalized: set[str] = set()
                for cand in candidates:
                    norm = _normalize_text(cand["text"])
                    if norm in normalized:
                        raise ValidationError("duplicate candidate question text")
                    normalized.add(norm)
                    refs = cand.get("source_refs", [])
                    validate_refs(refs)
                    for ref in refs:
                        if ref != f"task:{task_id}":
                            raise ValidationError("initial candidate source_refs may only reference this task")

                now = now_iso()
                branch = ensure_task_root_branch(uow, task)
                cset_id = new_id("cset")
                ttl_days = int(self.config.get("product.candidates.set_ttl_days"))
                expires_at = (utcnow() + timedelta(days=ttl_days)).strftime("%Y-%m-%dT%H:%M:%S.") + f"{utcnow().microsecond // 1000:03d}Z" if ttl_days > 0 else None
                uow.execute(
                    "INSERT INTO candidate_sets(id, task_id, branch_id, trigger_answer_id, source_analysis_id, generation_mode, "
                    "status, created_at, resolved_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (cset_id, task_id, branch["id"], None, None, "initial", "PROPOSED", now, None, expires_at),
                )
                candidate_ids: list[str] = []
                for idx, cand in enumerate(candidates):
                    cid = new_id("cand")
                    candidate_ids.append(cid)
                    why = cand["why_asked"]
                    order = cand.get("recommended_order")
                    if order is None:
                        order = idx
                    uow.execute(
                        "INSERT INTO question_candidates(id, candidate_set_id, task_id, text, angle_tag, why_purpose, "
                        "why_wanted_info, why_helps_with, options_json, source_refs_json, recommended_order, status, created_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (cid, cset_id, task_id, cand["text"], cand["angle_tag"], why["purpose"],
                         why["wanted_info"], why["helps_with"], json.dumps(cand.get("options", []), ensure_ascii=False),
                         json.dumps(cand.get("source_refs", []), ensure_ascii=False), order, "PROPOSED", now),
                    )
                new_rev = uow.update_task(
                    task_id, expected_revision=int(task["revision"]),
                    fields={"active_candidate_set_id": cset_id, "updated_at": now},
                )
                bump_branch_revision(uow, branch["id"])
                EventWriter(uow).append(
                    event_type="CandidateSetGenerated", workspace_id=workspace_id, task_id=task_id,
                    payload={
                        "candidate_set_id": cset_id,
                        "generation_mode": "initial",
                        "trigger_answer_id": None,
                        "source_analysis_id": None,
                        "candidate_ids": candidate_ids,
                    },
                    actor_type=act["actor_type"], actor_id=act["actor_id"],
                    source_channel=act["source_channel"], aggregate_revision=new_rev, occurred_at=now,
                )
                CheckpointWriter(uow).write(task_id, trigger="MANUAL")
                response = {
                    "candidate_set": candidate_set_view(uow, cset_id),
                    "turn": get_turn(uow, task_id),
                }
                uow.put_idempotent(tool_name, idem_key, fingerprint, response, workspace_id=workspace_id, task_id=task_id)
        if work_item_id and response is not None:
            response = self._finalize_opening_commit(
                workspace_id=request["workspace_id"], task_id=request["task_id"],
                work_item_id=work_item_id, idem_key=idem_key,
                cset_id=response["candidate_set"]["candidate_set_id"],
                response=response, actor=act,
            )
        return response

    def _finalize_opening_commit(
        self, *, workspace_id: str, task_id: str, work_item_id: str, idem_key: str,
        cset_id: str, response: dict[str, Any], actor: Mapping[str, Any] | None,
    ) -> dict[str, Any]:
        """Activate all opening candidates and complete the OPENING Work Item.

        Runs after the candidate-set transaction commits so host retries (same
        idempotency key -> cached response) can repair a crash between commit and
        activation/completion.
        """
        work_items = WorkItemService(self.db, self.config)
        wi = work_items.get(work_item_id)
        if wi is None or wi["kind"] != "OPENING":
            return response
        if wi["status"] == "CANCELLED":
            raise StateTransitionError("opening work item was cancelled")
        if wi["status"] == "COMPLETED":
            return response

        from ..errors import StaleRevisionError

        uow = UnitOfWork(self.db)
        qcount = int(uow.query_one(
            "SELECT COUNT(*) AS c FROM question_nodes WHERE task_id=?", (task_id,)
        )["c"])
        if qcount == 0:
            rows = uow.query(
                "SELECT id FROM question_candidates WHERE candidate_set_id=? AND status='PROPOSED' "
                "ORDER BY recommended_order, id", (cset_id,)
            )
            candidate_ids = [r["id"] for r in rows]
            if candidate_ids:
                selected = None
                for attempt in range(3):
                    fresh = UnitOfWork(self.db).require_task(task_id)
                    try:
                        selected = self.select_candidates({
                            "idempotency_key": f"opening-activate-{cset_id}",
                            "expected_revision": int(fresh["revision"]),
                            "workspace_id": workspace_id,
                            "task_id": task_id,
                            "candidate_set_id": cset_id,
                            "candidate_ids": candidate_ids,
                        }, actor=actor)
                        break
                    except StaleRevisionError:
                        if attempt == 2:
                            raise
                if selected is not None:
                    response = {
                        "candidate_set": selected["candidate_set"],
                        "turn": selected["turn"],
                    }
        uow3 = UnitOfWork(self.db)
        final_response = {
            "candidate_set": candidate_set_view(uow3, cset_id),
            "turn": get_turn(uow3, task_id),
        }
        uow2 = UnitOfWork(self.db)
        with uow2.transaction():
            work_items.complete_for_opening(uow2, work_item_id=work_item_id)
            uow2.execute(
                "UPDATE idempotency_records SET response_json=? WHERE tool_name=? AND idempotency_key=?",
                (json.dumps(final_response, ensure_ascii=False, sort_keys=True),
                 "askme_commit_initial_candidates", idem_key),
            )
        return final_response

    def select_candidates(self, request: Mapping[str, Any], *, actor: Mapping[str, Any] | None = None) -> dict[str, Any]:
        tool_name = "askme_select_candidates"
        idem_key = request["idempotency_key"]
        fingerprint = request_fingerprint(tool_name, request)
        act = self._actor(actor)
        sync_task_compat_mode_committed(self.db, self.config, request["task_id"])
        uow = UnitOfWork(self.db)
        with uow.transaction():
            cached = uow.get_idempotent(tool_name, idem_key, fingerprint)
            if cached is not None:
                return cached
            workspace_id = request["workspace_id"]
            task_id = request["task_id"]
            task = self.tasks._require_task_in_workspace(uow, workspace_id, task_id)
            settings = load_task_settings(uow, task_id)
            task = require_task_writable(uow, self.config, task, settings)
            expected = int(request["expected_revision"])
            if expected != int(task["revision"]):
                from ..errors import StaleRevisionError
                raise StaleRevisionError(expected, int(task["revision"]))
            cset_id = request["candidate_set_id"]
            cset = uow.query_one("SELECT * FROM candidate_sets WHERE id=? AND task_id=?", (cset_id, task_id))
            if cset is None:
                raise ValidationError(f"candidate set not found in task: {cset_id}")
            root_branch = ensure_task_root_branch(uow, task)

            enabled = multi_branch_enabled(self.config, settings)
            branch_for_check = root_branch
            if cset["branch_id"]:
                cb = uow.query_one(
                    "SELECT * FROM interview_branches WHERE id=? AND task_id=?",
                    (cset["branch_id"], task_id),
                )
                if cb is not None:
                    branch_for_check = cb
            if request.get("branch_id") and request["branch_id"] != branch_for_check["id"]:
                raise ValidationError("branch_id does not match candidate set branch")
            if request.get("expected_branch_revision") is not None:
                expected_branch = int(request["expected_branch_revision"])
                if expected_branch != int(branch_for_check["revision"]):
                    from ..errors import StaleBranchRevisionError
                    raise StaleBranchRevisionError(expected_branch, int(branch_for_check["revision"]))
            if not can_transition_candidate_set(cset["status"], "PARTIALLY_SELECTED"):
                raise StateTransitionError(f"candidate set status {cset['status']} cannot be selected")
            candidate_ids = list(request["candidate_ids"])
            if len(set(candidate_ids)) != len(candidate_ids):
                raise ValidationError("candidate_ids must be unique")
            max_select = self.config.get("product.candidates.max_select_per_set")
            if max_select is not None and len(candidate_ids) > int(max_select):
                raise ValidationError(f"at most {max_select} candidates may be selected at once")
            rows = []
            for cid in candidate_ids:
                row = uow.query_one(
                    "SELECT * FROM question_candidates WHERE id=? AND candidate_set_id=? AND task_id=?",
                    (cid, cset_id, task_id),
                )
                if row is None:
                    raise ValidationError(f"candidate not found in set: {cid}")
                if not can_transition_candidate(row["status"], "SELECTED"):
                    raise StateTransitionError(f"candidate {cid} status {row['status']} cannot be selected")
                rows.append(row)

            max_open = int(self.config.get("product.candidates.max_open_questions") or 6)
            open_row = uow.query_one(
                "SELECT COUNT(*) AS c FROM question_nodes WHERE task_id=? AND status IN ('ACTIVE','QUEUED')",
                (task_id,),
            )
            if int(open_row["c"]) + len(rows) > max_open:
                raise ValidationError(
                    f"open question limit reached ({max_open}): answer or defer current questions before expanding more"
                )
            now = now_iso()
            created_questions: list[dict[str, Any]] = []
            question_ids: list[str] = []
            first_new_active_id: str | None = None
            parent_question_id = None
            parent_branch_id = None
            parent_branch_row = None
            if cset["source_analysis_id"]:
                prow = uow.query_one(
                    "SELECT q.id AS question_id, q.branch_id AS branch_id FROM analyses an "
                    "JOIN answers ans ON ans.id = an.answer_id "
                    "JOIN question_nodes q ON q.id = ans.question_id "
                    "WHERE an.id=? AND an.task_id=?",
                    (cset["source_analysis_id"], task_id),
                )
                if prow is not None:
                    parent_question_id = prow["question_id"]
                    parent_branch_id = prow["branch_id"] or root_branch["id"]
                    parent_branch_row = uow.query_one(
                        "SELECT * FROM interview_branches WHERE id=?", (parent_branch_id,)
                    )

            parent_q_method = None
            if parent_question_id:
                pq = uow.query_one("SELECT questioning_method FROM question_nodes WHERE id=?", (parent_question_id,))
                if pq is not None:
                    parent_q_method = pq["questioning_method"]
            if enabled:
                for row in rows:
                    qid = new_id("q")
                    question_ids.append(qid)
                    if cset["source_analysis_id"]:
                        branch_row = create_branch(
                            uow, task, origin_kind="QUESTION",
                            parent_branch_id=parent_branch_row["id"] if parent_branch_row else root_branch["id"],
                            origin_question_id=parent_question_id,
                            origin_analysis_id=cset["source_analysis_id"],
                            origin_candidate_id=row["id"],
                            label=(row["angle_tag"] or "方向"),
                            angle_tag=row["angle_tag"],
                        )
                        q_parent = parent_question_id
                    else:
                        root_has_q = uow.query_one(
                            "SELECT COUNT(*) AS c FROM question_nodes WHERE branch_id=?",
                            (root_branch["id"],),
                        )["c"]
                        if int(root_has_q) == 0:
                            branch_row = root_branch
                            # Label the reused root branch after the chosen direction for UI clarity.
                            if (branch_row["angle_tag"] in (None, "", "GENERAL")):
                                uow.execute(
                                    "UPDATE interview_branches SET label=?, angle_tag=? WHERE id=?",
                                    ((row["angle_tag"] or "方向"), row["angle_tag"] or "GENERAL", branch_row["id"]),
                                )
                                branch_row = uow.query_one(
                                    "SELECT * FROM interview_branches WHERE id=?", (branch_row["id"],)
                                )
                        else:
                            branch_row = create_branch(
                                uow, task, origin_kind="TASK_ROOT",
                                parent_branch_id=None, origin_question_id=None,
                                origin_analysis_id=None, origin_candidate_id=row["id"],
                                label=(row["angle_tag"] or "方向"),
                                angle_tag=row["angle_tag"],
                            )
                        q_parent = None
                    q_pos = next_queue_position(uow, branch_row["id"])
                    uow.execute(
                        "INSERT INTO question_nodes(id, task_id, branch_id, parent_question_id, candidate_set_id, source_candidate_id, "
                        "generation_mode, queue_position, text, why_purpose, why_wanted_info, why_helps_with, options_json, "
                        "status, revision, created_at, activated_at, questioning_method) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (qid, task_id, branch_row["id"], q_parent, cset_id, row["id"], cset["generation_mode"],
                         q_pos, row["text"], row["why_purpose"], row["why_wanted_info"], row["why_helps_with"],
                         row["options_json"], "ACTIVE", 1, now, now, (parent_q_method or task_questioning_method(uow, task_id, row["text"]))),
                    )
                    uow.execute(
                        "UPDATE question_candidates SET status='SELECTED', created_question_id=?, resolved_at=? WHERE id=?",
                        (qid, now, row["id"]),
                    )
                    bump_branch_revision(uow, branch_row["id"])
                    if first_new_active_id is None:
                        first_new_active_id = qid
                    get_task_engine(uow, task_id).on_question_created(
                        uow, task_id, qid, q_parent, dict(row), cset["source_analysis_id"], now
                    )
                    created_questions.append({
                        "question_id": qid, "text": row["text"], "status": "ACTIVE", "queue_position": q_pos,
                        "source_candidate_id": row["id"], "parent_question_id": q_parent,
                        "branch_id": branch_row["id"],
                    })
            else:
                # Legacy single-ACTIVE compatibility path (feature flag off).
                branch = branch_for_check
                current_active = uow.query_one(
                    "SELECT * FROM question_nodes WHERE task_id=? AND status='ACTIVE' LIMIT 1", (task_id,)
                )
                for offset, row in enumerate(rows):
                    qid = new_id("q")
                    question_ids.append(qid)
                    activate = current_active is None and offset == 0
                    status = "ACTIVE" if activate else "QUEUED"
                    activated_at = now if activate else None
                    if activate:
                        first_new_active_id = qid
                    q_pos = next_queue_position(uow, branch["id"])
                    uow.execute(
                        "INSERT INTO question_nodes(id, task_id, branch_id, parent_question_id, candidate_set_id, source_candidate_id, "
                        "generation_mode, queue_position, text, why_purpose, why_wanted_info, why_helps_with, options_json, "
                        "status, revision, created_at, activated_at, questioning_method) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (qid, task_id, branch["id"], parent_question_id, cset_id, row["id"], cset["generation_mode"],
                         q_pos, row["text"], row["why_purpose"], row["why_wanted_info"], row["why_helps_with"],
                         row["options_json"], status, 1, now, activated_at, (parent_q_method or task_questioning_method(uow, task_id, row["text"]))),
                    )
                    uow.execute(
                        "UPDATE question_candidates SET status='SELECTED', created_question_id=?, resolved_at=? WHERE id=?",
                        (qid, now, row["id"]),
                    )
                    get_task_engine(uow, task_id).on_question_created(
                        uow, task_id, qid, parent_question_id, dict(row), cset["source_analysis_id"], now
                    )
                    created_questions.append({
                        "question_id": qid, "text": row["text"], "status": status, "queue_position": q_pos,
                        "source_candidate_id": row["id"], "parent_question_id": parent_question_id,
                        "branch_id": branch["id"],
                    })
                bump_branch_revision(uow, branch["id"])

            remaining = uow.query_one(
                "SELECT COUNT(*) AS c FROM question_candidates WHERE candidate_set_id=? AND status IN ('PROPOSED','DEFERRED')",
                (cset_id,),
            )["c"]
            if int(remaining) > 0:
                set_status = "PARTIALLY_SELECTED"
                resolved_at = None
            else:
                set_status = "SELECTED"
                resolved_at = now
            uow.execute(
                "UPDATE candidate_sets SET branch_id=COALESCE(branch_id, ?), status=?, resolved_at=? WHERE id=?",
                (branch_for_check["id"], set_status, resolved_at, cset_id),
            )
            bump_graph_revision(uow, task_id)

            fields: dict[str, Any] = {"active_candidate_set_id": None, "updated_at": now}
            if task["status"] == "CREATED":
                fields["status"] = "ACTIVE"
            if task["current_question_id"] is None and first_new_active_id:
                fields["current_question_id"] = first_new_active_id
            new_rev = uow.update_task(task_id, expected_revision=expected, fields=fields)

            writer = EventWriter(uow)
            writer.append(
                event_type="CandidateSelected", workspace_id=workspace_id, task_id=task_id,
                payload={"candidate_set_id": cset_id, "candidate_ids": candidate_ids, "question_ids": question_ids},
                actor_type=act["actor_type"], actor_id=act["actor_id"],
                source_channel=act["source_channel"], aggregate_revision=new_rev, occurred_at=now,
            )
            for c in created_questions:
                writer.append(
                    event_type="QuestionActivated", workspace_id=workspace_id, task_id=task_id,
                    payload={
                        "question_id": c["question_id"], "candidate_id": c["source_candidate_id"],
                        "parent_question_id": c["parent_question_id"], "queue_position": c["queue_position"],
                        "branch_id": c.get("branch_id"),
                    },
                    actor_type=act["actor_type"], actor_id=act["actor_id"],
                    source_channel=act["source_channel"], aggregate_revision=new_rev, occurred_at=now,
                )

            task_row = uow.require_task(task_id)
            q_rows = []
            for qid in question_ids:
                qr = uow.query_one("SELECT * FROM question_nodes WHERE id=?", (qid,))
                if qr is not None:
                    q_rows.append(question_view(qr))
            active_question_id = task_row["current_question_id"]
            CheckpointWriter(uow).write(task_id, trigger="MANUAL")
            response = {
                "candidate_set": candidate_set_view(uow, cset_id),
                "question_nodes": q_rows,
                "active_question_id": active_question_id,
                "turn": get_turn(uow, task_id),
            }
            if enabled:
                response["branches"] = [
                    {"branch_id": c["branch_id"], "question_id": c["question_id"], "status": c["status"]}
                    for c in created_questions
                ]
            uow.put_idempotent(tool_name, idem_key, fingerprint, response, workspace_id=workspace_id, task_id=task_id)
        return response

    def defer_candidates(self, request: Mapping[str, Any], *, actor: Mapping[str, Any] | None = None) -> dict[str, Any]:
        tool_name = "askme_defer_candidates"
        idem_key = request["idempotency_key"]
        fingerprint = request_fingerprint(tool_name, request)
        act = self._actor(actor)
        sync_task_compat_mode_committed(self.db, self.config, request["task_id"])
        uow = UnitOfWork(self.db)
        with uow.transaction():
            cached = uow.get_idempotent(tool_name, idem_key, fingerprint)
            if cached is not None:
                return cached
            workspace_id = request["workspace_id"]
            task_id = request["task_id"]
            task = self.tasks._require_task_in_workspace(uow, workspace_id, task_id)
            settings = load_task_settings(uow, task_id)
            task = require_task_writable(uow, self.config, task, settings)
            expected = int(request["expected_revision"])
            if expected != int(task["revision"]):
                from ..errors import StaleRevisionError
                raise StaleRevisionError(expected, int(task["revision"]))
            cset_id = request["candidate_set_id"]
            cset = uow.query_one("SELECT * FROM candidate_sets WHERE id=? AND task_id=?", (cset_id, task_id))
            if cset is None:
                raise ValidationError(f"candidate set not found in task: {cset_id}")
            candidate_ids = request.get("candidate_ids") or []
            if candidate_ids:
                rows = []
                for cid in candidate_ids:
                    row = uow.query_one(
                        "SELECT * FROM question_candidates WHERE id=? AND candidate_set_id=? AND task_id=?",
                        (cid, cset_id, task_id),
                    )
                    if row is None:
                        raise ValidationError(f"candidate not found in set: {cid}")
                    if not can_transition_candidate(row["status"], "DEFERRED"):
                        raise StateTransitionError(f"candidate {cid} status {row['status']} cannot be deferred")
                    rows.append(row)
            else:
                rows = uow.query(
                    "SELECT * FROM question_candidates WHERE candidate_set_id=? AND status='PROPOSED'",
                    (cset_id,),
                )
                candidate_ids = [r["id"] for r in rows]
            if not candidate_ids:
                raise ValidationError("no candidates to defer")
            now = now_iso()
            for cid in candidate_ids:
                uow.execute(
                    "UPDATE question_candidates SET status='DEFERRED', resolved_at=? WHERE id=?", (now, cid)
                )
            selected_count = uow.query_one(
                "SELECT COUNT(*) AS c FROM question_candidates WHERE candidate_set_id=? AND status='SELECTED'",
                (cset_id,),
            )["c"]
            proposed_count = uow.query_one(
                "SELECT COUNT(*) AS c FROM question_candidates WHERE candidate_set_id=? AND status='PROPOSED'",
                (cset_id,),
            )["c"]
            if int(proposed_count) == 0:
                new_set_status = "PARTIALLY_SELECTED" if int(selected_count) > 0 else "DEFERRED"
            else:
                new_set_status = cset["status"]
            if new_set_status != cset["status"]:
                uow.execute("UPDATE candidate_sets SET status=? WHERE id=?", (new_set_status, cset_id))
            branch = None
            if cset["branch_id"]:
                branch = uow.query_one(
                    "SELECT * FROM interview_branches WHERE id=? AND task_id=?", (cset["branch_id"], task_id)
                )
            if branch is None:
                branch = ensure_task_root_branch(uow, task)
                uow.execute(
                    "UPDATE candidate_sets SET branch_id=COALESCE(branch_id, ?) WHERE id=?",
                    (branch["id"], cset_id),
                )
            bump_branch_revision(uow, branch["id"])
            fields: dict[str, Any] = {"updated_at": now}
            if task["active_candidate_set_id"] is None:
                fields["active_candidate_set_id"] = cset_id
            new_rev = uow.update_task(task_id, expected_revision=expected, fields=fields)
            EventWriter(uow).append(
                event_type="CandidateDeferred", workspace_id=workspace_id, task_id=task_id,
                payload={"candidate_set_id": cset_id, "candidate_ids": candidate_ids},
                actor_type=act["actor_type"], actor_id=act["actor_id"],
                source_channel=act["source_channel"], aggregate_revision=new_rev, occurred_at=now,
            )
            CheckpointWriter(uow).write(task_id, trigger="MANUAL")
            response = {
                "candidate_set": candidate_set_view(uow, cset_id),
                "turn": get_turn(uow, task_id),
            }
            uow.put_idempotent(tool_name, idem_key, fingerprint, response, workspace_id=workspace_id, task_id=task_id)
        return response
