"""Read-only interview graph projection over persisted AskMe Phase 1 records.

All edges map to persisted foreign-key relations or deterministic joins over
persisted columns. Layout coordinates are NOT part of the API: the browser
computes placement only; no synthetic business edges are invented here.
"""

from __future__ import annotations

import sqlite3

import json
from typing import Any, Mapping

from ..timeutil import now_iso
from .tx import UnitOfWork

NODE_TYPES = (
    "TaskRoot",
    "CandidateSet",
    "QuestionCandidate",
    "Question",
    "Answer",
    "Analysis",
    "InfoNode",
)

RELATION_TYPES = {
    "contains": "TaskRoot contains the initial CandidateSet; CandidateSet contains its QuestionCandidates",
    "selected_from": "Question was created by selecting the source QuestionCandidate",
    "answered_by": "Question was answered by the target Answer",
    "analyzed_by": "Answer was analyzed by the target Analysis",
    "produced": "Analysis produced the target InfoNode (version/reference creator)",
    "generated_next": "Analysis generated the target next CandidateSet",
    "parent_of": "Persisted question_nodes.parent_question_id relation (if populated)",
    "question_relation": "Persisted semantic relation between two Question nodes (short fixed label; rationale for tooltip)",
    "parent_of": "Persisted question_nodes.parent_question_id relation; prerequisite children carry label 先修",
    "supersedes": "Newer Answer supersedes an earlier Answer (answers.supersedes_answer_id)",
}


from .questioning import canonical_method_id


def _loads(value: Any, default: Any) -> Any:
    if value is None or value == "":
        return default
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


ID_PREFIX = {
    "TaskRoot": "task_root",
    "CandidateSet": "candidate_set",
    "QuestionCandidate": "candidate",
    "Question": "question",
    "Answer": "answer",
    "Analysis": "analysis",
    "InfoNode": "info_node",
}


def _node_id(kind: str, ref_id: str) -> str:
    return f"{ID_PREFIX.get(kind, kind.lower())}:{ref_id}"


