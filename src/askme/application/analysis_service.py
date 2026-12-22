"""AnalysisDelta validation pipeline and atomic commit (Phase 1)."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from difflib import SequenceMatcher
from datetime import timedelta
from typing import Any, Mapping

import jsonschema

from ..config import Config, PROJECT_ROOT
from ..domain.enums import ActivationState, OriginType
from ..domain.events import EventWriter
from ..domain.provenance import clamp_activation, derive_info_node_provenance
from ..domain.refs import parse_ref, resolve_refs, validate_refs
logger = logging.getLogger(__name__)

from ..errors import (
    AnalysisDomainError,
    AnalysisPendingError,
    AnalysisValidationError,
    AskMeError,
    EvidenceNotAvailableError,
    LegacyReadOnlyError,
    ReferenceResolutionError,
    StaleBranchRevisionError,
    StaleQuestionRevisionError,
    StaleReferenceError,
    StateTransitionError,
    StaleRevisionError,
    TaskNotFoundError,
    ValidationError,
    WorkItemCancelledError,
)
from ..ids import new_id
from ..timeutil import now_iso, utcnow
from .recovery import CheckpointWriter
from .revisions import bump_branch_revision, bump_graph_revision, bump_question_revision, ensure_task_root_branch
from .branches_service import activate_next_queued_in_branch, refresh_task_projection, sync_task_compat_mode_committed
from .tasks_service import (
    TaskService,
    _json_load,
    analysis_summary,
    candidate_set_view,
    get_turn,
    load_task_settings,
)
from .tx import UnitOfWork, request_fingerprint
from .work_items_service import WorkItemService


def _utc_plus_days(days: int) -> str | None:
    if days <= 0:
        return None
    dt = utcnow() + timedelta(days=days)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _normalize(text: str) -> str:
    return " ".join(str(text).split()).casefold()


QUESTION_RELATION_LABELS = {
    "REFINES": "细化",
    "DEPENDS_ON": "前置",
    "CONTRADICTS": "矛盾",
    "PARALLEL": "并列",
    "DUPLICATES": "重复",
}
MAX_QUESTION_RELATIONS_PER_ANALYSIS = 4
MAX_QUESTION_RELATIONS_PER_TASK = 60


def _validate_delta_schema(delta: Any) -> None:
    schema = json.loads(
        (PROJECT_ROOT / "schemas" / "analysis-delta.v1.1.schema.json").read_text(encoding="utf-8")
    )
    try:
        jsonschema.validate(delta, schema)
    except jsonschema.ValidationError as exc:
        path = "$" + "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in list(exc.absolute_path)[:5])
        raise AnalysisValidationError(exc.message[:500], error_path=path) from exc




def _question_dedupe_key(text: str) -> str:
    """Compact question intent for duplicate detection (drop examples and filler words)."""
    raw = str(text or "")
    raw = re.split(r"比如|例如|——|：|:", raw)[0].lower()
    raw = re.sub(r"[\s，。？！、；：,.?!;:（）()“”\"'\-—…]", "", raw)
    for word in (
        "你现在", "你觉得", "你打算", "你自己", "有没有", "是不是", "怎么", "哪些",
        "哪个", "什么", "大概", "一下", "这边", "那边", "看到", "比较", "心里",
        "现在", "还是",
    ):
        raw = raw.replace(word, "")
    return raw


def _question_similarity(a: str, b: str) -> float:
    ka, kb = _question_dedupe_key(a), _question_dedupe_key(b)
    if not ka or not kb:
        return 0.0
    if ka == kb or (len(ka) >= 6 and (ka in kb or kb in ka)):
        return 1.0
    ratio = SequenceMatcher(None, ka, kb).ratio()
    ga = {ka[i:i + 2] for i in range(len(ka) - 1)}
    gb = {kb[i:i + 2] for i in range(len(kb) - 1)}
    jaccard = len(ga & gb) / max(1, len(ga | gb))
    return max(ratio, jaccard)


class AnalysisService:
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
            "host_name": actor.get("host_name"),
            "host_version": actor.get("host_version"),
        }

    def _record_failure(
        self,
        *,
        workspace_id: str,
        task_id: str,
        analysis_id: str | None,
        code: str,
        message: str,
        path: str | None,
        idempotency_key: str,
        actor: Mapping[str, Any],
    ) -> None:
        if analysis_id is None:
            return
        uow = UnitOfWork(self.db)
        with uow.transaction():
            analysis = uow.query_one("SELECT * FROM analyses WHERE id=? AND task_id=?", (analysis_id, task_id))
            task = uow.get_task(task_id)
            if analysis is None or task is None:
                return
            if analysis["status"] == "COMMITTED":
                return
            attempt_no = int(analysis["attempt_count"]) + 1
            now = now_iso()
            err = {"code": code[:64], "message": message[:500]}
            if path:
                err["path"] = path[:256]
            uow.execute(
                "UPDATE analyses SET status='FAILED', attempt_count=?, last_error_json=? WHERE id=?",
                (attempt_no, json.dumps(err, ensure_ascii=False), analysis_id),
            )
            uow.execute(
                "UPDATE answers SET analysis_status='ANALYSIS_FAILED' WHERE id=?", (analysis["answer_id"],)
            )
            uow.execute(
                "INSERT INTO analysis_attempts(id, analysis_id, attempt_no, outcome, error_code, error_path, "
                "error_message, idempotency_key, received_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    new_id("aatt"), analysis_id, attempt_no, "REJECTED", code[:64],
                    (path[:256] if path else None), message[:500], idempotency_key, now,
                ),
            )
            EventWriter(uow).append(
                event_type="AnalysisAttemptRejected", workspace_id=workspace_id, task_id=task_id,
                payload={
                    "analysis_id": analysis_id, "answer_id": analysis["answer_id"],
                    "attempt_no": attempt_no, "error_code": code[:64],
                },
                actor_type=actor["actor_type"], actor_id=actor["actor_id"],
                source_channel=actor["source_channel"], aggregate_revision=int(task["revision"]),
                occurred_at=now,
            )
            CheckpointWriter(uow).write(task_id, trigger="MANUAL")

    def commit_analysis(self, request: Mapping[str, Any], *, actor: Mapping[str, Any] | None = None) -> dict[str, Any]:
        tool_name = "askme_commit_analysis"
        idem_key = request["idempotency_key"]
        fingerprint = request_fingerprint(tool_name, request)
        act = self._actor(actor)
        uow = UnitOfWork(self.db)

        # 1) idempotent replay first
        with uow.transaction():
            cached = uow.get_idempotent(tool_name, idem_key, fingerprint)
            if cached is not None:
                return cached
        sync_task_compat_mode_committed(self.db, self.config, request["task_id"])

        workspace_id = request["workspace_id"]
        task_id = request["task_id"]
        task = uow.get_task(task_id)
        if task is None or task["workspace_id"] != workspace_id or task["deleted_at"] is not None:
            raise TaskNotFoundError(f"task not found: {task_id}")
        if task["compat_mode"] == "LEGACY_READ_ONLY":
            raise LegacyReadOnlyError(
                "task is read-only because multi-branch mode was disabled while multiple "
                "branches/ACTIVE questions existed; re-enable multi-branch and reconcile first",
                details={"task_id": task_id, "compat_mode": "LEGACY_READ_ONLY"},
            )
        delta = request.get("delta")
        answer_id_hint = delta.get("answer_id") if isinstance(delta, Mapping) else None
        analysis_row = None
        if isinstance(answer_id_hint, str):
            analysis_row = uow.query_one(
                "SELECT * FROM analyses WHERE task_id=? AND answer_id=?", (task_id, answer_id_hint)
            )
        elif task["pending_analysis_id"]:
            analysis_row = uow.query_one("SELECT * FROM analyses WHERE id=?", (task["pending_analysis_id"],))
        if analysis_row is None:
            raise StateTransitionError("no pending analysis for this task / answer")
        analysis_id = analysis_row["id"]
        if analysis_row["status"] == "COMMITTED":
            raise StateTransitionError("analysis already committed", details={"analysis_id": analysis_id})
        if analysis_row["status"] == "CANCELLED":
            raise WorkItemCancelledError(
                "analysis was cancelled; late commit is rejected",
                details={"analysis_id": analysis_id},
            )

        def fail(code: str, message: str, path: str | None = None, exc: Exception | None = None):
            self._record_failure(
                workspace_id=workspace_id, task_id=task_id, analysis_id=analysis_id,
                code=code, message=message, path=path, idempotency_key=idem_key, actor=act,
            )
            if exc is not None:
                raise exc
            if code == "STALE_REVISION":
                raise StaleRevisionError(int(request.get("expected_revision", -1)), int(task["revision"]))
            if code == "EVIDENCE_NOT_AVAILABLE":
                raise EvidenceNotAvailableError(message, error_path=path or "evidence_refs")
            if code == "REFERENCE_RESOLUTION_FAILED":
                raise ReferenceResolutionError(message, error_path=path or "source_refs")
            if code == "ANALYSIS_SCHEMA_INVALID":
                raise AnalysisValidationError(message, error_path=path or "$")
            raise AnalysisDomainError(message, details={"path": path} if path else {})

        # 2) schema validation
        try:
            _validate_delta_schema(delta)
        except AnalysisValidationError as exc:
            fail("ANALYSIS_SCHEMA_INVALID", exc.message, exc.details.get("path"), exc)

        # 3) identity / revision / evidence prechecks
        expected = int(request.get("expected_revision", -1))
        if delta.get("task_id") != task_id or delta.get("answer_id") != analysis_row["answer_id"]:
            fail("ANALYSIS_DOMAIN_INVALID", "delta task_id/answer_id does not match the target analysis")
        if int(delta.get("based_on_task_revision", -1)) != expected or expected != int(task["revision"]):
            fail("STALE_REVISION", "revision does not match current task revision")
        if delta.get("evidence_refs"):
            fail("EVIDENCE_NOT_AVAILABLE", "evidence_refs must be empty in Phase 1", "evidence_refs")

        # 3b) Work Item and Branch/Question CAS prechecks (B4, additive)
        answer_pre = uow.query_one("SELECT * FROM answers WHERE id=?", (analysis_row["answer_id"],))
        if answer_pre is None:
            fail("ANALYSIS_DOMAIN_INVALID", "pending answer not found")
        question_pre = uow.query_one("SELECT * FROM question_nodes WHERE id=?", (answer_pre["question_id"],))
        if question_pre is None:
            fail("ANALYSIS_DOMAIN_INVALID", "question for answer not found")
        branch_pre = ensure_task_root_branch(uow, task)
        if question_pre["branch_id"]:
            qb = uow.query_one(
                "SELECT * FROM interview_branches WHERE id=? AND task_id=?",
                (question_pre["branch_id"], task_id),
            )
            if qb is not None:
                branch_pre = qb
        wi_pre = uow.query_one(
            "SELECT * FROM work_items WHERE kind='ANALYSIS' AND analysis_id=?", (analysis_id,)
        )
        if wi_pre is not None and wi_pre["status"] == "CANCELLED":
            exc = WorkItemCancelledError(
                "work item was cancelled; late analysis commit is rejected",
                details={"work_item_id": wi_pre["id"], "analysis_id": analysis_id},
            )
            fail(exc.code, exc.message, exc=exc)
        if delta.get("work_item_id") and wi_pre is not None and delta["work_item_id"] != wi_pre["id"]:
            fail("ANALYSIS_DOMAIN_INVALID", "delta work_item_id does not match the analysis work item")
        if delta.get("based_on_branch_revision") is not None:
            exp_b = int(delta["based_on_branch_revision"])
            act_b = int(branch_pre["revision"])
            if exp_b != act_b:
                exc = StaleBranchRevisionError(exp_b, act_b)
                fail(exc.code, exc.message, exc=exc)
        if delta.get("based_on_question_revision") is not None:
            exp_q = int(delta["based_on_question_revision"])
            act_q = int(question_pre["revision"] or 1)
            if exp_q != act_q:
                exc = StaleQuestionRevisionError(exp_q, act_q)
                fail(exc.code, exc.message, exc=exc)

        # 4) main atomic transaction
        try:
            with uow.transaction():
                task = uow.get_task(task_id)
                if task is None:
                    raise TaskNotFoundError(task_id)
                if int(task["revision"]) != expected:
                    raise StaleRevisionError(expected, int(task["revision"]))
                if task["status"] in ("PAUSED", "ARCHIVED", "COMPLETED"):
                    raise StateTransitionError(f"task status {task['status']} cannot commit analysis")
                analysis = uow.query_one("SELECT * FROM analyses WHERE id=?", (analysis_id,))
                if analysis is None:
                    raise AnalysisPendingError("analysis not found")
                if analysis["status"] == "COMMITTED":
                    raise AnalysisPendingError("analysis already committed")
                if analysis["status"] == "CANCELLED":
                    raise WorkItemCancelledError(
                        "analysis was cancelled; late commit is rejected",
                        details={"analysis_id": analysis_id},
                    )
                answer = uow.query_one("SELECT * FROM answers WHERE id=?", (analysis["answer_id"],))
                if answer is None:
                    raise AnalysisDomainError("answer for analysis not found")
                question_row = uow.query_one("SELECT * FROM question_nodes WHERE id=?", (answer["question_id"],))
                if question_row is None:
                    raise AnalysisDomainError("question for answer not found")
                branch_row = ensure_task_root_branch(uow, task)
                if question_row["branch_id"]:
                    qb = uow.query_one(
                        "SELECT * FROM interview_branches WHERE id=? AND task_id=?",
                        (question_row["branch_id"], task_id),
                    )
                    if qb is not None:
                        branch_row = qb
                wi_row = uow.query_one(
                    "SELECT * FROM work_items WHERE kind='ANALYSIS' AND analysis_id=?", (analysis_id,)
                )
                if wi_row is not None and wi_row["status"] == "CANCELLED":
                    raise WorkItemCancelledError(
                        "work item was cancelled; late analysis commit is rejected",
                        details={"work_item_id": wi_row["id"], "analysis_id": analysis_id},
                    )
                if delta.get("work_item_id") and wi_row is not None and delta["work_item_id"] != wi_row["id"]:
                    raise AnalysisDomainError("delta work_item_id does not match the analysis work item")
                base_branch_revision = int(branch_row["revision"])
                base_question_revision = int(question_row["revision"] or 1)
                if delta.get("based_on_branch_revision") is not None and int(delta["based_on_branch_revision"]) != base_branch_revision:
                    raise StaleBranchRevisionError(int(delta["based_on_branch_revision"]), base_branch_revision)
                if delta.get("based_on_question_revision") is not None and int(delta["based_on_question_revision"]) != base_question_revision:
                    raise StaleQuestionRevisionError(int(delta["based_on_question_revision"]), base_question_revision)
                settings = load_task_settings(uow, task_id)

                answers_map: dict[str, dict[str, Any]] = {}
                for a in uow.query("SELECT * FROM answers WHERE task_id=?", (task_id,)):
                    answers_map[a["id"]] = dict(a)
                questions_map = {
                    r["id"]: r["id"] for r in uow.query("SELECT id FROM question_nodes WHERE task_id=?", (task_id,))
                }
                conflicts_map = {
                    r["id"]: r["id"] for r in uow.query("SELECT id FROM conflicts WHERE task_id=?", (task_id,))
                }

                # accessible info nodes/versions: task-origin nodes + nodes referenced by this task
                ref_node_ids = {
                    r["info_node_id"]
                    for r in uow.query("SELECT info_node_id FROM task_info_references WHERE task_id=?", (task_id,))
                }
                accessible_nodes: dict[str, dict[str, Any]] = {}
                accessible_versions: dict[str, dict[str, Any]] = {}
                for n in uow.query(
                    "SELECT * FROM info_nodes WHERE workspace_id=? AND deleted_at IS NULL", (workspace_id,)
                ):
                    if n["origin_task_id"] == task_id or n["id"] in ref_node_ids:
                        accessible_nodes[n["id"]] = dict(n)
                if accessible_nodes:
                    placeholders = ",".join("?" for _ in accessible_nodes)
                    for v in uow.query(
                        f"SELECT * FROM info_node_versions WHERE info_node_id IN ({placeholders})",
                        list(accessible_nodes.keys()),
                    ):
                        accessible_versions[v["id"]] = dict(v)

                proposals = list(delta["info_node_proposals"])
                qrels_raw = list(delta.get("question_relations") or [])
                proposal_by_id: dict[str, dict[str, Any]] = {}
                for p in proposals:
                    if p["proposal_id"] in proposal_by_id:
                        raise AnalysisDomainError(f"duplicate proposal_id: {p['proposal_id']}")
                    proposal_by_id[p["proposal_id"]] = p

                # preallocate IDs and compute version numbers
                proposal_alloc: dict[str, dict[str, Any]] = {}
                target_max: dict[str, int] = {}
                for node_id in accessible_nodes:
                    row = uow.query_one(
                        "SELECT COALESCE(MAX(version_no), 0) AS m FROM info_node_versions WHERE info_node_id=?",
                        (node_id,),
                    )
                    target_max[node_id] = int(row["m"])
                for p in proposals:
                    pid = p["proposal_id"]
                    target = p.get("target_info_node_id")
                    if target:
                        if target not in accessible_nodes:
                            raise ReferenceResolutionError(
                                f"target_info_node_id not accessible in task: {target}",
                                error_path="info_node_proposals",
                            )
                        node = accessible_nodes[target]
                        version_no = target_max.get(target, 0) + 1
                        target_max[target] = version_no
                        scope = node["scope"]
                        node_id = target
                        created = False
                        new_sens = p["sensitivity"]
                        rank = {"NORMAL": 0, "SENSITIVE": 1, "HIGHLY_SENSITIVE": 2}
                        if rank[new_sens] < rank[node["sensitivity"]]:
                            raise AnalysisDomainError("info node sensitivity cannot be lowered")
                    else:
                        node_id = new_id("node")
                        version_no = 1
                        scope = "TASK_LOCAL"
                        created = True
                    version_id = new_id("nver")
                    # compute provenance (needs answer map)
                    origin, content_form = derive_info_node_provenance(
                        content=p["content"], source_refs=p["source_refs"], kind=p["kind"],
                        answers=answers_map, panel_author=(act["actor_type"] == "PANEL_USER"),
                    )
                    act_state, act_reason = clamp_activation(
                        proposal_activation=p["task_activation_proposal"],
                        kind=p["kind"], sensitivity=p["sensitivity"],
                        verification=p.get("verification", "UNVERIFIED"),
                        origin_type=origin.value, content_form=content_form.value,
                        source_refs=p["source_refs"],
                        activation_policy=self.config.effective("product.info_node.activation_policy", settings),
                        type_policy=self.config.get("product.info_node.type_policy"),
                    )
                    entry = {
                        "proposal_id": pid, "node_id": node_id, "version_id": version_id,
                        "version_no": version_no, "scope": scope, "created": created,
                        "origin_type": origin.value, "content_form": content_form.value,
                        "activation_state": (act_state.value if act_state is not None else "DISABLED"),
                        "activation_reason": act_reason,
                    }
                    proposal_alloc[pid] = entry
                    # make the new version visible to ref resolution
                    accessible_versions[version_id] = {
                        "id": version_id, "info_node_id": node_id, "version_no": version_no,
                        "content": p["content"], "origin_type": origin.value, "content_form": content_form.value,
                    }

                def resolve_source_refs(refs: list[str], *, field: str) -> list[str]:
                    validate_refs(refs)
                    try:
                        resolve_refs(
                            refs, task_id=task_id, proposals=proposal_by_id, answers=answers_map,
                            info_versions=accessible_versions, questions=questions_map, conflicts=conflicts_map,
                            allow_external_evidence=False,
                        )
                    except StaleReferenceError:
                        raise
                    except EvidenceNotAvailableError:
                        raise EvidenceNotAvailableError("evidence refs are not available in Phase 1", error_path=field)
                    except ReferenceResolutionError as exc:
                        raise ReferenceResolutionError(str(exc), error_path=field) from exc
                    out = []
                    allocated_version_ids = {a["version_id"] for a in proposal_alloc.values()}
                    for ref in refs:
                        parsed = parse_ref(ref)
                        if parsed.kind == "proposal":
                            out.append(f"info_version:{proposal_alloc[parsed.value]['version_id']}")
                        elif parsed.kind == "info_node":
                            # B4: source refs must be version-pinned; never silently
                            # resolve a bare node ref to its current/new version.
                            raise ReferenceResolutionError(
                                f"info_node source_refs must be version-pinned (use info_version): {ref}",
                                error_path=field,
                            )
                        elif parsed.kind == "info_version":
                            v = accessible_versions.get(parsed.value)
                            if v is None:
                                raise ReferenceResolutionError(
                                    f"info_version not accessible: {ref}", error_path=field
                                )
                            node = accessible_nodes.get(v.get("info_node_id", ""))
                            if (
                                node is not None
                                and node.get("current_version_id") is not None
                                and node["current_version_id"] != parsed.value
                                and parsed.value not in allocated_version_ids
                            ):
                                raise StaleReferenceError(
                                    f"info_version was superseded: {ref}",
                                    details={"ref": ref, "current_version_id": node["current_version_id"]},
                                )
                            out.append(ref)
                        else:
                            out.append(ref)
                    return out

                def resolve_endpoint(ref: str, *, field: str) -> tuple[str, str]:
                    parsed = parse_ref(ref)
                    if parsed.kind == "proposal":
                        entry = proposal_alloc.get(parsed.value)
                        if entry is None:
                            raise ReferenceResolutionError(f"unknown proposal ref: {ref}", error_path=field)
                        return "INFO_NODE_VERSION", entry["version_id"]
                    if parsed.kind == "info_version":
                        if parsed.value not in accessible_versions:
                            raise ReferenceResolutionError(f"info_version not accessible: {ref}", error_path=field)
                        return "INFO_NODE_VERSION", parsed.value
                    if parsed.kind == "info_node":
                        node = accessible_nodes.get(parsed.value)
                        if node is not None and node["current_version_id"]:
                            return "INFO_NODE_VERSION", node["current_version_id"]
                        hit = next((a for a in proposal_alloc.values() if a["node_id"] == parsed.value), None)
                        if hit is not None:
                            return "INFO_NODE_VERSION", hit["version_id"]
                        raise ReferenceResolutionError(f"info_node not accessible: {ref}", error_path=field)
                    if parsed.kind == "answer":
                        if parsed.value not in answers_map:
                            raise ReferenceResolutionError(f"answer not found: {ref}", error_path=field)
                        return "ANSWER", parsed.value
                    if parsed.kind == "evidence":
                        raise EvidenceNotAvailableError("evidence is not available in Phase 1", error_path=field)
                    raise ReferenceResolutionError(f"unsupported endpoint ref: {ref}", error_path=field)

                # Non-substantive answer rule:
                # - SKIP: user opted out; no info nodes/relations/conflicts.
                # - UNSURE / DONT_UNDERSTAND: knowledge-boundary signal; record at most one
                #   UNKNOWN knowledge-gap node (traceable to this answer), no relations/conflicts.
                # - other empty text: no info nodes.
                empty_answer = (
                    answer["exit_kind"] == "SKIP" or answer["content_quality"] != "SUBSTANTIVE"
                )
                if empty_answer:
                    exit_kind = answer["exit_kind"]
                    if delta["relations"] or delta["conflict_proposals"] or qrels_raw:
                        raise AnalysisDomainError("non-substantive answer must not create relations or conflicts")
                    if exit_kind != "UNSURE":
                        # SKIP: opt out; DONT_UNDERSTAND: question needs clarification, not a knowledge gap;
                        # other empty text: nothing meaningful to store as an info node.
                        if proposals:
                            raise AnalysisDomainError("skip/dont_understand/empty answer must not create info nodes")
                    else:
                        if len(proposals) > 1 or any(p.get("kind") != "UNKNOWN" for p in proposals):
                            raise AnalysisDomainError(
                                "unsure answer may create at most one UNKNOWN knowledge-gap info node"
                            )
                        for p in proposals:
                            if not str(p.get("content") or "").strip():
                                raise AnalysisDomainError("UNKNOWN knowledge-gap content must not be empty")
                            if f"answer:{answer['id']}" not in list(p.get("source_refs") or []):
                                raise AnalysisDomainError(
                                    "UNKNOWN knowledge-gap source_refs must include the current answer"
                                )
                else:
                    # Every substantive answer must carry exactly one concise
                    # one-sentence DERIVED_SUMMARY InfoNode as its primary summary.
                    summaries = [p for p in proposals if p.get("kind") == "DERIVED_SUMMARY"]
                    if len(summaries) != 1:
                        raise AnalysisDomainError(
                            "substantive answer requires exactly one DERIVED_SUMMARY info node (一句话总结)"
                        )
                    summary = summaries[0]
                    summary_text = str(summary.get("content") or "").strip()
                    if not summary_text:
                        raise AnalysisDomainError("DERIVED_SUMMARY content must not be empty")
                    if len(summary_text) > 120:
                        raise AnalysisDomainError("DERIVED_SUMMARY content must be at most 120 characters")
                    if re.search(r"[\r\n]", summary_text):
                        raise AnalysisDomainError("DERIVED_SUMMARY content must be a single line")
                    terminators = re.findall(r"[。！？!?]", summary_text)
                    if len(terminators) > 1 or (terminators and not re.search(r"[。！？!?]$", summary_text)):
                        raise AnalysisDomainError(
                            "DERIVED_SUMMARY content must be one sentence (一句话)"
                        )
                    if f"answer:{answer['id']}" not in list(summary.get("source_refs") or []):
                        raise AnalysisDomainError(
                            "DERIVED_SUMMARY source_refs must include the current answer"
                        )

                # validate proposals refs
                for p in proposals:
                    resolve_source_refs(list(p["source_refs"]), field="info_node_proposals.source_refs")

                # candidate set domain validation (brainstorm: per-answer; deliberation: batch-end only)
                interview_mode = settings.get("interview.mode") or "brainstorm"
                cs_doc = delta["candidate_set"]
                cs_mode = cs_doc.get("generation_mode", "brainstorm")
                if interview_mode == "deliberation":
                    if cs_mode not in ("brainstorm", "deliberation"):
                        raise AnalysisDomainError(f"generation_mode {cs_mode} is not supported")
                elif cs_mode != "brainstorm":
                    raise AnalysisDomainError(f"generation_mode {cs_mode} is not available in brainstorm mode")
                cands = list(cs_doc["candidates"])
                suppress_candidates = False
                if interview_mode == "deliberation":
                    # Deliberation batches are the questions created from the same candidate set.
                    # A question's status flips to ANSWERED at submit time, so checking only
                    # ACTIVE/QUEUED questions lets the first analysis of a rapidly answered batch
                    # see zero open questions and generate the next batch too early. Also count
                    # answers in this batch whose analysis is still pending.
                    pending_other = uow.query_one(
                        "SELECT COUNT(*) AS c FROM question_nodes q "
                        "LEFT JOIN answers a ON a.id = q.latest_answer_id "
                        "WHERE q.task_id=? AND q.id!=? "
                        "AND COALESCE(q.candidate_set_id,'') = COALESCE(?, '') "
                        "AND (q.status IN ('ACTIVE','QUEUED') OR COALESCE(a.analysis_status,'') = 'ANALYSIS_PENDING')",
                        (task_id, question_pre["id"], question_pre["candidate_set_id"]),
                    )
                    if int(pending_other["c"]) > 0:
                        # Deliberation aggregates the whole batch: individual answer analyses
                        # do not fan out new candidates while the batch is unfinished.
                        if cands:
                            suppress_candidates = True
                        cands = []
                    else:
                        delib_min = int(self.config.get("product.candidates.deliberation_min"))
                        delib_max = int(self.config.get("product.candidates.deliberation_max"))
                        if cands and not (delib_min <= len(cands) <= delib_max):
                            raise AnalysisDomainError(
                                f"deliberation candidate count must be between {delib_min} and {delib_max}"
                            )
                else:
                    min_c = int(self.config.get("product.candidates.brainstorm_min"))
                    max_c = int(self.config.get("product.candidates.brainstorm_max"))
                    if not (min_c <= len(cands) <= max_c):
                        raise AnalysisDomainError(f"candidate count must be between {min_c} and {max_c}")
                if (settings.get("task.mode") or "handoff") == "coach" and len(cands) > 2:
                    raise AnalysisDomainError("coach mode allows at most 2 next questions (one adaptive step at a time)")
                stored_generation_mode = "deliberation" if interview_mode == "deliberation" else "brainstorm"
                seen_text: set[str] = set()
                existing_questions = list(uow.query(
                    "SELECT id, text FROM question_nodes WHERE task_id=? "
                    "UNION SELECT id, text FROM question_candidates WHERE task_id=? "
                    "AND status IN ('PROPOSED','SELECTED')",
                    (task_id, task_id),
                ))
                canonical_cand_refs: list[list[str]] = []
                for idx, c in enumerate(cands):
                    norm = _normalize(c["text"])
                    if norm in seen_text:
                        raise AnalysisDomainError("duplicate candidate question text")
                    seen_text.add(norm)
                    # Hard gate: never regenerate a question that already exists in the task
                    # (asked, still open, or already proposed in another candidate set).
                    for er in existing_questions:
                        if _question_similarity(c["text"], er["text"]) >= 0.68:
                            raise AnalysisDomainError(
                                f"candidate_set.candidates[{idx}] duplicates an existing question: {er['text'][:90]}; "
                                "请换一个真正不同的角度，禁止换词重复已有问题"
                            )
                    opts = c.get("options")
                    import os as _os
                    if _os.environ.get("ASKME_RELAX_OPTIONS_VALIDATION") == "1" and not opts:
                        canonical_cand_refs.append(resolve_source_refs(list(c["source_refs"]), field="candidate_set.source_refs"))
                        continue
                    if not isinstance(opts, list) or not (2 <= len(opts) <= 5):
                        raise AnalysisDomainError(
                            f"candidate_set.candidates[{idx}].options: 每个后续问题必须提供 2–5 个推荐回答选项"
                        )
                    for j, opt in enumerate(opts):
                        if not isinstance(opt, str) or not opt.strip():
                            raise AnalysisDomainError(
                                f"candidate_set.candidates[{idx}].options[{j}]: 推荐回答选项必须是非空字符串"
                            )
                    canonical_cand_refs.append(resolve_source_refs(list(c["source_refs"]), field="candidate_set.source_refs"))

                # validate relations / conflicts / premises / coverage
                rel_prepared: list[dict[str, Any]] = []
                for rel in delta["relations"]:
                    ft, fid = resolve_endpoint(rel["from_ref"], field="relations.from_ref")
                    tt, tid = resolve_endpoint(rel["to_ref"], field="relations.to_ref")
                    rel_prepared.append({
                        "from_type": ft, "from_id": fid, "to_type": tt, "to_id": tid,
                        "relation": rel["relation"], "support_level": rel.get("support_level"),
                        "rationale": rel.get("rationale"),
                    })
                # optional semantic relations between question nodes (bounded; fixed short labels)
                qrel_prepared: list[dict[str, Any]] = []
                seen_qrel_pairs: set[tuple[str, str]] = set()
                existing_qrel_count = int(uow.query_one(
                    "SELECT COUNT(*) AS c FROM question_relations WHERE task_id=?", (task_id,)
                )["c"])
                for qr in qrels_raw:
                    if len(qrel_prepared) >= MAX_QUESTION_RELATIONS_PER_ANALYSIS:
                        break
                    if existing_qrel_count + len(qrel_prepared) >= MAX_QUESTION_RELATIONS_PER_TASK:
                        break
                    from_p = parse_ref(qr["from_ref"])
                    to_p = parse_ref(qr["to_ref"])
                    if from_p.kind != "question" or to_p.kind != "question":
                        raise ReferenceResolutionError(
                            "question_relations only allow question:<id> refs",
                            error_path="question_relations",
                        )
                    fqid, tqid = from_p.value, to_p.value
                    if fqid not in questions_map or tqid not in questions_map:
                        raise ReferenceResolutionError(
                            f"question relation endpoint not found in task: {qr['from_ref']} -> {qr['to_ref']}",
                            error_path="question_relations",
                        )
                    if fqid == tqid:
                        raise AnalysisDomainError("question relation endpoints must be distinct")
                    pair_key = tuple(sorted((fqid, tqid)))
                    if pair_key in seen_qrel_pairs:
                        continue
                    seen_qrel_pairs.add(pair_key)
                    exists = uow.query_one(
                        "SELECT id FROM question_relations WHERE task_id=? AND ("
                        "(from_question_id=? AND to_question_id=?) OR (from_question_id=? AND to_question_id=?))",
                        (task_id, fqid, tqid, tqid, fqid),
                    )
                    if exists is not None:
                        continue
                    relation = str(qr["relation"])
                    short_label = QUESTION_RELATION_LABELS.get(relation)
                    if not short_label:
                        raise AnalysisDomainError(f"unsupported question relation: {relation}")
                    rationale = str(qr.get("rationale") or "").strip()
                    if len(rationale) > 120:
                        raise AnalysisDomainError("question relation rationale must be at most 120 characters")
                    if re.search(r"[\r\n]", rationale):
                        raise AnalysisDomainError("question relation rationale must be a single line")
                    qrel_prepared.append({
                        "from_question_id": fqid, "to_question_id": tqid,
                        "relation": relation, "short_label": short_label,
                        "rationale": rationale or None,
                    })
                conflict_prepared: list[dict[str, Any]] = []
                for cf in delta["conflict_proposals"]:
                    nrefs = []
                    for ref in cf["node_refs"]:
                        parsed = parse_ref(ref)
                        if parsed.kind == "proposal":
                            entry = proposal_alloc.get(parsed.value)
                            if entry is None:
                                raise ReferenceResolutionError(f"unknown proposal ref: {ref}", error_path="conflict_proposals")
                            nrefs.append(f"info_version:{entry['version_id']}")
                        elif parsed.kind == "info_version":
                            if parsed.value not in accessible_versions:
                                raise ReferenceResolutionError(f"info_version not accessible: {ref}", error_path="conflict_proposals")
                            nrefs.append(ref)
                        elif parsed.kind == "info_node":
                            if parsed.value not in accessible_nodes:
                                raise ReferenceResolutionError(f"info_node not accessible: {ref}", error_path="conflict_proposals")
                            nrefs.append(ref)
                        else:
                            raise ReferenceResolutionError(
                                f"conflict node_refs only allow proposal/info_node/info_version: {ref}",
                                error_path="conflict_proposals",
                            )
                    if len(set(nrefs)) < 2:
                        raise AnalysisDomainError("conflict_proposals requires at least 2 distinct node_refs")
                    conflict_prepared.append({
                        "node_refs": sorted(set(nrefs)),
                        "source_refs": resolve_source_refs(list(cf.get("source_refs", [])), field="conflict_proposals.source_refs"),
                        "conflict_kind": cf["conflict_kind"],
                        "description": cf["description"],
                        "conditions": cf["conditions"],
                    })
                premise_prepared: list[dict[str, Any]] = []
                for pc in delta["premise_checks"]:
                    premise_prepared.append({
                        "claim_text": pc["claim_text"], "status": pc["status"],
                        "explanation": pc.get("explanation") or "",
                        "source_refs": resolve_source_refs(list(pc["source_refs"]), field="premise_checks.source_refs"),
                    })

                now = now_iso()
                new_rev = expected + 1
                writer = EventWriter(uow)
                policy_binding_id = task["policy_binding_id"]
                policy_row = uow.query_one("SELECT * FROM policy_bindings WHERE id=?", (policy_binding_id,))

                # runtime record
                runtime_record_id = new_id("rr")
                from .. import __version__ as askme_version
                uow.execute(
                    "INSERT INTO runtime_records(id, task_id, analysis_id, runtime_type, host_name, host_version, "
                    "model_provider, model_id, policy_id, policy_version, config_hash, askme_version, schema_version, "
                    "tool_call_refs_json, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        runtime_record_id, task_id, analysis_id, "host", act.get("host_name") or "host",
                        act.get("host_version"), None, None,
                        policy_row["policy_id"] if policy_row else None,
                        policy_row["policy_version"] if policy_row else None,
                        policy_row["config_hash"] if policy_row else None,
                        askme_version, "1.1", "[]", now,
                    ),
                )

                # info nodes / versions / references
                created_info_items: list[dict[str, Any]] = []
                info_node_ids_created: list[str] = []
                version_ids_created: list[str] = []
                for p in proposals:
                    alloc = proposal_alloc[p["proposal_id"]]
                    node_id, version_id = alloc["node_id"], alloc["version_id"]
                    canonical_refs = resolve_source_refs(list(p["source_refs"]), field="info_node_proposals.source_refs")
                    if alloc["created"]:
                        uow.execute(
                            "INSERT INTO info_nodes(id, workspace_id, origin_task_id, scope, kind, sensitivity, "
                            "current_version_id, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                            (node_id, workspace_id, task_id, alloc["scope"], p["kind"], p["sensitivity"],
                             None, now, now),
                        )
                    uow.execute(
                        "INSERT INTO info_node_versions(id, info_node_id, version_no, content, verification, volatility, "
                        "applicable_scope, origin_type, content_form, source_refs_json, created_by_analysis_id, created_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            version_id, node_id, alloc["version_no"], p["content"],
                            p.get("verification", "UNVERIFIED"), p.get("volatility", "UNKNOWN"),
                            p.get("applicable_scope"), alloc["origin_type"], alloc["content_form"],
                            json.dumps(canonical_refs, ensure_ascii=False), analysis_id, now,
                        ),
                    )
                    if alloc["created"]:
                        uow.execute(
                            "UPDATE info_nodes SET current_version_id=?, updated_at=? WHERE id=?",
                            (version_id, now, node_id),
                        )
                        info_node_ids_created.append(node_id)
                    else:
                        old = accessible_nodes[node_id]
                        new_sens = p["sensitivity"]
                        rank = {"NORMAL": 0, "SENSITIVE": 1, "HIGHLY_SENSITIVE": 2}
                        sens = old["sensitivity"] if rank[old["sensitivity"]] >= rank[new_sens] else new_sens
                        uow.execute(
                            "UPDATE info_nodes SET current_version_id=?, sensitivity=?, updated_at=? WHERE id=?",
                            (version_id, sens, now, node_id),
                        )
                    version_ids_created.append(version_id)

                    if alloc["created"]:
                        writer.append(
                            event_type="InfoNodeCreated", workspace_id=workspace_id, task_id=task_id,
                            payload={
                                "info_node_id": node_id, "version_id": version_id, "kind": p["kind"],
                                "scope": alloc["scope"], "sensitivity": p["sensitivity"],
                                "origin_type": alloc["origin_type"], "content_form": alloc["content_form"],
                            },
                            actor_type=act["actor_type"], actor_id=act["actor_id"],
                            source_channel=act["source_channel"], aggregate_revision=new_rev, occurred_at=now,
                        )
                    writer.append(
                        event_type="InfoNodeVersionCreated", workspace_id=workspace_id, task_id=task_id,
                        payload={
                            "info_node_id": node_id, "version_id": version_id, "version_no": alloc["version_no"],
                            "created_by_analysis_id": analysis_id, "change_reason_code": (
                                "INITIAL_CREATE" if alloc["created"] else "ANALYSIS_REVISION"
                            ),
                            "origin_type": alloc["origin_type"], "content_form": alloc["content_form"],
                        },
                        actor_type=act["actor_type"], actor_id=act["actor_id"],
                        source_channel=act["source_channel"], aggregate_revision=new_rev, occurred_at=now,
                    )
                    # reference handling
                    existing_ref = uow.query_one(
                        "SELECT * FROM task_info_references WHERE task_id=? AND info_node_id=?",
                        (task_id, node_id),
                    )
                    if existing_ref is None:
                        state = alloc["activation_state"]
                        uow.execute(
                            "INSERT INTO task_info_references(id, task_id, info_node_id, info_node_version_id, "
                            "activation_state, activation_reason, context_visible, created_by_analysis_id, created_at, updated_at) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?)",
                            (
                                new_id("tref"), task_id, node_id, version_id, state, "AUTO_POLICY",
                                1, analysis_id, now, now,
                            ),
                        )
                        writer.append(
                            event_type="InfoReferenceCreated", workspace_id=workspace_id, task_id=task_id,
                            payload={
                                "info_node_id": node_id, "info_node_version_id": version_id,
                                "activation_state": state, "activation_reason": "AUTO_POLICY",
                            },
                            actor_type=act["actor_type"], actor_id=act["actor_id"],
                            source_channel=act["source_channel"], aggregate_revision=new_rev, occurred_at=now,
                        )
                        if state == "ACTIVE":
                            writer.append(
                                event_type="InfoReferenceEnabled", workspace_id=workspace_id, task_id=task_id,
                                payload={
                                    "info_node_id": node_id, "info_node_version_id": version_id,
                                    "reason_code": "AUTO_POLICY", "confirmation_basis": "AUTO_POLICY",
                                },
                                actor_type=act["actor_type"], actor_id=act["actor_id"],
                                source_channel=act["source_channel"], aggregate_revision=new_rev, occurred_at=now,
                            )
                        pinned = version_id
                        ref_state = state
                    else:
                        old_version = existing_ref["info_node_version_id"]
                        uow.execute(
                            "UPDATE task_info_references SET info_node_version_id=?, updated_at=? WHERE id=?",
                            (version_id, now, existing_ref["id"]),
                        )
                        writer.append(
                            event_type="InfoReferenceVersionAdvanced", workspace_id=workspace_id, task_id=task_id,
                            payload={
                                "info_node_id": node_id, "from_version_id": old_version,
                                "to_version_id": version_id, "reason_code": "ANALYSIS_REVISION",
                            },
                            actor_type=act["actor_type"], actor_id=act["actor_id"],
                            source_channel=act["source_channel"], aggregate_revision=new_rev, occurred_at=now,
                        )
                        pinned = version_id
                        ref_state = existing_ref["activation_state"]

                    created_info_items.append({
                        "info_node_id": node_id, "version_id": version_id,
                        "version_no": alloc["version_no"], "kind": p["kind"], "scope": alloc["scope"],
                        "sensitivity": p["sensitivity"], "origin_type": alloc["origin_type"],
                        "content_form": alloc["content_form"], "activation_state": ref_state,
                        "pinned_version_id": pinned, "promotion_todo_id": None,
                        "created": alloc["created"],
                    })

                # relations
                created_relations: list[dict[str, Any]] = []
                relation_ids: list[str] = []
                for rel in rel_prepared:
                    rel_id = new_id("rel")
                    relation_ids.append(rel_id)
                    uow.execute(
                        "INSERT INTO info_relations(id, workspace_id, task_id, from_type, from_id, to_type, to_id, "
                        "relation, support_level, rationale, source_analysis_id, created_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            rel_id, workspace_id, task_id, rel["from_type"], rel["from_id"],
                            rel["to_type"], rel["to_id"], rel["relation"], rel["support_level"],
                            rel["rationale"], analysis_id, now,
                        ),
                    )
                    writer.append(
                        event_type="RelationCreated", workspace_id=workspace_id, task_id=task_id,
                        payload={
                            "relation_id": rel_id, "from_type": rel["from_type"], "from_id": rel["from_id"],
                            "to_type": rel["to_type"], "to_id": rel["to_id"], "relation": rel["relation"],
                            "support_level": rel["support_level"],
                        },
                        actor_type=act["actor_type"], actor_id=act["actor_id"],
                        source_channel=act["source_channel"], aggregate_revision=new_rev, occurred_at=now,
                    )
                    created_relations.append({
                        "relation_id": rel_id, "from_type": rel["from_type"], "from_id": rel["from_id"],
                        "to_type": rel["to_type"], "to_id": rel["to_id"], "relation": rel["relation"],
                    })

                # question-question semantic relations (short labels only)
                created_question_relations: list[dict[str, Any]] = []
                for qr in qrel_prepared:
                    qrid = new_id("qrel")
                    uow.execute(
                        "INSERT INTO question_relations(id, workspace_id, task_id, from_question_id, "
                        "to_question_id, relation, short_label, rationale, source_analysis_id, created_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (
                            qrid, workspace_id, task_id, qr["from_question_id"], qr["to_question_id"],
                            qr["relation"], qr["short_label"], qr["rationale"], analysis_id, now,
                        ),
                    )
                    writer.append(
                        event_type="QuestionRelationCreated", workspace_id=workspace_id, task_id=task_id,
                        payload={
                            "question_relation_id": qrid,
                            "from_question_id": qr["from_question_id"],
                            "to_question_id": qr["to_question_id"],
                            "relation": qr["relation"], "short_label": qr["short_label"],
                        },
                        actor_type=act["actor_type"], actor_id=act["actor_id"],
                        source_channel=act["source_channel"], aggregate_revision=new_rev, occurred_at=now,
                    )
                    created_question_relations.append({
                        "question_relation_id": qrid,
                        "from_question_id": qr["from_question_id"],
                        "to_question_id": qr["to_question_id"],
                        "relation": qr["relation"], "short_label": qr["short_label"],
                        "rationale": qr["rationale"],
                    })

                # conflicts
                created_conflicts: list[dict[str, Any]] = []
                conflict_ids: list[str] = []
                for cf in conflict_prepared:
                    cf_id = new_id("conf")
                    conflict_ids.append(cf_id)
                    uow.execute(
                        "INSERT INTO conflicts(id, workspace_id, task_id, status, conflict_kind, description, "
                        "conditions, node_refs_json, source_refs_json, created_by_analysis_id, created_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            cf_id, workspace_id, task_id, "OPEN", cf["conflict_kind"], cf["description"],
                            cf["conditions"], json.dumps(cf["node_refs"], ensure_ascii=False),
                            json.dumps(cf["source_refs"], ensure_ascii=False), analysis_id, now,
                        ),
                    )
                    writer.append(
                        event_type="ConflictCreated", workspace_id=workspace_id, task_id=task_id,
                        payload={
                            "conflict_id": cf_id, "conflict_kind": cf["conflict_kind"],
                            "node_ref_count": len(cf["node_refs"]), "analysis_id": analysis_id,
                        },
                        actor_type=act["actor_type"], actor_id=act["actor_id"],
                        source_channel=act["source_channel"], aggregate_revision=new_rev, occurred_at=now,
                    )
                    created_conflicts.append({
                        "conflict_id": cf_id, "task_id": task_id, "status": "OPEN",
                        "conflict_kind": cf["conflict_kind"], "description": cf["description"],
                        "conditions": cf["conditions"], "node_refs": cf["node_refs"],
                        "source_refs": cf["source_refs"], "resolution_kind": None,
                        "resolution_note": None, "created_at": now, "resolved_at": None,
                    })

                # premise checks
                created_premises: list[dict[str, Any]] = []
                premise_ids: list[str] = []
                for pc in premise_prepared:
                    pc_id = new_id("pchk")
                    premise_ids.append(pc_id)
                    uow.execute(
                        "INSERT INTO premise_checks(id, task_id, analysis_id, answer_id, claim_text, status, "
                        "explanation, source_refs_json, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                        (
                            pc_id, task_id, analysis_id, answer["id"], pc["claim_text"], pc["status"],
                            pc["explanation"], json.dumps(pc["source_refs"], ensure_ascii=False), now,
                        ),
                    )
                    created_premises.append({
                        "premise_check_id": pc_id, "claim_text": pc["claim_text"],
                        "status": pc["status"], "explanation": pc["explanation"],
                        "source_refs": pc["source_refs"],
                    })

                # candidate set (brainstorm always; deliberation only at batch end)
                cset_id = None
                cand_ids: list[str] = []
                if cands:
                    cset_id = new_id("cset")
                    ttl = int(self.config.get("product.candidates.set_ttl_days"))
                    uow.execute(
                        "INSERT INTO candidate_sets(id, task_id, branch_id, trigger_answer_id, source_analysis_id, generation_mode, "
                        "status, created_at, resolved_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (cset_id, task_id, branch_row["id"], answer["id"], analysis_id, stored_generation_mode, "PROPOSED", now, None, _utc_plus_days(ttl)),
                    )
                    for idx, (cand, refs) in enumerate(zip(cands, canonical_cand_refs)):
                        cid = new_id("cand")
                        cand_ids.append(cid)
                        why = cand["why_asked"]
                        order = cand.get("recommended_order")
                        if order is None:
                            order = idx
                        uow.execute(
                            "INSERT INTO question_candidates(id, candidate_set_id, task_id, text, angle_tag, why_purpose, "
                            "why_wanted_info, why_helps_with, options_json, source_refs_json, recommended_order, status, created_at) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (
                                cid, cset_id, task_id, cand["text"], cand["angle_tag"], why["purpose"],
                                why["wanted_info"], why["helps_with"],
                                json.dumps(cand.get("options", []), ensure_ascii=False),
                                json.dumps(refs, ensure_ascii=False), order, "PROPOSED", now,
                            ),
                        )
                    writer.append(
                        event_type="CandidateSetGenerated", workspace_id=workspace_id, task_id=task_id,
                        payload={
                            "candidate_set_id": cset_id, "generation_mode": stored_generation_mode,
                            "trigger_answer_id": answer["id"], "source_analysis_id": analysis_id,
                            "candidate_ids": cand_ids,
                        },
                        actor_type=act["actor_type"], actor_id=act["actor_id"],
                        source_channel=act["source_channel"], aggregate_revision=new_rev, occurred_at=now,
                    )

                # coverage update (union touched areas; latest open questions)
                cov = delta["coverage_update"]
                cov_row = uow.query_one("SELECT * FROM task_coverage WHERE task_id=?", (task_id,))
                touched = _json_load(cov_row["touched_areas_json"], []) if cov_row else []
                for area in cov["touched_areas"]:
                    if area not in touched:
                        touched.append(area)
                uow.execute(
                    "INSERT INTO task_coverage(task_id, touched_areas_json, open_questions_json, last_analysis_id, updated_at) "
                    "VALUES (?,?,?,?,?) ON CONFLICT(task_id) DO UPDATE SET touched_areas_json=excluded.touched_areas_json, "
                    "open_questions_json=excluded.open_questions_json, last_analysis_id=excluded.last_analysis_id, "
                    "updated_at=excluded.updated_at",
                    (task_id, json.dumps(touched, ensure_ascii=False),
                     json.dumps(cov["open_questions"], ensure_ascii=False), analysis_id, now),
                )
                bcov_row = uow.query_one(
                    "SELECT * FROM branch_coverage WHERE branch_id=?", (branch_row["id"],)
                )
                b_touched = _json_load(bcov_row["touched_areas_json"], []) if bcov_row else list(
                    _json_load(cov_row["touched_areas_json"], []) if cov_row else []
                )
                for area in cov["touched_areas"]:
                    if area not in b_touched:
                        b_touched.append(area)
                uow.execute(
                    "INSERT INTO branch_coverage(branch_id, task_id, touched_areas_json, open_questions_json, "
                    "last_analysis_id, revision, updated_at) VALUES (?,?,?,?,?,?,?) "
                    "ON CONFLICT(branch_id) DO UPDATE SET touched_areas_json=excluded.touched_areas_json, "
                    "open_questions_json=excluded.open_questions_json, last_analysis_id=excluded.last_analysis_id, "
                    "revision=excluded.revision, updated_at=excluded.updated_at",
                    (branch_row["id"], task_id, json.dumps(b_touched, ensure_ascii=False),
                     json.dumps(cov["open_questions"], ensure_ascii=False), analysis_id,
                     (int(bcov_row["revision"]) + 1 if bcov_row else 1), now),
                )

                # analysis attempt + analysis row
                attempt_no = int(analysis["attempt_count"]) + 1
                uow.execute(
                    "INSERT INTO analysis_attempts(id, analysis_id, attempt_no, outcome, idempotency_key, received_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (new_id("aatt"), analysis_id, attempt_no, "COMMITTED", idem_key, now),
                )
                work_item_id_for_analysis = (
                    wi_row["id"] if wi_row is not None else (delta.get("work_item_id") or analysis["work_item_id"])
                )
                uow.execute(
                    "UPDATE analyses SET status='COMMITTED', attempt_count=?, last_error_json=NULL, delta_json=?, "
                    "feedback_json=?, coverage_json=?, runtime_record_id=?, candidate_set_id=?, committed_at=?, "
                    "branch_id=?, based_on_branch_revision=?, based_on_question_revision=?, work_item_id=? WHERE id=?",
                    (
                        attempt_no, json.dumps(delta, ensure_ascii=False),
                        json.dumps(delta["answer_feedback"], ensure_ascii=False),
                        json.dumps(cov, ensure_ascii=False), runtime_record_id, cset_id, now,
                        branch_row["id"], base_branch_revision, base_question_revision,
                        work_item_id_for_analysis, analysis_id,
                    ),
                )
                uow.execute(
                    "UPDATE answers SET analysis_status='ANALYSIS_COMMITTED' WHERE id=?", (answer["id"],)
                )
                signal = delta["answer_feedback"].get("strategy_signal")
                if isinstance(signal, dict):
                    signal_note = re.sub(r"\s+", " ", str(signal.get("note") or "")).strip()[:120] or None
                    uow.execute(
                        "INSERT INTO question_learning_states(question_id, task_id, verdict, next_move, note, updated_at) "
                        "VALUES (?,?,?,?,?,?) ON CONFLICT(question_id) DO UPDATE SET "
                        "verdict=excluded.verdict, next_move=excluded.next_move, note=excluded.note, updated_at=excluded.updated_at",
                        (answer["question_id"], task_id, signal["verdict"], signal["next_move"], signal_note, now),
                    )
                from .learning_strategies.composition import get_task_engine
                try:
                    _engine = get_task_engine(uow, task_id)
                    _engine.on_analysis(uow, task_id, answer["question_id"], signal if isinstance(signal, dict) else None, delta, now)
                except Exception:
                    logger.exception("learning strategy engine on_analysis failed")
                completed_work_item = WorkItemService(self.db, self.config).complete_for_analysis(
                    uow, analysis_id=analysis_id, now=now
                )
                bump_branch_revision(uow, branch_row["id"])

                # auto-activate next queued question in THIS branch only (branch-local queue)
                next_q = activate_next_queued_in_branch(uow, branch_row["id"], now)
                projection = refresh_task_projection(uow, task_id)
                current_question_id = projection["current_question_id"]
                uow.update_task(
                    task_id, expected_revision=expected,
                    fields={
                        "pending_answer_id": projection["pending_answer_id"],
                        "pending_analysis_id": projection["pending_analysis_id"],
                        "active_candidate_set_id": cset_id if cset_id else task["active_candidate_set_id"],
                        "current_question_id": current_question_id,
                        "updated_at": now,
                    },
                    new_revision=new_rev,
                )
                bump_graph_revision(uow, task_id)
                # B8: resolve any Result Barrier waiting on this analysis in the same transaction.
                from .results_service import ResultService
                ResultService(self.db, self.config).resolve_barriers_for_analysis(
                    uow, task_id, analysis_id, "COMMITTED", now
                )
                if next_q is not None:
                    writer.append(
                        event_type="QuestionActivated", workspace_id=workspace_id, task_id=task_id,
                        payload={
                            "question_id": next_q["id"], "candidate_id": next_q["source_candidate_id"],
                            "parent_question_id": next_q["parent_question_id"],
                            "queue_position": next_q["queue_position"],
                        },
                        actor_type=act["actor_type"], actor_id=act["actor_id"],
                        source_channel=act["source_channel"], aggregate_revision=new_rev, occurred_at=now,
                    )

                checkpoint_id = new_id("ckpt")
                writer.append(
                    event_type="AnalysisCommitted", workspace_id=workspace_id, task_id=task_id,
                    payload={
                        "analysis_id": analysis_id, "answer_id": answer["id"],
                        "analysis_schema_version": delta["schema_version"],
                        "runtime_record_id": runtime_record_id,
                        "info_node_ids_created": info_node_ids_created,
                        "version_ids_created": version_ids_created,
                        "relation_ids": relation_ids, "conflict_ids": conflict_ids,
                        "premise_check_ids": premise_ids, "candidate_set_id": cset_id,
                        "candidates_suppressed": suppress_candidates,
                        "checkpoint_id": checkpoint_id,
                    },
                    actor_type=act["actor_type"], actor_id=act["actor_id"],
                    source_channel=act["source_channel"], aggregate_revision=new_rev, occurred_at=now,
                )
                CheckpointWriter(uow).write(
                    task_id, trigger="ANALYSIS_COMMITTED", runtime_record_id=runtime_record_id,
                    policy_binding_id=policy_binding_id, checkpoint_id=checkpoint_id,
                )

                fb = delta["answer_feedback"]
                feedback: dict[str, Any] = {"summary": fb["summary"]}
                if "heard_points" in fb:
                    feedback["heard_points"] = fb["heard_points"]
                if "next_step_summary" in fb:
                    feedback["next_step_summary"] = fb["next_step_summary"]
                if "strategy_signal" in fb:
                    feedback["strategy_signal"] = fb["strategy_signal"]
                response = {
                    "analysis": analysis_summary(uow, analysis_id),
                    "feedback": feedback,
                    "created": {
                        "info_nodes": created_info_items,
                        "relations": created_relations,
                        "question_relations": created_question_relations,
                        "conflicts": created_conflicts,
                        "premise_checks": created_premises,
                        "evidence_refs": [],
                    },
                    "candidate_set": candidate_set_view(uow, cset_id) if cset_id else None,
                    "candidates_suppressed": suppress_candidates,
                    "checkpoint_id": checkpoint_id,
                    "work_item": completed_work_item,
                    "turn": get_turn(uow, task_id),
                }
                uow.put_idempotent(
                    tool_name, idem_key, fingerprint, response, workspace_id=workspace_id, task_id=task_id
                )
                return response
        except AskMeError as exc:
            # rollback already happened; record rejection in a fresh transaction
            self._record_failure(
                workspace_id=workspace_id, task_id=task_id, analysis_id=analysis_id,
                code=exc.code, message=exc.message,
                path=(exc.details or {}).get("path"),
                idempotency_key=idem_key, actor=act,
            )
            raise
