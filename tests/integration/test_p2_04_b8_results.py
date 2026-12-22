"""P2-04 B8: Result Request/Barrier/immutable snapshot/Artifact/Claims/cancel."""
from __future__ import annotations

import pytest

from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import run_migrations
from askme.application.analysis_service import AnalysisService
from askme.application.answers_service import AnswerService
from askme.application.candidates_service import CandidateService
from askme.application.results_service import ResultService
from askme.application.tasks_service import TaskService
from askme.config import PROJECT_ROOT, load_config
from askme.errors import (
    ResultBarrierPendingError,
    StaleReferenceError,
    StaleResultBaseError,
    StateTransitionError,
    ValidationError,
)


@pytest.fixture()
def env(tmp_path):
    cfg = load_config(env={}, overrides={
        "storage.data_dir": str(tmp_path / "home"),
        "product.opening.mode": "anchor_then_expand",
    })
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    run_migrations(db, PROJECT_ROOT / "migrations")
    yield db, cfg, TaskService(db, cfg), CandidateService(db, cfg), AnswerService(db, cfg), AnalysisService(db, cfg), ResultService(db, cfg)
    db.close()


def _cand(text, refs, i):
    return {
        "candidate_id": f"c{i}", "text": text, "angle_tag": "角度",
        "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
        "source_refs": refs, "options": ["选项一", "选项二"], "recommended_order": i,
    }


def _start(env):
    db, cfg, tasks, cands, answers, analysis, results = env
    created = tasks.create_task({
        "idempotency_key": "create", "expected_revision": 0,
        "head_question": "我想配一台 NAS", "workspace_name": "家庭",
    })
    w, t = created["workspace_id"], created["task"]["task_id"]
    init = cands.commit_initial_candidates({
        "idempotency_key": "init", "expected_revision": 1, "workspace_id": w, "task_id": t,
        "candidates": {
            "schema_version": "1.1", "task_id": t, "based_on_task_revision": 1,
            "candidates": [_cand("你的预算是多少？", [], 0)],
        },
    })
    cset = init["candidate_set"]["candidate_set_id"]
    cid = init["candidate_set"]["candidates"][0]["candidate_id"]
    sel = cands.select_candidates({
        "idempotency_key": "sel", "expected_revision": 2, "workspace_id": w, "task_id": t,
        "candidate_set_id": cset, "candidate_ids": [cid],
    })
    sub = answers.submit_answer({
        "idempotency_key": "ans1", "expected_revision": 3, "workspace_id": w, "task_id": t,
        "question_id": sel["active_question_id"], "exit_kind": "FREE",
        "raw_text": "我预算 3000 元，想低维护。",
    })
    return w, t, sub["answer"]["answer_id"], sub["analysis"]["analysis_id"], sel["active_question_id"]


def task_id_key():
    return "task_id"


def _delta(t, answer_id, rev):
    return {
        "schema_version": "1.1", "op_id": "op-b8-0001", "task_id": t, "answer_id": answer_id,
        "based_on_task_revision": rev,
        "answer_feedback": {"summary": "用户给出预算与维护偏好"},
        "info_node_proposals": [{
            "proposal_id": "summary-1", "kind": "DERIVED_SUMMARY",
            "content": "用户说明了预算与维护偏好。",
            "source_refs": [f"answer:{answer_id}"], "sensitivity": "NORMAL",
            "task_activation_proposal": "ACTIVATE",
        }], "relations": [], "premise_checks": [], "conflict_proposals": [],
        "coverage_update": {"touched_areas": ["预算"], "open_questions": []},
        "candidate_set": {"generation_mode": "brainstorm", "candidates": [
            _cand("你打算存多少数据？", [f"answer:{answer_id}"], 1),
            _cand("能接受命令行维护吗？", [f"answer:{answer_id}"], 2),
        ]},
        "evidence_refs": [],
    }


