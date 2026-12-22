"""Result Request / Barrier / immutable snapshot / Artifact / Claims (P2-04 B8)."""

from __future__ import annotations

import json
import re
from typing import Any, Mapping

import jsonschema

from ..config import Config, PROJECT_ROOT
from ..domain.events import EventWriter
from ..errors import (
    LegacyReadOnlyError,
    ResultBarrierPendingError,
    ResultError,
    StaleReferenceError,
    StaleResultBaseError,
    StateTransitionError,
    TaskNotFoundError,
    ValidationError,
)
from ..ids import new_id
from ..i18n import DEFAULT_LANG, result_markdown_title, result_section_title, tr
from .language import detect_output_language, language_directive
from ..timeutil import now_iso
from .recovery import CheckpointWriter
from .revisions import graph_hash
from .branches_service import refresh_task_projection, require_task_writable, sync_task_compat_mode_committed
from .tasks_service import TaskService, _json_load, analysis_summary, get_turn, load_task_settings
from .tx import UnitOfWork, request_fingerprint
from .work_items_service import WorkItemService

CONTENT_SECTIONS = (
    "task_restatement", "evidence_supported", "user_preferences", "user_constraints",
    "assumptions", "open_questions", "conflicts_and_conditions", "recommendations",
    "next_steps", "sources_and_versions",
)
ARRAY_SECTIONS = CONTENT_SECTIONS[1:]
SECTION_CLAIM_KIND = {
    "task_restatement": "EVIDENCE",
    "evidence_supported": "EVIDENCE",
    "user_preferences": "PREFERENCE",
    "user_constraints": "PREFERENCE",
    "assumptions": "ASSUMPTION",
    "open_questions": "OPEN_QUESTION",
    "conflicts_and_conditions": "EVIDENCE",
    "recommendations": "RECOMMENDATION",
    "next_steps": "RECOMMENDATION",
    "sources_and_versions": "EVIDENCE",
}
SECTION_ENUM = {
    "task_restatement": "TASK_RESTATEMENT",
    "evidence_supported": "EVIDENCE_SUPPORTED",
    "user_preferences": "USER_PREFERENCES",
    "user_constraints": "USER_CONSTRAINTS",
    "assumptions": "ASSUMPTIONS",
    "open_questions": "OPEN_QUESTIONS",
    "conflicts_and_conditions": "CONFLICTS_AND_CONDITIONS",
    "recommendations": "RECOMMENDATIONS",
    "next_steps": "NEXT_STEPS",
    "sources_and_versions": "SOURCES_AND_VERSIONS",
}
SECTION_BY_ENUM = {v: k for k, v in SECTION_ENUM.items()}
CLAIM_KINDS = ("EVIDENCE", "PREFERENCE", "ASSUMPTION", "OPEN_QUESTION", "RECOMMENDATION")
SOURCE_REF_RE = re.compile(r"^(answer|analysis|info_version):[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
TERMINAL_ANALYSIS = ("COMMITTED", "CANCELLED")


def _snapshot_id() -> str:
    return new_id("snap")


def _request_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": "1.0",
        "result_request_id": row["id"],
        "task_id": row["task_id"],
        "requested_by_actor_type": row["requested_by_actor_type"],
        "requested_by_actor_id": row["requested_by_actor_id"],
        "status": row["status"],
        "base_graph_revision": row["base_graph_revision"],
        "base_graph_hash": row["base_graph_hash"],
        "base_task_revision": row["base_task_revision"],
        "snapshot_id": row["snapshot_id"],
        "base_branch_count": row["base_branch_count"],
        "base_question_count": row["base_question_count"],
        "base_answer_count": row["base_answer_count"],
        "base_analysis_count": row["base_analysis_count"],
        "work_item_id": row["work_item_id"],
        "error_code": row["error_code"],
        "error_message": row["error_message"],
        "barrier_created_at": row["barrier_created_at"],
        "barrier_resolved_at": row["barrier_resolved_at"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "completed_at": row["completed_at"],
    }


def _artifact_view(uow: UnitOfWork, row: Mapping[str, Any], *, include_claims: bool = False) -> dict[str, Any]:
    data = {
        "schema_version": "1.0",
        "result_artifact_id": row["id"],
        "task_id": row["task_id"],
        "result_request_id": row["result_request_id"],
        "snapshot_id": row["snapshot_id"],
        "version_no": int(row["version_no"]),
        "status": row["status"],
        "graph_revision": int(row["graph_revision"]),
        "graph_hash": row["graph_hash"],
        "task_revision": int(row["task_revision"]),
        "content_json": _json_load(row["content_json"], {}),
        "content_markdown": row["content_markdown"],
        "source_refs_json": _json_load(row["source_refs_json"], []),
        "created_by_analysis_id": row["created_by_analysis_id"],
        "created_at": row["created_at"],
        "superseded_at": row["superseded_at"],
    }
    if include_claims:
        claims = list(uow.query(
            "SELECT * FROM result_claims WHERE result_artifact_id=? ORDER BY created_at, id", (row["id"],)
        ))
        data["claims"] = [
            {
                "schema_version": "1.0", "result_claim_id": c["id"],
                "result_artifact_id": c["result_artifact_id"],
                "result_request_id": c["result_request_id"], "snapshot_id": c["snapshot_id"],
                "section": c["section"], "claim_text": c["claim_text"], "claim_kind": c["claim_kind"],
                "source_refs_json": _json_load(c["source_refs_json"], []),
                "confidence_label": c["confidence_label"],
                "verification_label": c["verification_label"], "created_at": c["created_at"],
            }
            for c in claims
        ]
    return data


def _content_markdown(
    content: Mapping[str, Any], *, task_mode: str = "handoff", lang: str = DEFAULT_LANG,
) -> str:
    mode = "coach" if task_mode == "coach" else "handoff"
    lines = [
        result_markdown_title(mode, lang),
        "", "## " + result_section_title(mode, "task_restatement", lang), "",
        str(content.get("task_restatement", "")), "",
    ]
    for key in ARRAY_SECTIONS:
        lines.append("## " + result_section_title(mode, key, lang))
        lines.append("")
        items = content.get(key) or []
        if not items:
            lines.append(tr(lang, "result.md.none"))
        else:
            for item in items:
                lines.append(f"- {item}")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def _validate_content(content: Any) -> dict[str, Any]:
    if not isinstance(content, Mapping):
        raise ValidationError("result content must be an object")
    extra = set(content) - set(CONTENT_SECTIONS)
    missing = set(CONTENT_SECTIONS) - set(content)
    if missing:
        raise ValidationError(f"result content missing sections: {sorted(missing)}")
    if extra:
        raise ValidationError(f"result content has unknown sections: {sorted(extra)}")
    out: dict[str, Any] = {}
    tr = content["task_restatement"]
    if not isinstance(tr, str) or len(tr) > 4000:
        raise ValidationError("task_restatement must be a string <= 4000 chars")
    out["task_restatement"] = tr
    for key in ARRAY_SECTIONS:
        val = content[key]
        if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
            raise ValidationError(f"{key} must be an array of strings")
        out[key] = list(val)
    return out


class ResultService:
    def __init__(self, db: Any, config: Config) -> None:
        self.db = db
        self.config = config
        self.tasks = TaskService(db, config)

    def _actor(self, actor: Mapping[str, Any] | None) -> dict[str, Any]:
        a = dict(actor or {})
        return {
            "actor_type": a.get("actor_type", "PANEL_USER"),
            "actor_id": a.get("actor_id"),
            "source_channel": a.get("source_channel", "panel"),
            "host_name": a.get("host_name"),
            "host_version": a.get("host_version"),
        }

    # ------------------------------------------------------------------ views
    def get_result_request(self, result_request_id: str) -> dict[str, Any]:
        uow = UnitOfWork(self.db)
        row = uow.query_one("SELECT * FROM result_requests WHERE id=?", (result_request_id,))
        if row is None:
            raise ResultError(f"result request not found: {result_request_id}")
        out = _request_view(row)
        barriers = list(uow.query(
            "SELECT * FROM result_request_barriers WHERE result_request_id=? ORDER BY analysis_id",
            (result_request_id,),
        ))
        out["barriers"] = [
            {"analysis_id": b["analysis_id"], "resolved_at": b["resolved_at"], "resolution": b["resolution"]}
            for b in barriers
        ]
        artifact = uow.query_one(
            "SELECT * FROM result_artifacts WHERE result_request_id=? ORDER BY version_no DESC, id DESC LIMIT 1",
            (result_request_id,),
        )
        out["artifact"] = _artifact_view(uow, artifact, include_claims=True) if artifact is not None else None
        snapshot = uow.query_one("SELECT * FROM result_snapshots WHERE result_request_id=?", (result_request_id,))
        out["snapshot"] = (
            {
                "snapshot_id": snapshot["snapshot_id"], "graph_revision": int(snapshot["graph_revision"]),
                "graph_hash": snapshot["graph_hash"], "created_at": snapshot["created_at"],
            } if snapshot is not None else None
        )
        return out

    def list_result_requests(self, task_id: str) -> list[dict[str, Any]]:
        uow = UnitOfWork(self.db)
        rows = list(uow.query(
            "SELECT * FROM result_requests WHERE task_id=? ORDER BY created_at DESC, id DESC", (task_id,)
        ))
        return [_request_view(r) for r in rows]

    def list_result_artifacts(self, task_id: str) -> list[dict[str, Any]]:
        uow = UnitOfWork(self.db)
        rows = list(uow.query(
            "SELECT * FROM result_artifacts WHERE task_id=? ORDER BY version_no DESC, id DESC", (task_id,)
        ))
        return [_artifact_view(uow, r) for r in rows]

    def get_artifact(self, artifact_id: str) -> dict[str, Any]:
        uow = UnitOfWork(self.db)
        row = uow.query_one("SELECT * FROM result_artifacts WHERE id=?", (artifact_id,))
        if row is None:
            raise ResultError(f"result artifact not found: {artifact_id}")
        return _artifact_view(uow, row, include_claims=True)

    def localized_markdown(self, artifact_id: str, lang: str = DEFAULT_LANG) -> str:
        """Render Markdown headings in the requested language from the structured content."""
        uow = UnitOfWork(self.db)
        row = uow.query_one("SELECT * FROM result_artifacts WHERE id=?", (artifact_id,))
        if row is None:
            raise ResultError(f"result artifact not found: {artifact_id}")
        content = _json_load(row["content_json"], {})
        if not isinstance(content, dict) or "task_restatement" not in content:
            return row["content_markdown"] or ""
        task_mode = str(self._task_setting(uow, row["task_id"], "task.mode") or "handoff")
        return _content_markdown(content, task_mode=task_mode, lang=lang)

    # -------------------------------------------------------- snapshot helpers
    def _pending_analysis_rows(self, uow: UnitOfWork, task_id: str) -> list[Any]:
        return list(uow.query(
            "SELECT * FROM analyses WHERE task_id=? AND status IN ('PENDING','FAILED') "
            "ORDER BY created_at, id",
            (task_id,),
        ))

    def _build_snapshot_payload(self, uow: UnitOfWork, task_row: Mapping[str, Any], *,
                                snapshot_id: str, graph_revision: int, graph_digest: str,
                                now: str) -> dict[str, Any]:
        task_id = task_row["id"]
        workspace_id = task_row["workspace_id"]

        def rows(sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
            return [dict(r) for r in uow.query(sql, params)]

        branches = rows(
            "SELECT id, parent_branch_id, origin_kind, origin_question_id, origin_analysis_id, "
            "origin_candidate_id, label, angle_tag, status, revision, created_at, closed_at "
            "FROM interview_branches WHERE task_id=? ORDER BY created_at, id", (task_id,),
        )
        questions = rows(
            "SELECT id, branch_id, parent_question_id, candidate_set_id, source_candidate_id, "
            "generation_mode, queue_position, text, why_purpose, why_wanted_info, why_helps_with, "
            "options_json, status, revision, latest_answer_id, activated_at, answered_at, closed_at "
            "FROM question_nodes WHERE task_id=? ORDER BY queue_position, created_at, id", (task_id,),
        )
        for q in questions:
            q["options"] = _json_load(q.pop("options_json", None), [])
        answers = rows(
            "SELECT id, branch_id, question_id, exit_kind, raw_text, selected_option_index, "
            "structured_json, content_quality, origin_type, supersedes_answer_id, analysis_status, "
            "latest_analysis_id, answered_at FROM answers WHERE task_id=? ORDER BY answered_at, id",
            (task_id,),
        )
        for a in answers:
            a["structured"] = _json_load(a.pop("structured_json", None), {})
        analyses = rows(
            "SELECT id, branch_id, answer_id, status, feedback_json, coverage_json, candidate_set_id, "
            "committed_at FROM analyses WHERE task_id=? AND status='COMMITTED' ORDER BY committed_at, id",
            (task_id,),
        )
        for a in analyses:
            a["feedback"] = _json_load(a.pop("feedback_json", None), {})
            a["coverage"] = _json_load(a.pop("coverage_json", None), {})
        info_rows = rows(
            "SELECT r.id AS ref_id, r.info_node_id, r.info_node_version_id, r.activation_state, "
            "r.activation_reason, r.context_visible, n.scope AS node_scope, n.kind AS node_kind, "
            "n.sensitivity AS node_sensitivity, n.current_version_id, v.version_no, v.content, "
            "v.verification, v.volatility, v.applicable_scope, v.origin_type, v.content_form, "
            "v.source_refs_json, v.created_by_analysis_id, v.created_at AS version_created_at "
            "FROM task_info_references r JOIN info_nodes n ON n.id=r.info_node_id "
            "JOIN info_node_versions v ON v.id=r.info_node_version_id "
            "WHERE r.task_id=? ORDER BY r.created_at, r.id", (task_id,),
        )
        for r in info_rows:
            r["source_refs"] = _json_load(r.pop("source_refs_json", None), [])
        relations = rows(
            "SELECT id, from_type, from_id, to_type, to_id, relation, support_level, rationale, "
            "source_analysis_id FROM info_relations WHERE task_id=? ORDER BY id", (task_id,),
        )
        conflicts = rows(
            "SELECT id, status, conflict_kind, description, conditions, node_refs_json, "
            "source_refs_json, resolution_kind, resolution_note, created_by_analysis_id "
            "FROM conflicts WHERE task_id=? ORDER BY id", (task_id,),
        )
        for c in conflicts:
            c["node_refs"] = _json_load(c.pop("node_refs_json", None), [])
            c["source_refs"] = _json_load(c.pop("source_refs_json", None), [])
        task_cov = uow.query_one("SELECT * FROM task_coverage WHERE task_id=?", (task_id,))
        branch_cov = rows(
            "SELECT branch_id, touched_areas_json, open_questions_json, last_analysis_id, revision, updated_at "
            "FROM branch_coverage WHERE task_id=? ORDER BY branch_id", (task_id,),
        )
        for b in branch_cov:
            b["touched_areas"] = _json_load(b.pop("touched_areas_json", None), [])
            b["open_questions"] = _json_load(b.pop("open_questions_json", None), [])
        coverage = {
            "task": {
                "touched_areas": _json_load(task_cov["touched_areas_json"], []) if task_cov else [],
                "open_questions": _json_load(task_cov["open_questions_json"], []) if task_cov else [],
                "last_analysis_id": task_cov["last_analysis_id"] if task_cov else None,
            },
            "branches": branch_cov,
        }
        coach_material_value = str(self._task_setting(uow, task_id, "coach.material") or "")
        coach_material_path_value = str(self._task_setting(uow, task_id, "coach.material_path") or "")
        if not coach_material_value:
            from .material_reader import (
                load_text_from_path_cached,
                looks_like_local_path,
                normalize_local_path,
            )
            legacy_candidate = coach_material_path_value or str(self._task_setting(uow, task_id, "coach.source_url") or "")
            if legacy_candidate and looks_like_local_path(legacy_candidate):
                try:
                    norm = normalize_local_path(legacy_candidate)
                    if not coach_material_path_value:
                        coach_material_path_value = norm
                    coach_material_value, _truncated = load_text_from_path_cached(norm)
                except Exception:
                    pass
        pending = self._pending_analysis_rows(uow, task_id)
        return {
            "schema_version": "1.0",
            "snapshot_id": snapshot_id,
            "task_id": task_id,
            "workspace_id": workspace_id,
            "graph_revision": int(graph_revision),
            "graph_hash": graph_digest,
            "generated_at": now,
            "task": {
                "head_question": task_row["head_question"],
                "description": task_row["description"],
                "task_kind": task_row["task_kind"],
                "main_axis": task_row["main_axis"],
                "task_mode": (self._task_setting(uow, task_id, "task.mode") or "handoff"),
                "coach_material": coach_material_value[:10000],
                "coach_material_path": coach_material_path_value,
                "coach_source_title": str(self._task_setting(uow, task_id, "coach.source_title") or ""),
                "coach_source_url": str(self._task_setting(uow, task_id, "coach.source_url") or ""),
                "status": task_row["status"],
                "revision": int(task_row["revision"]),
                "compat_mode": task_row["compat_mode"],
            },
            "counts": {
                "branches": len(branches), "questions": len(questions), "answers": len(answers),
                "analyses": len(analyses), "info_nodes": len(info_rows), "pending_analyses": len(pending),
            },
            "branches": branches,
            "questions": questions,
            "answers": answers,
            "analyses": analyses,
            "info_nodes": info_rows,
            "relations": relations,
            "conflicts": conflicts,
            "coverage": coverage,
            "open_items": {
                "active_questions": [q["id"] for q in questions if q["status"] == "ACTIVE"],
                "queued_questions": [q["id"] for q in questions if q["status"] == "QUEUED"],
                "pending_analyses": [a["id"] for a in pending],
            },
        }

    def _finalize_waiting_request(self, uow: UnitOfWork, req_row: Mapping[str, Any], now: str) -> dict[str, Any]:
        task_id = req_row["task_id"]
        task = uow.query_one("SELECT * FROM tasks WHERE id=?", (task_id,))
        if task is None:
            raise TaskNotFoundError(task_id)
        graph_rev = int(task["graph_revision"] or 0)
        digest = graph_hash(uow, task_id)
        snap = _snapshot_id()
        payload = self._build_snapshot_payload(
            uow, task, snapshot_id=snap, graph_revision=graph_rev, graph_digest=digest, now=now
        )
        counts = payload["counts"]
        uow.execute(
            "INSERT INTO result_snapshots(snapshot_id, task_id, result_request_id, graph_revision, graph_hash, "
            "payload_json, created_at) VALUES (?,?,?,?,?,?,?)",
            (snap, task_id, req_row["id"], graph_rev, digest,
             json.dumps(payload, ensure_ascii=False, sort_keys=True), now),
        )
        uow.execute(
            "UPDATE result_requests SET status='QUEUED', base_graph_revision=?, base_graph_hash=?, "
            "base_task_revision=?, snapshot_id=?, base_branch_count=?, base_question_count=?, "
            "base_answer_count=?, base_analysis_count=?, barrier_resolved_at=?, updated_at=? WHERE id=?",
            (graph_rev, digest, int(task["revision"]), snap, counts["branches"], counts["questions"],
             counts["answers"], counts["analyses"], now, now, req_row["id"]),
        )
        work_item = WorkItemService(self.db, self.config).create_result_work_item(
            uow, task_id=task_id, result_request_id=req_row["id"],
            base_task_revision=int(task["revision"]), base_graph_revision=graph_rev,
            snapshot_id=snap, now=now,
        )
        uow.execute("UPDATE result_requests SET work_item_id=?, updated_at=? WHERE id=?",
                    (work_item["work_item_id"], now, req_row["id"]))
        updated = uow.query_one("SELECT * FROM result_requests WHERE id=?", (req_row["id"],))
        actor = {"actor_type": req_row["requested_by_actor_type"], "actor_id": req_row["requested_by_actor_id"],
                 "source_channel": "panel"}
        EventWriter(uow).append(
            event_type="ResultQueued", workspace_id=task["workspace_id"], task_id=task_id,
            payload={"result_request_id": req_row["id"], "snapshot_id": snap,
                     "work_item_id": work_item["work_item_id"], "base_graph_revision": graph_rev},
            actor_type=actor["actor_type"], actor_id=actor["actor_id"],
            source_channel=actor["source_channel"], aggregate_revision=int(task["revision"]), occurred_at=now,
        )
        return dict(updated)

    def resolve_barriers_for_analysis(self, uow: UnitOfWork, task_id: str, analysis_id: str,
                                      resolution: str, now: str) -> list[str]:
        """Resolve result barriers in the caller's transaction; finalize newly unlocked requests."""
        if resolution not in TERMINAL_ANALYSIS:
            raise ValidationError("barrier resolution must be COMMITTED or CANCELLED")
        affected = list(uow.query(
            "SELECT DISTINCT result_request_id FROM result_request_barriers "
            "WHERE analysis_id=? AND resolved_at IS NULL", (analysis_id,)
        ))
        if not affected:
            return []
        uow.execute(
            "UPDATE result_request_barriers SET resolved_at=?, resolution=? "
            "WHERE analysis_id=? AND resolved_at IS NULL",
            (now, resolution, analysis_id),
        )
        unlocked: list[str] = []
        for row in affected:
            req_id = row["result_request_id"]
            req = uow.query_one("SELECT * FROM result_requests WHERE id=?", (req_id,))
            if req is None or req["status"] != "WAITING_FOR_ANALYSIS":
                continue
            left = uow.query_one(
                "SELECT COUNT(*) AS c FROM result_request_barriers "
                "WHERE result_request_id=? AND resolved_at IS NULL", (req_id,)
            )["c"]
            if int(left) == 0:
                self._finalize_waiting_request(uow, req, now)
                unlocked.append(req_id)
        return unlocked

    # ------------------------------------------------------------- request API
    def request_result(self, request: Mapping[str, Any], *, actor: Mapping[str, Any] | None = None) -> dict[str, Any]:
        tool_name = "askme_request_result"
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
            if task["status"] not in ("ACTIVE", "PAUSED"):
                raise StateTransitionError(f"task status {task['status']} cannot request result")
            if request.get("expected_revision") is not None:
                exp = int(request["expected_revision"])
                if exp != int(task["revision"]):
                    from ..errors import StaleRevisionError
                    raise StaleRevisionError(exp, int(task["revision"]))
            req_id = new_id("rreq")
            now = now_iso()
            actor_type = request.get("requested_by_actor_type") or act["actor_type"]
            if actor_type not in ("PANEL_USER", "HOST_REPORTED_USER_INPUT", "SYSTEM"):
                raise ValidationError("requested_by_actor_type must be PANEL_USER/HOST_REPORTED_USER_INPUT/SYSTEM")
            pending = self._pending_analysis_rows(uow, task_id)
            status = "WAITING_FOR_ANALYSIS" if pending else "QUEUED"
            uow.execute(
                "INSERT INTO result_requests(id, task_id, requested_by_actor_type, requested_by_actor_id, status, "
                "barrier_created_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
                (req_id, task_id, actor_type, request.get("requested_by_actor_id") or act["actor_id"],
                 status, now, now, now),
            )
            for a in pending:
                uow.execute(
                    "INSERT INTO result_request_barriers(result_request_id, analysis_id, resolved_at, resolution) "
                    "VALUES (?,?,NULL,NULL)", (req_id, a["id"]),
                )
            req = uow.query_one("SELECT * FROM result_requests WHERE id=?", (req_id,))
            if pending:
                req = dict(req)
            else:
                req = self._finalize_waiting_request(uow, req, now)
            EventWriter(uow).append(
                event_type="ResultRequested", workspace_id=workspace_id, task_id=task_id,
                payload={"result_request_id": req_id, "status": req["status"],
                         "snapshot_id": req["snapshot_id"], "work_item_id": req["work_item_id"]},
                actor_type=act["actor_type"], actor_id=act["actor_id"],
                source_channel=act["source_channel"], aggregate_revision=int(task["revision"]), occurred_at=now,
            )
            response = {"result_request": self.get_result_request(req_id)}
            uow.put_idempotent(tool_name, idem_key, fingerprint, response, workspace_id=workspace_id, task_id=task_id)
        return response

    # -------------------------------------------------------- result context
    def _mark_stale(self, uow: UnitOfWork, req: Mapping[str, Any], *, current_rev: int,
                    current_hash: str, now: str) -> None:
        uow.execute(
            "UPDATE result_requests SET status='STALE', error_code='STALE_RESULT_BASE', "
            "error_message=?, updated_at=? WHERE id=? AND status NOT IN ('READY','CANCELLED','STALE')",
            (f"graph changed: base {req['base_graph_revision']} -> {current_rev}", now, req["id"]),
        )
        wi = uow.query_one(
            "SELECT * FROM work_items WHERE kind='RESULT' AND result_request_id=?", (req["id"],)
        )
        if wi is not None and wi["status"] not in ("COMPLETED", "CANCELLED"):
            uow.execute(
                "UPDATE work_items SET status='CANCELLED', attention_reason=NULL, last_error_code='STALE_RESULT_BASE', "
                "claimed_by_binding_id=NULL, claim_token_hash=NULL, claimed_at=NULL, lease_expires_at=NULL, "
                "updated_at=? WHERE id=? AND status NOT IN ('COMPLETED','CANCELLED')",
                (now, wi["id"]),
            )
            WorkItemService(self.db, self.config)._project_outbox(
                uow, wi["id"], status="CANCELLED", now=now, last_error_code="STALE_RESULT_BASE"
            )
        task = uow.query_one("SELECT * FROM tasks WHERE id=?", (req["task_id"],))
        EventWriter(uow).append(
            event_type="ResultRequestStale", workspace_id=task["workspace_id"], task_id=req["task_id"],
            payload={"result_request_id": req["id"], "reason_code": "STALE_RESULT_BASE"},
            actor_type="SYSTEM", actor_id=None, source_channel="system",
            aggregate_revision=int(task["revision"]), occurred_at=now,
        )

    def _task_setting(self, uow: UnitOfWork, task_id: str, key: str) -> Any:
        row = uow.query_one("SELECT value_json FROM task_settings WHERE task_id=? AND key=?", (task_id, key))
        if row is None:
            return None
        try:
            return json.loads(row["value_json"])
        except (TypeError, ValueError):
            return None

    def get_result_context(self, result_request_id: str, *, actor: Mapping[str, Any] | None = None) -> dict[str, Any]:
        uow = UnitOfWork(self.db)
        # stale detection / state transition in its own transaction first
        with uow.transaction():
            req = uow.query_one("SELECT * FROM result_requests WHERE id=?", (result_request_id,))
            if req is None:
                raise ResultError(f"result request not found: {result_request_id}")
            if req["status"] in ("WAITING_FOR_ANALYSIS",):
                raise ResultBarrierPendingError(
                    "result request is waiting for pending analyses to reach COMMITTED or CANCELLED",
                    details={"result_request_id": result_request_id},
                )
            if req["status"] == "CANCELLED":
                raise ResultError("result request was cancelled", details={"result_request_id": result_request_id})
            if req["status"] == "STALE":
                raise StaleResultBaseError(
                    "result base is stale; automatic rebase is forbidden",
                    details={"result_request_id": result_request_id},
                )
            if req["snapshot_id"] is None:
                raise ResultError("result snapshot is not available yet")
            task = uow.query_one("SELECT * FROM tasks WHERE id=?", (req["task_id"],))
            if task is None:
                raise TaskNotFoundError(req["task_id"])
            current_rev = int(task["graph_revision"] or 0)
            current_hash = graph_hash(uow, req["task_id"])
            if int(req["base_graph_revision"] or 0) != current_rev or req["base_graph_hash"] != current_hash:
                self._mark_stale(uow, req, current_rev=current_rev, current_hash=current_hash, now=now_iso())
                stale_marked = True
            else:
                stale_marked = False
        if stale_marked:
            raise StaleResultBaseError(
                "graph changed since result snapshot was fixed; automatic rebase is forbidden",
                details={"result_request_id": result_request_id,
                         "base_graph_revision": req["base_graph_revision"],
                         "current_graph_revision": current_rev},
            )
        req = uow.query_one("SELECT * FROM result_requests WHERE id=?", (result_request_id,))
        snapshot = uow.query_one("SELECT * FROM result_snapshots WHERE snapshot_id=?", (req["snapshot_id"],))
        if snapshot is None:
            raise ResultError("result snapshot not found")
        artifact = uow.query_one(
            "SELECT * FROM result_artifacts WHERE result_request_id=? ORDER BY version_no DESC, id DESC LIMIT 1",
            (result_request_id,),
        )
        snapshot_payload = _json_load(snapshot["payload_json"], {})
        snap_task = snapshot_payload.get("task") if isinstance(snapshot_payload, dict) else {}
        snap_answers = snapshot_payload.get("answers") if isinstance(snapshot_payload, dict) else []
        output_language = detect_output_language(
            (snap_task or {}).get("head_question") if isinstance(snap_task, dict) else "",
            [(a.get("raw_text") or "") for a in (snap_answers or []) if isinstance(a, dict)],
        )
        directive = language_directive(output_language)
        return {
            "schema_version": "1.0",
            "result_request": _request_view(req),
            "snapshot_id": req["snapshot_id"],
            "base_graph_revision": int(req["base_graph_revision"]),
            "base_graph_hash": req["base_graph_hash"],
            "base_task_revision": req["base_task_revision"],
            "base_counts": {
                "branches": req["base_branch_count"], "questions": req["base_question_count"],
                "answers": req["base_answer_count"], "analyses": req["base_analysis_count"],
            },
            "snapshot": snapshot_payload,
            "output_language": output_language,
            "language_directive": directive,
            "existing_artifact": _artifact_view(uow, artifact, include_claims=True) if artifact else None,
            "instructions": {
                "mode": "result",
                "must_not_rebase": True,
                "submit_with": "askme_commit_result",
                "required_content_sections": list(CONTENT_SECTIONS),
                "source_refs_must_be_within_snapshot": True,
                "output_language": output_language,
                "language_directive": directive,
            },
        }

    # ---------------------------------------------------------- commit result
    def commit_result(self, request: Mapping[str, Any], *, actor: Mapping[str, Any] | None = None) -> dict[str, Any]:
        tool_name = "askme_commit_result"
        idem_key = request["idempotency_key"]
        fingerprint = request_fingerprint(tool_name, request)
        act = self._actor(actor)
        uow = UnitOfWork(self.db)
        with uow.transaction():
            cached = uow.get_idempotent(tool_name, idem_key, fingerprint)
            if cached is not None:
                return cached
        result_request_id = request["result_request_id"]
        snapshot_id_req = request["snapshot_id"]
        base_rev_req = int(request["base_graph_revision"])
        base_hash_req = request["base_graph_hash"]
        content = _validate_content(request.get("content"))
        claims_in = request.get("claims") or []
        if not isinstance(claims_in, list):
            raise ValidationError("claims must be an array")
        extra_refs = request.get("source_refs") or []
        if not isinstance(extra_refs, list) or not all(isinstance(x, str) for x in extra_refs):
            raise ValidationError("source_refs must be an array of strings")

        # precheck stale so we can persist STALE even though the request then fails
        uow = UnitOfWork(self.db)
        req_pre = uow.query_one("SELECT * FROM result_requests WHERE id=?", (result_request_id,))
        if req_pre is None:
            raise ResultError(f"result request not found: {result_request_id}")
        task_pre = uow.query_one("SELECT * FROM tasks WHERE id=?", (req_pre["task_id"],))
        if task_pre is None:
            raise TaskNotFoundError(req_pre["task_id"])
        if task_pre["workspace_id"] != request.get("workspace_id") or (request.get("task_id") and request["task_id"] != req_pre["task_id"]):
            raise TaskNotFoundError(str(request.get("task_id")))
        if req_pre["status"] == "WAITING_FOR_ANALYSIS":
            raise ResultBarrierPendingError("result request is still waiting for analyses",
                                            details={"result_request_id": result_request_id})
        if req_pre["status"] == "STALE":
            raise StaleResultBaseError("result request is already stale", details={"result_request_id": result_request_id})
        if req_pre["status"] == "CANCELLED":
            raise ResultError("result request was cancelled", details={"result_request_id": result_request_id})
        cur_rev = int(task_pre["graph_revision"] or 0)
        cur_hash = graph_hash(uow, req_pre["task_id"])
        if (req_pre["status"] == "READY" or req_pre["snapshot_id"] is None or
                int(req_pre["base_graph_revision"] or 0) != cur_rev or
                req_pre["base_graph_hash"] != cur_hash or
                req_pre["snapshot_id"] != snapshot_id_req or
                int(req_pre["base_graph_revision"] or 0) != base_rev_req or
                req_pre["base_graph_hash"] != base_hash_req):
            if req_pre["status"] == "READY":
                # idempotent return of the already committed artifact for this request
                existing = uow.query_one(
                    "SELECT * FROM result_artifacts WHERE result_request_id=? ORDER BY version_no DESC, id DESC LIMIT 1",
                    (result_request_id,),
                )
                if existing is not None:
                    return {"result_artifact": _artifact_view(uow, existing, include_claims=True),
                            "result_request": _request_view(req_pre)}
            with uow.transaction():
                fresh = uow.query_one("SELECT * FROM result_requests WHERE id=?", (result_request_id,))
                if fresh is not None and fresh["status"] != "READY":
                    self._mark_stale(uow, fresh, current_rev=cur_rev, current_hash=cur_hash, now=now_iso())
            raise StaleResultBaseError(
                "result base or snapshot does not match current graph; automatic rebase is forbidden",
                details={"result_request_id": result_request_id, "base_graph_revision": base_rev_req,
                         "current_graph_revision": cur_rev},
            )

        with uow.transaction():
            # re-read inside transaction; CAS-like recheck
            req = uow.query_one("SELECT * FROM result_requests WHERE id=?", (result_request_id,))
            if req is None:
                raise ResultError(f"result request not found: {result_request_id}")
            if req["status"] == "READY":
                existing = uow.query_one(
                    "SELECT * FROM result_artifacts WHERE result_request_id=? ORDER BY version_no DESC, id DESC LIMIT 1",
                    (result_request_id,),
                )
                response = {"result_artifact": _artifact_view(uow, existing, include_claims=True),
                            "result_request": _request_view(req)}
                uow.put_idempotent(tool_name, idem_key, fingerprint, response,
                                   workspace_id=task_pre["workspace_id"], task_id=req["task_id"])
                return response
            if req["status"] not in ("QUEUED", "CLAIMED", "GENERATING"):
                raise StateTransitionError(f"result request status {req['status']} cannot accept artifact")
            task = uow.query_one("SELECT * FROM tasks WHERE id=?", (req["task_id"],))
            if task is None:
                raise TaskNotFoundError(req["task_id"])
            if int(task["revision"]) != int(request.get("expected_revision", task["revision"])):
                from ..errors import StaleRevisionError
                raise StaleRevisionError(int(request["expected_revision"]), int(task["revision"]))
            if (int(task["graph_revision"] or 0) != int(req["base_graph_revision"] or 0) or
                    graph_hash(uow, req["task_id"]) != req["base_graph_hash"] or
                    req["snapshot_id"] != snapshot_id_req or
                    int(req["base_graph_revision"] or 0) != base_rev_req or
                    req["base_graph_hash"] != base_hash_req):
                raise StaleResultBaseError(
                    "graph changed during commit; automatic rebase is forbidden",
                    details={"result_request_id": result_request_id},
                )
            snap = uow.query_one("SELECT * FROM result_snapshots WHERE snapshot_id=?", (req["snapshot_id"],))
            if snap is None:
                raise ResultError("result snapshot missing")
            payload = _json_load(snap["payload_json"], {})
            allowed_refs = {
                *(f"answer:{a['id']}" for a in payload.get("answers", [])),
                *(f"analysis:{a['id']}" for a in payload.get("analyses", [])),
                *(f"info_version:{n['info_node_version_id']}" for n in payload.get("info_nodes", [])),
            }
            now = now_iso()

            def validate_refs(refs: Any, field: str) -> list[str]:
                if not isinstance(refs, list) or not all(isinstance(x, str) for x in refs):
                    raise ValidationError(f"{field} must be an array of strings")
                out = []
                for ref in refs:
                    if ref.startswith("info_node:"):
                        raise StaleReferenceError("bare info_node refs are forbidden; use info_version:<id>",
                                                  details={"ref": ref})
                    if not SOURCE_REF_RE.match(ref):
                        raise StaleReferenceError("invalid source ref format", details={"ref": ref})
                    if ref not in allowed_refs:
                        raise StaleReferenceError("source ref is outside the immutable snapshot",
                                                  details={"ref": ref, "snapshot_id": req["snapshot_id"]})
                    out.append(ref)
                return out

            overall_refs = validate_refs(extra_refs, "source_refs")
            prepared_claims: list[dict[str, Any]] = []
            if claims_in:
                for idx, c in enumerate(claims_in):
                    if not isinstance(c, Mapping):
                        raise ValidationError(f"claims[{idx}] must be an object")
                    section = c.get("section")
                    if section not in SECTION_BY_ENUM:
                        raise ValidationError(f"claims[{idx}].section invalid: {section}")
                    text = c.get("claim_text")
                    if not isinstance(text, str) or not text.strip() or len(text) > 4000:
                        raise ValidationError(f"claims[{idx}].claim_text invalid")
                    kind = c.get("claim_kind")
                    if kind not in CLAIM_KINDS:
                        raise ValidationError(f"claims[{idx}].claim_kind invalid: {kind}")
                    refs = validate_refs(c.get("source_refs", []), f"claims[{idx}].source_refs")
                    prepared_claims.append({
                        "section": section, "claim_text": text, "claim_kind": kind,
                        "source_refs": refs, "confidence_label": c.get("confidence_label"),
                        "verification_label": c.get("verification_label"),
                    })
                    overall_refs.extend(r for r in refs if r not in overall_refs)
            else:
                # auto-generate a claim per content item with no invented refs
                if content["task_restatement"].strip():
                    prepared_claims.append({
                        "section": "TASK_RESTATEMENT", "claim_text": content["task_restatement"],
                        "claim_kind": "EVIDENCE", "source_refs": [], "confidence_label": None,
                        "verification_label": None,
                    })
                for key in ARRAY_SECTIONS:
                    for item in content[key]:
                        if item.strip():
                            prepared_claims.append({
                                "section": SECTION_ENUM[key], "claim_text": item,
                                "claim_kind": SECTION_CLAIM_KIND[key], "source_refs": [],
                                "confidence_label": None, "verification_label": None,
                            })
            version_no = int(uow.query_one(
                "SELECT COALESCE(MAX(version_no), 0) AS m FROM result_artifacts WHERE task_id=?",
                (req["task_id"],),
            )["m"]) + 1
            artifact_id = new_id("rart")
            md = request.get("content_markdown")
            if md is not None and (not isinstance(md, str) or len(md) > 200000):
                raise ValidationError("content_markdown must be a string <= 200000 chars")
            if not md:
                md = _content_markdown(
                    content,
                    task_mode=str(self._task_setting(uow, req["task_id"], "task.mode") or "handoff"),
                )
            # supersede old READY artifacts (retain them)
            uow.execute(
                "UPDATE result_artifacts SET status='SUPERSEDED', superseded_at=? "
                "WHERE task_id=? AND status='READY'",
                (now, req["task_id"]),
            )
            uow.execute(
                "INSERT INTO result_artifacts(id, task_id, result_request_id, snapshot_id, version_no, status, "
                "graph_revision, graph_hash, task_revision, content_json, content_markdown, source_refs_json, "
                "created_by_analysis_id, created_at) VALUES (?,?,?,?,?,'READY',?,?,?,?,?,?,NULL,?)",
                (artifact_id, req["task_id"], req["id"], req["snapshot_id"], version_no,
                 int(req["base_graph_revision"]), req["base_graph_hash"], int(req["base_task_revision"] or task["revision"]),
                 json.dumps(content, ensure_ascii=False, sort_keys=True), md,
                 json.dumps(overall_refs, ensure_ascii=False), now),
            )
            claim_views = []
            for c in prepared_claims:
                cid = new_id("rclaim")
                uow.execute(
                    "INSERT INTO result_claims(id, result_artifact_id, result_request_id, snapshot_id, section, "
                    "claim_text, claim_kind, source_refs_json, confidence_label, verification_label, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (cid, artifact_id, req["id"], req["snapshot_id"], c["section"], c["claim_text"],
                     c["claim_kind"], json.dumps(c["source_refs"], ensure_ascii=False),
                     c["confidence_label"], c["verification_label"], now),
                )
                claim_views.append({
                    "schema_version": "1.0", "result_claim_id": cid, "result_artifact_id": artifact_id,
                    "result_request_id": req["id"], "snapshot_id": req["snapshot_id"],
                    "section": c["section"], "claim_text": c["claim_text"], "claim_kind": c["claim_kind"],
                    "source_refs_json": c["source_refs"], "confidence_label": c["confidence_label"],
                    "verification_label": c["verification_label"], "created_at": now,
                })
            uow.execute(
                "UPDATE result_requests SET status='READY', completed_at=?, updated_at=?, error_code=NULL, "
                "error_message=NULL WHERE id=?",
                (now, now, req["id"]),
            )
            completed_wi = WorkItemService(self.db, self.config).complete_for_result(
                uow, result_request_id=req["id"], now=now
            )
            EventWriter(uow).append(
                event_type="ResultArtifactCreated", workspace_id=task["workspace_id"], task_id=req["task_id"],
                payload={"result_artifact_id": artifact_id, "result_request_id": req["id"],
                         "version_no": version_no, "snapshot_id": req["snapshot_id"]},
                actor_type=act["actor_type"], actor_id=act["actor_id"],
                source_channel=act["source_channel"], aggregate_revision=int(task["revision"]), occurred_at=now,
            )
            updated_req = uow.query_one("SELECT * FROM result_requests WHERE id=?", (req["id"],))
            updated_art = uow.query_one("SELECT * FROM result_artifacts WHERE id=?", (artifact_id,))
            artifact_view = _artifact_view(uow, updated_art, include_claims=True)
            response = {
                "result_artifact": artifact_view,
                "claims": claim_views,
                "result_request": _request_view(updated_req),
                "work_item": completed_wi,
            }
            uow.put_idempotent(tool_name, idem_key, fingerprint, response,
                               workspace_id=task["workspace_id"], task_id=req["task_id"])
        return response

    # ------------------------------------------------------- cancel / abandon
    def cancel_analysis(self, request: Mapping[str, Any], *, actor: Mapping[str, Any] | None = None) -> dict[str, Any]:
        tool_name = "askme_cancel_pending_analysis"
        idem_key = request.get("idempotency_key") or f"cancel-{new_id('cc')}"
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
            analysis_id = request.get("analysis_id")
            answer_id = request.get("answer_id")
            if analysis_id:
                analysis = uow.query_one("SELECT * FROM analyses WHERE id=? AND task_id=?", (analysis_id, task_id))
            elif answer_id:
                analysis = uow.query_one("SELECT * FROM analyses WHERE answer_id=? AND task_id=?", (answer_id, task_id))
            else:
                raise ValidationError("analysis_id or answer_id is required")
            if analysis is None:
                raise ResultError("analysis not found for cancellation")
            if analysis["status"] == "COMMITTED":
                raise StateTransitionError("committed analysis cannot be cancelled",
                                           details={"analysis_id": analysis["id"]})
            now = now_iso()
            reason = str(request.get("reason_code") or "USER_CANCELLED")
            if analysis["status"] != "CANCELLED":
                uow.execute(
                    "UPDATE analyses SET status='CANCELLED', cancelled_at=?, last_error_json=? WHERE id=?",
                    (now, json.dumps({"code": "CANCELLED", "reason_code": reason}, ensure_ascii=False),
                     analysis["id"]),
                )
                uow.execute(
                    "UPDATE answers SET analysis_status='ANALYSIS_FAILED' WHERE id=?", (analysis["answer_id"],)
                )
                wi = uow.query_one(
                    "SELECT * FROM work_items WHERE kind='ANALYSIS' AND analysis_id=?", (analysis["id"],)
                )
                if wi is not None and wi["status"] not in ("COMPLETED", "CANCELLED"):
                    uow.execute(
                        "UPDATE work_items SET status='CANCELLED', attention_reason=NULL, "
                        "last_error_code='ANALYSIS_CANCELLED', last_error_message=?, claimed_by_binding_id=NULL, "
                        "claim_token_hash=NULL, claimed_at=NULL, lease_expires_at=NULL, completed_at=?, updated_at=? "
                        "WHERE id=? AND status NOT IN ('COMPLETED','CANCELLED')",
                        (reason[:500], now, now, wi["id"]),
                    )
                    WorkItemService(self.db, self.config)._project_outbox(
                        uow, wi["id"], status="CANCELLED", now=now, last_error_code="ANALYSIS_CANCELLED"
                    )
            projection = refresh_task_projection(uow, task_id)
            new_rev = uow.update_task(
                task_id, expected_revision=int(task["revision"]),
                fields={
                    "pending_answer_id": projection["pending_answer_id"],
                    "pending_analysis_id": projection["pending_analysis_id"],
                    "current_question_id": projection["current_question_id"],
                    "updated_at": now,
                },
            )
            unlocked = self.resolve_barriers_for_analysis(uow, task_id, analysis["id"], "CANCELLED", now)
            EventWriter(uow).append(
                event_type="AnalysisCancelled", workspace_id=workspace_id, task_id=task_id,
                payload={"analysis_id": analysis["id"], "answer_id": analysis["answer_id"], "reason_code": reason},
                actor_type=act["actor_type"], actor_id=act["actor_id"],
                source_channel=act["source_channel"], aggregate_revision=new_rev, occurred_at=now,
            )
            CheckpointWriter(uow).write(task_id, trigger="MANUAL")
            updated = uow.query_one("SELECT * FROM analyses WHERE id=?", (analysis["id"],))
            response = {
                "analysis": analysis_summary(uow, updated["id"]),
                "turn": get_turn(uow, task_id),
            }
            uow.put_idempotent(tool_name, idem_key, fingerprint, response, workspace_id=workspace_id, task_id=task_id)
        return response