def build_task_graph(uow: UnitOfWork, task_row: Mapping[str, Any]) -> dict[str, Any]:
    task_id = task_row["id"]
    workspace_id = task_row["workspace_id"]
    current_question_id = task_row["current_question_id"]
    active_candidate_set_id = task_row["active_candidate_set_id"]

    nodes: dict[str, dict[str, Any]] = {}
    node_order: list[str] = []
    edges: list[dict[str, Any]] = []
    edge_ids: set[str] = set()

    def add_node(kind: str, ref_id: str, label: str, subtitle: str, data: dict[str, Any]) -> str:
        nid = _node_id(kind, ref_id)
        if nid not in nodes:
            nodes[nid] = {
                "id": nid, "type": kind, "ref_id": ref_id,
                "label": label, "subtitle": subtitle, "data": data,
            }
            node_order.append(nid)
        return nid

    def add_edge(source: str, target: str, relation: str, data: dict[str, Any] | None = None) -> None:
        if source not in nodes or target not in nodes:
            return
        eid = f"edge:{relation}:{source}->{target}"
        if eid in edge_ids:
            return
        edge_ids.add(eid)
        edge = {"id": eid, "source": source, "target": target, "relation": relation,
                "data": {"basis": "persisted", **(data or {})}}
        edges.append(edge)

    # ---- load persisted rows ------------------------------------------------
    cset_rows = list(uow.query(
        "SELECT * FROM candidate_sets WHERE task_id=? ORDER BY created_at, id", (task_id,)
    ))
    cand_rows = list(uow.query(
        "SELECT * FROM question_candidates WHERE task_id=? "
        "ORDER BY candidate_set_id, recommended_order, created_at, id", (task_id,)
    ))
    q_rows = list(uow.query(
        "SELECT * FROM question_nodes WHERE task_id=? ORDER BY queue_position, created_at, id",
        (task_id,),
    ))
    ans_rows = list(uow.query(
        "SELECT * FROM answers WHERE task_id=? ORDER BY answered_at, id", (task_id,)
    ))
    ana_rows = list(uow.query(
        "SELECT * FROM analyses WHERE task_id=? ORDER BY created_at, id", (task_id,)
    ))
    info_rows = list(uow.query(
        "SELECT r.id AS ref_id, r.task_id, r.info_node_id, r.info_node_version_id, "
        "r.activation_state, r.activation_reason, r.context_visible, "
        "r.created_by_analysis_id AS ref_created_by_analysis_id, r.created_at AS ref_created_at, "
        "n.scope AS node_scope, n.kind AS node_kind, n.sensitivity AS node_sensitivity, "
        "n.current_version_id, n.origin_task_id, n.created_at AS node_created_at, "
        "v.version_no, v.content, v.verification, v.volatility, v.applicable_scope, "
        "v.origin_type, v.content_form, v.source_refs_json, v.created_by_analysis_id AS version_created_by_analysis_id, "
        "v.created_at AS version_created_at "
        "FROM task_info_references r JOIN info_nodes n ON n.id=r.info_node_id "
        "JOIN info_node_versions v ON v.id=r.info_node_version_id "
        "WHERE r.task_id=? ORDER BY r.created_at, r.id", (task_id,)
    ))
    premise_rows = list(uow.query(
        "SELECT * FROM premise_checks WHERE task_id=? ORDER BY created_at, id", (task_id,)
    ))
    conflict_rows = list(uow.query(
        "SELECT * FROM conflicts WHERE task_id=? ORDER BY created_at, id", (task_id,)
    ))
    work_item_by_analysis: dict[str, Any] = {}
    try:
        wi_rows = list(uow.query(
            "SELECT id, status, analysis_id, created_at, available_at, claimed_at, "
            "delivered_at, host_started_at, lease_expires_at, redelivery_after, "
            "attention_reason, delivery_attempt_count, claim_recovery_count, "
            "last_error_code, completed_at, updated_at "
            "FROM work_items WHERE task_id=? AND kind='ANALYSIS' AND analysis_id IS NOT NULL "
            "ORDER BY created_at, id",
            (task_id,),
        ))
        for wr in wi_rows:
            work_item_by_analysis[wr["analysis_id"]] = {
                "work_item_id": wr["id"], "status": wr["status"],
                "created_at": wr["created_at"], "available_at": wr["available_at"],
                "claimed_at": wr["claimed_at"], "delivered_at": wr["delivered_at"],
                "host_started_at": wr["host_started_at"],
                "lease_expires_at": wr["lease_expires_at"],
                "redelivery_after": wr["redelivery_after"],
                "attention_reason": wr["attention_reason"],
                "delivery_attempt_count": int(wr["delivery_attempt_count"]),
                "claim_recovery_count": int(wr["claim_recovery_count"]),
                "last_error_code": wr["last_error_code"],
                "completed_at": wr["completed_at"], "updated_at": wr["updated_at"],
            }
    except sqlite3.OperationalError as exc:
        # Only a legacy database without the Phase-2 work_items table may fall back.
        # Any other SQL/schema error is a real defect and must not be hidden.
        if "no such table" not in str(exc).lower():
            raise
        work_item_by_analysis = {}
    branch_rows = list(uow.query(
        "SELECT * FROM interview_branches WHERE task_id=? ORDER BY created_at, id", (task_id,)
    ))
    branch_by_id = {r["id"]: r for r in branch_rows}

    policy = None
    if task_row["policy_binding_id"]:
        policy = uow.query_one("SELECT * FROM policy_bindings WHERE id=?", (task_row["policy_binding_id"],))
    cov = uow.query_one("SELECT * FROM task_coverage WHERE task_id=?", (task_id,))
    coverage = {
        "touched_areas": _loads(cov["touched_areas_json"], []) if cov else [],
        "open_questions": _loads(cov["open_questions_json"], []) if cov else [],
    }

    # ---- nodes --------------------------------------------------------------
    tm_row = uow.query_one("SELECT value_json FROM task_settings WHERE task_id=? AND key='question.method'", (task_id,))
    mode_row = uow.query_one("SELECT value_json FROM task_settings WHERE task_id=? AND key='task.mode'", (task_id,))
    root_task_mode = "handoff"
    if mode_row is not None:
        try:
            parsed_mode = json.loads(mode_row["value_json"])
            if parsed_mode in ("handoff", "coach"):
                root_task_mode = parsed_mode
        except Exception:
            pass
    root_data = {
        "questioning_method": (
            (canonical_method_id(root_task_mode, _loads(tm_row["value_json"], None))
             or _loads(tm_row["value_json"], None))
            if tm_row is not None else None
        ),
        "task_id": task_id, "workspace_id": workspace_id,
        "head_question": task_row["head_question"], "description": task_row["description"],
        "task_kind": task_row["task_kind"], "task_kind_source": task_row["task_kind_source"],
        "status": task_row["status"], "revision": int(task_row["revision"]),
        "policy_id": policy["policy_id"] if policy else "",
        "policy_version": policy["policy_version"] if policy else "",
        "current_question_id": current_question_id,
        "active_candidate_set_id": active_candidate_set_id,
        "pending_answer_id": task_row["pending_answer_id"],
        "pending_analysis_id": task_row["pending_analysis_id"],
        "coverage": coverage,
        "created_at": task_row["created_at"], "updated_at": task_row["updated_at"],
    }
    root_id = add_node(
        "TaskRoot", task_id, task_row["head_question"],
        f"TaskRoot · {task_row['status']} · rev {int(task_row['revision'])}", root_data,
    )

    cset_counts: dict[str, dict[str, int]] = {}
    for r in cand_rows:
        cset_counts.setdefault(r["candidate_set_id"], {"total": 0, "selected": 0, "proposed": 0, "deferred": 0})
        cset_counts[r["candidate_set_id"]]["total"] += 1
        st = (r["status"] or "").lower()
        if st in ("selected", "proposed", "deferred"):
            cset_counts[r["candidate_set_id"]][st] += 1

    for r in cset_rows:
        cid = r["id"]
        counts = cset_counts.get(cid, {"total": 0, "selected": 0, "proposed": 0, "deferred": 0})
        data = {
            "candidate_set_id": cid, "task_id": r["task_id"], "branch_id": r["branch_id"],
            "generation_mode": r["generation_mode"],
            "status": r["status"], "trigger_answer_id": r["trigger_answer_id"],
            "source_analysis_id": r["source_analysis_id"],
            "created_at": r["created_at"], "resolved_at": r["resolved_at"], "expires_at": r["expires_at"],
            "candidate_count": counts["total"], "selected_count": counts["selected"],
            "proposed_count": counts["proposed"], "deferred_count": counts["deferred"],
            "is_active": cid == active_candidate_set_id,
        }
        add_node(
            "CandidateSet", cid, f"候选集 · {r['generation_mode']}",
            f"{r['status']} · {counts['total']} 候选", data,
        )

    cand_by_id: dict[str, dict[str, Any]] = {}
    for r in cand_rows:
        cid = r["id"]
        why = {"purpose": r["why_purpose"], "wanted_info": r["why_wanted_info"], "helps_with": r["why_helps_with"]}
        data = {
            "candidate_id": cid, "candidate_set_id": r["candidate_set_id"], "task_id": r["task_id"],
            "text": r["text"], "angle_tag": r["angle_tag"], "why_asked": why,
            "options": _loads(r["options_json"], []), "source_refs": _loads(r["source_refs_json"], []),
            "recommended_order": int(r["recommended_order"]), "status": r["status"],
            "created_question_id": r["created_question_id"], "created_at": r["created_at"],
            "resolved_at": r["resolved_at"], "selected": r["status"] == "SELECTED",
        }
        cand_by_id[cid] = data
        add_node("QuestionCandidate", cid, r["text"], f"{r['angle_tag']} · {r['status']}", data)

    learning_state_rows = list(uow.query(
        "SELECT question_id, verdict, next_move, note, updated_at FROM question_learning_states WHERE task_id=?",
        (task_id,),
    ))
    learning_states = {r["question_id"]: {
        "verdict": r["verdict"], "next_move": r["next_move"],
        "note": r["note"], "updated_at": r["updated_at"],
    } for r in learning_state_rows}
    try:
        prereq_rows = list(uow.query(
            "SELECT goal_question_id, prerequisite_question_id FROM question_prerequisites WHERE task_id=?",
            (task_id,),
        ))
    except sqlite3.OperationalError:
        prereq_rows = []
    prereq_pairs = {(r["goal_question_id"], r["prerequisite_question_id"]) for r in prereq_rows}
    parent_edge_pairs: set[tuple[str, str]] = set()
    q_by_id: dict[str, dict[str, Any]] = {}
    for r in q_rows:
        qid = r["id"]
        source_cand = cand_by_id.get(r["source_candidate_id"]) if r["source_candidate_id"] else None
        why = {"purpose": r["why_purpose"], "wanted_info": r["why_wanted_info"], "helps_with": r["why_helps_with"]}
        data = {
            "question_id": qid, "task_id": r["task_id"], "branch_id": r["branch_id"], "text": r["text"], "why_asked": why,
            "status": r["status"], "generation_mode": r["generation_mode"],
            "queue_position": int(r["queue_position"]), "parent_question_id": r["parent_question_id"],
            "candidate_set_id": r["candidate_set_id"], "source_candidate_id": r["source_candidate_id"],
            "angle_tag": source_cand["angle_tag"] if source_cand else None,
            "source_refs": list(source_cand.get("source_refs") or []) if source_cand else [],
            "latest_answer_id": r["latest_answer_id"],
            "options": _loads(r["options_json"], []),
            "created_at": r["created_at"], "activated_at": r["activated_at"],
            "answered_at": r["answered_at"], "closed_at": r["closed_at"],
            "questioning_method": r["questioning_method"] if "questioning_method" in r.keys() else None,
            "learning_state": learning_states.get(qid),
            "is_current": qid == current_question_id,
        }
        q_by_id[qid] = data
        add_node("Question", qid, r["text"], f"Question · {r['status']}", data)

    answer_ids = {r["id"] for r in ans_rows}
    for r in ans_rows:
        aid = r["id"]
        rev_count = uow.query_one("SELECT COUNT(*) AS c FROM answer_revisions WHERE answer_id=?", (aid,))["c"]
        data = {
            "answer_id": aid, "question_id": r["question_id"], "task_id": r["task_id"], "branch_id": r["branch_id"],
            "exit_kind": r["exit_kind"], "content_quality": r["content_quality"],
            "channel": r["channel"], "actor_type": r["actor_type"], "origin_type": r["origin_type"],
            "analysis_status": r["analysis_status"],
            "latest_analysis_id": r["latest_analysis_id"],
            "latest_revision_id": r["latest_revision_id"],
            "supersedes_answer_id": r["supersedes_answer_id"],
            "answered_at": r["answered_at"], "created_at": r["created_at"],
            "revision_count": int(rev_count),
            "raw_text_available": bool(r["raw_text"]),
            "raw_text_hidden": True,
            "content_visibility": "HIDDEN_IN_GRAPH",
        }
        add_node("Answer", aid, "回答", f"{r['exit_kind']} · {r['analysis_status']}", data)

    ana_by_id: dict[str, dict[str, Any]] = {}
    premise_by_analysis: dict[str, list[dict[str, Any]]] = {}
    for r in premise_rows:
        premise_by_analysis.setdefault(r["analysis_id"], []).append({
            "premise_check_id": r["id"], "answer_id": r["answer_id"],
            "claim_text": r["claim_text"], "status": r["status"],
            "explanation": r["explanation"],
            "source_refs": _loads(r["source_refs_json"], []),
        })
    conflicts_by_analysis: dict[str, list[dict[str, Any]]] = {}
    all_conflicts: list[dict[str, Any]] = []
    for r in conflict_rows:
        item = {
            "conflict_id": r["id"], "task_id": r["task_id"], "status": r["status"],
            "conflict_kind": r["conflict_kind"], "description": r["description"],
            "conditions": r["conditions"],
            "node_refs": _loads(r["node_refs_json"], []),
            "source_refs": _loads(r["source_refs_json"], []),
            "resolution_kind": r["resolution_kind"], "resolution_note": r["resolution_note"],
            "created_by_analysis_id": r["created_by_analysis_id"],
            "created_at": r["created_at"], "resolved_at": r["resolved_at"],
        }
        all_conflicts.append(item)
        if r["created_by_analysis_id"]:
            conflicts_by_analysis.setdefault(r["created_by_analysis_id"], []).append(item)
    info_by_analysis: dict[str, list[str]] = {}
    # Provenance fallback for legacy InfoNodes saved without created_by_analysis_id:
    # resolve their answer:<id> source_ref to that answer's latest Analysis.
    answer_to_analysis: dict[str, str] = {}
    for r in sorted(ana_rows, key=lambda row: (row["created_at"] or "", row["id"])):
        if r["status"] == "COMMITTED" or r["answer_id"] not in answer_to_analysis:
            answer_to_analysis[r["answer_id"]] = r["id"]
    info_analysis_id: dict[str, str] = {}
    for r in info_rows:
        aid = r["version_created_by_analysis_id"] or r["ref_created_by_analysis_id"]
        if not aid:
            for ref in _loads(r["source_refs_json"], []):
                rid = str(ref or "")
                if rid.startswith("answer:"):
                    aid = answer_to_analysis.get(rid.split(":", 1)[1])
                    if aid:
                        break
        if aid:
            info_analysis_id[r["ref_id"]] = aid
            info_by_analysis.setdefault(aid, []).append(r["info_node_id"])
    for r in ana_rows:
        aid = r["id"]
        feedback = _loads(r["feedback_json"], {})
        data = {
            "analysis_id": aid, "task_id": r["task_id"], "answer_id": r["answer_id"], "branch_id": r["branch_id"],
            "status": r["status"], "attempt_count": int(r["attempt_count"]),
            "based_on_task_revision": int(r["based_on_task_revision"]),
            "committed_at": r["committed_at"], "created_at": r["created_at"],
            "candidate_set_id": r["candidate_set_id"],
            "delta_schema_version": r["delta_schema_version"],
            "feedback": feedback if isinstance(feedback, dict) else {},
            "coverage": _loads(r["coverage_json"], {}),
            "premise_checks": premise_by_analysis.get(aid, []),
            "conflicts": conflicts_by_analysis.get(aid, []),
            "produced_info_node_ids": list(dict.fromkeys(info_by_analysis.get(aid, []))),
            "work_item": work_item_by_analysis.get(aid),
        }
        ana_by_id[aid] = data
        add_node("Analysis", aid, "分析", f"Analysis · {r['status']}", data)

    info_by_node: dict[str, dict[str, Any]] = {}
    for r in info_rows:
        nid = r["info_node_id"]
        data = {
            "info_node_id": nid, "task_id": r["task_id"], "reference_id": r["ref_id"],
            "version_id": r["info_node_version_id"], "version_no": int(r["version_no"]),
            "kind": r["node_kind"], "content": r["content"], "sensitivity": r["node_sensitivity"],
            "verification": r["verification"], "volatility": r["volatility"],
            "applicable_scope": r["applicable_scope"], "origin_type": r["origin_type"],
            "content_form": r["content_form"], "source_refs": _loads(r["source_refs_json"], []),
            "activation_state": r["activation_state"], "activation_reason": r["activation_reason"],
            "context_visible": bool(r["context_visible"]), "scope": r["node_scope"],
            "is_current": r["info_node_version_id"] == r["current_version_id"],
            "created_at": r["version_created_at"],
        }
        info_by_node[nid] = data
        add_node("InfoNode", nid, r["content"], f"{r['node_kind']} · {r['activation_state']}", data)

    # ---- edges (all backed by persisted relationships/joins) ----------------
    for r in cset_rows:
        cset_nid = _node_id("CandidateSet", r["id"])
        if r["source_analysis_id"] is None:
            add_edge(root_id, cset_nid, "contains", {"via": "candidate_sets.task_id"})
        else:
            add_edge(_node_id("Analysis", r["source_analysis_id"]), cset_nid, "generated_next",
                     {"via": "candidate_sets.source_analysis_id"})

    for r in cand_rows:
        cand_nid = _node_id("QuestionCandidate", r["id"])
        add_edge(_node_id("CandidateSet", r["candidate_set_id"]), cand_nid, "contains",
                 {"via": "question_candidates.candidate_set_id"})
        target_qid = r["created_question_id"]
        if not target_qid:
            q = next((x for x in q_rows if x["source_candidate_id"] == r["id"]), None)
            target_qid = q["id"] if q else None
        if target_qid:
            add_edge(cand_nid, _node_id("Question", target_qid), "selected_from",
                     {"via": "question_nodes.source_candidate_id/question_candidates.created_question_id"})

    for r in q_rows:
        q_nid = _node_id("Question", r["id"])
        if r["source_candidate_id"]:
            add_edge(_node_id("QuestionCandidate", r["source_candidate_id"]), q_nid, "selected_from",
                     {"via": "question_nodes.source_candidate_id"})
        if r["parent_question_id"]:
            edge_data = {"via": "question_nodes.parent_question_id"}
            if (r["parent_question_id"], qid) in prereq_pairs:
                edge_data.update({"label": "先修", "prerequisite": True})
                parent_edge_pairs.add((r["parent_question_id"], qid))
            add_edge(_node_id("Question", r["parent_question_id"]), q_nid, "parent_of", edge_data)
    for pr in prereq_rows:
        goal, pre = pr["goal_question_id"], pr["prerequisite_question_id"]
        if (goal, pre) in parent_edge_pairs:
            continue
        add_edge(_node_id("Question", goal), _node_id("Question", pre), "parent_of",
                 {"via": "question_prerequisites", "label": "先修", "prerequisite": True})

    try:
        qrel_rows = list(uow.query(
            "SELECT * FROM question_relations WHERE task_id=? ORDER BY created_at, id LIMIT 24",
            (task_id,),
        ))
    except sqlite3.OperationalError:
        qrel_rows = []
    for r in qrel_rows:
        add_edge(
            _node_id("Question", r["from_question_id"]), _node_id("Question", r["to_question_id"]),
            "question_relation",
            {
                "kind": r["relation"], "label": r["short_label"],
                "rationale": r["rationale"] or "",
                "source_analysis_id": r["source_analysis_id"],
                "via": "question_relations",
            },
        )

    for r in ans_rows:
        a_nid = _node_id("Answer", r["id"])
        add_edge(_node_id("Question", r["question_id"]), a_nid, "answered_by",
                 {"via": "answers.question_id"})
        if r["supersedes_answer_id"]:
            add_edge(_node_id("Answer", r["supersedes_answer_id"]), a_nid, "supersedes",
                     {"via": "answers.supersedes_answer_id"})

    for r in ana_rows:
        add_edge(_node_id("Answer", r["answer_id"]), _node_id("Analysis", r["id"]), "analyzed_by",
                 {"via": "analyses.answer_id"})
        if r["candidate_set_id"]:
            add_edge(_node_id("Analysis", r["id"]), _node_id("CandidateSet", r["candidate_set_id"]),
                     "generated_next", {"via": "analyses.candidate_set_id"})

    produced_seen: set[tuple[str, str]] = set()
    for r in info_rows:
        aid = info_analysis_id.get(r["ref_id"])
        if not aid:
            continue
        key = (aid, r["info_node_id"])
        if key in produced_seen:
            continue
        produced_seen.add(key)
        add_edge(_node_id("Analysis", aid), _node_id("InfoNode", r["info_node_id"]), "produced",
                 {"via": "info_node_versions.created_by_analysis_id/task_info_references.created_by_analysis_id or source_refs.answer_id"})

    ordered_nodes = [nodes[nid] for nid in node_order]
    branch_views = []
    for br in branch_rows:
        active = next(
            (r for r in q_rows if r["branch_id"] == br["id"] and r["status"] == "ACTIVE"), None
        )
        branch_views.append({
            "branch_id": br["id"], "parent_branch_id": br["parent_branch_id"],
            "origin_kind": br["origin_kind"], "origin_question_id": br["origin_question_id"],
            "origin_analysis_id": br["origin_analysis_id"], "origin_candidate_id": br["origin_candidate_id"],
            "label": br["label"], "angle_tag": br["angle_tag"], "status": br["status"],
            "revision": int(br["revision"]), "created_at": br["created_at"],
            "active_question_id": active["id"] if active is not None else None,
            "question_count": sum(1 for r in q_rows if r["branch_id"] == br["id"]),
            "answered_count": sum(
                1 for r in q_rows if r["branch_id"] == br["id"] and r["status"] == "ANSWERED"
            ),
        })
    return {
        "projection_version": "graph.v2",
        "generated_at": now_iso(),
        "task_id": task_id,
        "workspace_id": workspace_id,
        "task": {
            "task_id": task_id, "workspace_id": workspace_id,
            "head_question": task_row["head_question"], "status": task_row["status"],
            "revision": int(task_row["revision"]),
            "graph_revision": int(task_row["graph_revision"] or 0),
            "compat_mode": task_row["compat_mode"],
            "current_question_id": current_question_id,
            "active_candidate_set_id": active_candidate_set_id,
            "pending_answer_id": task_row["pending_answer_id"],
            "pending_analysis_id": task_row["pending_analysis_id"],
        },
        "branches": branch_views,
        "conflicts": all_conflicts,
        "meta": {
            "node_count": len(ordered_nodes), "edge_count": len(edges),
            "node_types": list(NODE_TYPES),
            "relation_types": dict(RELATION_TYPES),
        },
        "nodes": ordered_nodes,
        "edges": edges,
    }