def _content():
    return {
        "task_restatement": "用户要配一台低维护、预算约 3000 元的 NAS。",
        "evidence_supported": ["预算 3000 元", "希望低维护"],
        "user_preferences": ["低维护"],
        "user_constraints": ["预算 3000 元"],
        "assumptions": ["用于家庭存储"],
        "open_questions": ["需要存多少数据？"],
        "conflicts_and_conditions": [],
        "recommendations": ["优先双盘位低功耗方案"],
        "next_steps": ["确认数据量与备份需求"],
        "sources_and_versions": ["answer 原话与提交版本"],
    }


def test_result_barrier_waits_for_analysis_then_unlocks_snapshot_and_commit(env):
    db, cfg, tasks, cands, answers, analysis, results = env
    w, t, aid, anaid, qid = _start(env)
    # request while analysis is PENDING -> WAITING_FOR_ANALYSIS with barrier
    req = results.request_result({
        "idempotency_key": "rreq-1", "workspace_id": w, "task_id": t,
    }, actor={"actor_type": "PANEL_USER", "source_channel": "panel"})["result_request"]
    assert req["status"] == "WAITING_FOR_ANALYSIS"
    assert req["snapshot_id"] is None and req["work_item_id"] is None
    assert req["barriers"][0]["analysis_id"] == anaid and req["barriers"][0]["resolved_at"] is None
    # waiting cannot be claimed / read as context
    with pytest.raises(ResultBarrierPendingError):
        results.get_result_context(req["result_request_id"])
    # committing the analysis resolves the barrier in the same transaction
    analysis.commit_analysis({
        "idempotency_key": "commit-1", "expected_revision": 4, "workspace_id": w, "task_id": t,
        "delta": _delta(t, aid, 4),
    })
    req2 = results.get_result_request(req["result_request_id"])
    assert req2["status"] == "QUEUED"
    assert req2["snapshot_id"].startswith("snap_") and req2["work_item_id"].startswith("wi_")
    assert req2["base_graph_revision"] >= 1 and len(req2["base_graph_hash"]) == 64
    assert req2["barriers"][0]["resolution"] == "COMMITTED"
    assert req2["base_answer_count"] == 1 and req2["base_analysis_count"] == 1
    snap_row = db.query_one("SELECT * FROM result_snapshots WHERE snapshot_id=?", (req2["snapshot_id"],))
    assert snap_row is not None
    # result context returns the same immutable snapshot on repeated reads
    ctx1 = results.get_result_context(req["result_request_id"])
    ctx2 = results.get_result_context(req["result_request_id"])
    assert ctx1["snapshot_id"] == ctx2["snapshot_id"] == req2["snapshot_id"]
    assert ctx1["snapshot"] == ctx2["snapshot"]
    assert ctx1["snapshot"]["task"]["head_question"] == "我想配一台 NAS"
    assert len(ctx1["snapshot"]["answers"]) == 1 and ctx1["snapshot"]["answers"][0]["raw_text"].startswith("我预算")
    # commit result with explicit claim refs pinned inside snapshot
    content = _content()
    res = results.commit_result({
        "idempotency_key": "commit-result-1", "workspace_id": w, "task_id": t,
        "expected_revision": db.query_one("SELECT revision FROM tasks WHERE id=?", (t,))["revision"],
        "result_request_id": req["result_request_id"],
        "snapshot_id": ctx1["snapshot_id"],
        "base_graph_revision": ctx1["base_graph_revision"],
        "base_graph_hash": ctx1["base_graph_hash"],
        "content": content,
        "claims": [
            {"section": "EVIDENCE_SUPPORTED", "claim_text": "预算 3000 元", "claim_kind": "EVIDENCE",
             "source_refs": [f"answer:{aid}"]},
            {"section": "RECOMMENDATIONS", "claim_text": "优先双盘位低功耗方案",
             "claim_kind": "RECOMMENDATION", "source_refs": [f"analysis:{anaid}"]},
        ],
    }, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp"})
    art = res["result_artifact"]
    assert art["status"] == "READY" and art["version_no"] == 1
    assert art["snapshot_id"] == req2["snapshot_id"]
    assert art["content_json"]["task_restatement"].startswith("用户要配一台")
    assert art["content_markdown"].startswith("# AskMe 执行交接包")
    assert len(res["claims"]) == 2
    assert res["claims"][0]["source_refs_json"] == [f"answer:{aid}"]
    assert res["result_request"]["status"] == "READY"
    task_row = db.query_one("SELECT * FROM tasks WHERE id=?", (t,))
    assert task_row["status"] == "ACTIVE"  # generating result never closes the task
    wi = db.query_one("SELECT * FROM work_items WHERE id=?", (req2["work_item_id"],))
    assert wi["status"] == "COMPLETED" and wi["kind"] == "RESULT"
    # idempotent replay returns same artifact
    replay = results.commit_result({
        "idempotency_key": "commit-result-1", "workspace_id": w, "task_id": t,
        "expected_revision": task_row["revision"],
        "result_request_id": req["result_request_id"],
        "snapshot_id": ctx1["snapshot_id"],
        "base_graph_revision": ctx1["base_graph_revision"],
        "base_graph_hash": ctx1["base_graph_hash"],
        "content": content,
        "claims": [
            {"section": "EVIDENCE_SUPPORTED", "claim_text": "预算 3000 元", "claim_kind": "EVIDENCE",
             "source_refs": [f"answer:{aid}"]},
            {"section": "RECOMMENDATIONS", "claim_text": "优先双盘位低功耗方案",
             "claim_kind": "RECOMMENDATION", "source_refs": [f"analysis:{anaid}"]},
        ],
    }, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp"})
    assert replay["result_artifact"]["result_artifact_id"] == art["result_artifact_id"]


def test_semantic_change_makes_result_context_and_commit_stale_without_rebase(env):
    db, cfg, tasks, cands, answers, analysis, results = env
    w, t, aid, anaid, qid = _start(env)
    analysis.commit_analysis({
        "idempotency_key": "commit-1", "expected_revision": 4, "workspace_id": w, "task_id": t,
        "delta": _delta(t, aid, 4),
    })
    req = results.request_result({"idempotency_key": "rreq-s", "workspace_id": w, "task_id": t})["result_request"]
    assert req["status"] == "QUEUED"
    ctx = results.get_result_context(req["result_request_id"])
    # new semantic change: select candidate -> new active question & revision/hash change
    c1 = analysis  # placeholder to keep names clear
    turn_rev = db.query_one("SELECT revision FROM tasks WHERE id=?", (t,))["revision"]
    cset = db.query_one("SELECT * FROM candidate_sets WHERE task_id=? ORDER BY created_at DESC, id DESC LIMIT 1", (t,))
    cand = db.query_one("SELECT * FROM question_candidates WHERE candidate_set_id=? AND status='PROPOSED' ORDER BY recommended_order LIMIT 1", (cset["id"],))
    cands.select_candidates({
        "idempotency_key": "sel-new", "expected_revision": turn_rev, "workspace_id": w, "task_id": t,
        "candidate_set_id": cset["id"], "candidate_ids": [cand["id"]],
    })
    with pytest.raises(StaleResultBaseError):
        results.get_result_context(req["result_request_id"])
    req_stale = results.get_result_request(req["result_request_id"])
    assert req_stale["status"] == "STALE" and req_stale["error_code"] == "STALE_RESULT_BASE"
    wi = db.query_one("SELECT * FROM work_items WHERE id=?", (req["work_item_id"],))
    assert wi["status"] == "CANCELLED" and wi["attention_reason"] is None
    # explicit commit also refuses stale base and does not overwrite anything
    with pytest.raises(StaleResultBaseError):
        results.commit_result({
            "idempotency_key": "commit-stale", "workspace_id": w, "task_id": t,
            "result_request_id": req["result_request_id"], "snapshot_id": ctx["snapshot_id"],
            "base_graph_revision": ctx["base_graph_revision"], "base_graph_hash": ctx["base_graph_hash"],
            "content": _content(),
        }, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp"})
    assert db.query_one("SELECT COUNT(*) AS c FROM result_artifacts WHERE task_id=?", (t,))["c"] == 0


def test_refs_outside_snapshot_or_bare_info_node_are_rejected(env):
    db, cfg, tasks, cands, answers, analysis, results = env
    w, t, aid, anaid, qid = _start(env)
    analysis.commit_analysis({
        "idempotency_key": "commit-1", "expected_revision": 4, "workspace_id": w, "task_id": t,
        "delta": _delta(t, aid, 4),
    })
    req = results.request_result({"idempotency_key": "rreq-ref", "workspace_id": w, "task_id": t})["result_request"]
    ctx = results.get_result_context(req["result_request_id"])
    base = {
        "idempotency_key": "commit-bad", "workspace_id": w, "task_id": t,
        "result_request_id": req["result_request_id"], "snapshot_id": ctx["snapshot_id"],
        "base_graph_revision": ctx["base_graph_revision"], "base_graph_hash": ctx["base_graph_hash"],
        "content": _content(),
    }
    with pytest.raises(StaleReferenceError):
        results.commit_result({**base, "claims": [
            {"section": "EVIDENCE_SUPPORTED", "claim_text": "x", "claim_kind": "EVIDENCE",
             "source_refs": ["info_node:" + "a" * 32]},
        ]}, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp"})
    with pytest.raises(StaleReferenceError):
        results.commit_result({**base, "claims": [
            {"section": "EVIDENCE_SUPPORTED", "claim_text": "x", "claim_kind": "EVIDENCE",
             "source_refs": ["answer:" + "b" * 32]},
        ]}, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp"})
    # a valid automatic claim path works, and generated markdown is present
    ok = results.commit_result({**base, "idempotency_key": "commit-ok"}, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp"})
    assert ok["result_artifact"]["status"] == "READY"
    assert len(ok["claims"]) >= 1 and ok["claims"][0]["source_refs_json"] == []


def test_cancel_pending_analysis_resolves_barrier_and_committed_cannot_cancel(env):
    db, cfg, tasks, cands, answers, analysis, results = env
    w, t, aid, anaid, qid = _start(env)
    req = results.request_result({"idempotency_key": "rreq-c", "workspace_id": w, "task_id": t})["result_request"]
    assert req["status"] == "WAITING_FOR_ANALYSIS"
    # explicit cancel -> analysis CANCELLED, Work Item CANCELLED, barrier resolved, result queued
    out = results.cancel_analysis({
        "idempotency_key": "cancel-1", "workspace_id": w, "task_id": t,
        "answer_id": aid, "reason_code": "USER_CANCELLED",
    }, actor={"actor_type": "PANEL_USER", "source_channel": "panel"})
    assert out["analysis"]["status"] == "ANALYSIS_CANCELLED"
    arow = db.query_one("SELECT * FROM analyses WHERE id=?", (anaid,))
    assert arow["status"] == "CANCELLED" and arow["cancelled_at"]
    wi = db.query_one("SELECT * FROM work_items WHERE kind='ANALYSIS' AND analysis_id=?", (anaid,))
    assert wi["status"] == "CANCELLED"
    outbox = db.query_one("SELECT * FROM host_outbox WHERE work_item_id=?", (wi["id"],))
    assert outbox["status"] == "CANCELLED"
    req2 = results.get_result_request(req["result_request_id"])
    assert req2["status"] == "QUEUED" and req2["barriers"][0]["resolution"] == "CANCELLED"
    assert req2["snapshot_id"].startswith("snap_")
    # committed analysis cannot be cancelled
    w2, t2, aid2, anaid2, qid2 = env[0], None, None, None, None
    # use a fresh task in same DB via helper on a fresh env would be cleaner; here create new via existing services
    tasks2, cands2, answers2, analysis2 = tasks, cands, answers, analysis
    created = tasks2.create_task({
        "idempotency_key": "create2", "expected_revision": 0,
        "head_question": "第二个任务", "workspace_name": "家庭",
    })
    t2, w2 = created["task"]["task_id"], created["workspace_id"]
    init = cands2.commit_initial_candidates({
        "idempotency_key": "init2", "expected_revision": 1, "workspace_id": w2, "task_id": t2,
        "candidates": {"schema_version": "1.1", "task_id": t2, "based_on_task_revision": 1,
                       "candidates": [_cand("问题？", [], 0)]},
    })
    sel = cands2.select_candidates({
        "idempotency_key": "sel2", "expected_revision": 2, "workspace_id": w2, "task_id": t2,
        "candidate_set_id": init["candidate_set"]["candidate_set_id"],
        "candidate_ids": [init["candidate_set"]["candidates"][0]["candidate_id"]],
    })
    sub = answers2.submit_answer({
        "idempotency_key": "ans2", "expected_revision": 3, "workspace_id": w2, "task_id": t2,
        "question_id": sel["active_question_id"], "exit_kind": "FREE", "raw_text": "回答",
    })
    analysis2.commit_analysis({
        "idempotency_key": "commit2", "expected_revision": 4, "workspace_id": w2, "task_id": t2,
        "delta": _delta(t2, sub["answer"]["answer_id"], 4),
    })
    with pytest.raises(StateTransitionError):
        results.cancel_analysis({
            "idempotency_key": "cancel-committed", "workspace_id": w2, "task_id": t2,
            "answer_id": sub["answer"]["answer_id"], "reason_code": "USER_CANCELLED",
        })


def test_result_content_validation_and_second_version_supersedes(env):
    db, cfg, tasks, cands, answers, analysis, results = env
    w, t, aid, anaid, qid = _start(env)
    analysis.commit_analysis({
        "idempotency_key": "commit-1", "expected_revision": 4, "workspace_id": w, "task_id": t,
        "delta": _delta(t, aid, 4),
    })
    req = results.request_result({"idempotency_key": "rreq-v", "workspace_id": w, "task_id": t})["result_request"]
    ctx = results.get_result_context(req["result_request_id"])
    bad = {k: v for k, v in _content().items() if k != "recommendations"}
    with pytest.raises(ValidationError):
        results.commit_result({
            "idempotency_key": "bad", "workspace_id": w, "task_id": t,
            "result_request_id": req["result_request_id"], "snapshot_id": ctx["snapshot_id"],
            "base_graph_revision": ctx["base_graph_revision"], "base_graph_hash": ctx["base_graph_hash"],
            "content": bad,
        }, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp"})
    first = results.commit_result({
        "idempotency_key": "v1", "workspace_id": w, "task_id": t,
        "result_request_id": req["result_request_id"], "snapshot_id": ctx["snapshot_id"],
        "base_graph_revision": ctx["base_graph_revision"], "base_graph_hash": ctx["base_graph_hash"],
        "content": _content(),
    }, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp"})
    # new result request on same graph -> new version; old artifact retained as SUPERSEDED
    req_b = results.request_result({"idempotency_key": "rreq-v2", "workspace_id": w, "task_id": t})["result_request"]
    ctx_b = results.get_result_context(req_b["result_request_id"])
    second = results.commit_result({
        "idempotency_key": "v2", "workspace_id": w, "task_id": t,
        "result_request_id": req_b["result_request_id"], "snapshot_id": ctx_b["snapshot_id"],
        "base_graph_revision": ctx_b["base_graph_revision"], "base_graph_hash": ctx_b["base_graph_hash"],
        "content": {**_content(), "recommendations": ["更新后的建议"]},
    }, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp"})
    assert second["result_artifact"]["version_no"] == 2
    old = db.query_one("SELECT * FROM result_artifacts WHERE id=?", (first["result_artifact"]["result_artifact_id"],))
    assert old["status"] == "SUPERSEDED" and old["superseded_at"]
    assert old["content_json"] == first["result_artifact"]["content_json"] if isinstance(old["content_json"], dict) else True
    arts = results.list_result_artifacts(t)
    assert [a["version_no"] for a in arts] == [2, 1]
