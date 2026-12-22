"""P2-04 B4: Work Item state machine, atomic delivery and revision/CAS tests."""
from __future__ import annotations

from datetime import timedelta
import json

import jsonschema
import pytest

from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import run_migrations
from askme.application.analysis_service import AnalysisService
from askme.application.answers_service import AnswerService
from askme.application.candidates_service import CandidateService
from askme.application.context_assembler import ContextAssembler
from askme.application.tasks_service import TaskService
from askme.application.work_items_service import WorkItemService, work_item_view
from askme.config import PROJECT_ROOT, load_config
from askme.ids import new_id
from askme.errors import (
    StaleBranchRevisionError,
    StaleQuestionRevisionError,
    StateTransitionError,
    ValidationError,
    WorkItemCancelledError,
)
from askme.timeutil import parse_iso, utcnow


@pytest.fixture()
def env(tmp_path):
    cfg = load_config(env={}, overrides={"storage.data_dir": str(tmp_path / "home")})
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    run_migrations(db, PROJECT_ROOT / "migrations")
    yield (
        db, cfg, TaskService(db, cfg), CandidateService(db, cfg),
        AnswerService(db, cfg), AnalysisService(db, cfg), ContextAssembler(db, cfg),
        WorkItemService(db, cfg),
    )
    db.close()


def _initial_doc(task_id, revision):
    return {
        "schema_version": "1.1", "task_id": task_id, "based_on_task_revision": revision,
        "candidates": [{
            "candidate_id": "c1", "text": "你的预算是多少？", "angle_tag": "约束",
            "why_asked": {"purpose": "确定约束", "wanted_info": "预算", "helps_with": "缩小方案"},
            "source_refs": [],
        }],
    }


def _cand(text, refs, i):
    return {
        "candidate_id": f"cand{i}", "text": text, "angle_tag": "角度",
        "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
        "source_refs": refs, "options": ["选项一", "选项二"], "recommended_order": i,
    }


def _start(env, *, answer=True):
    db, cfg, tasks, cands, answers, analysis, context, wis = env
    created = tasks.create_task({
        "idempotency_key": "create", "expected_revision": 0,
        "head_question": "我想配一台 NAS", "workspace_name": "家庭",
    })
    w, t = created["workspace_id"], created["task"]["task_id"]
    init = cands.commit_initial_candidates({
        "idempotency_key": "init", "expected_revision": 1, "workspace_id": w, "task_id": t,
        "candidates": _initial_doc(t, 1),
    })
    cset = init["candidate_set"]["candidate_set_id"]
    cid = init["candidate_set"]["candidates"][0]["candidate_id"]
    sel = cands.select_candidates({
        "idempotency_key": "sel", "expected_revision": 2, "workspace_id": w, "task_id": t,
        "candidate_set_id": cset, "candidate_ids": [cid],
    })
    qid = sel["active_question_id"]
    if not answer:
        return w, t, qid, None, None, sel
    sub = answers.submit_answer({
        "idempotency_key": "ans1", "expected_revision": 3, "workspace_id": w, "task_id": t,
        "question_id": qid, "exit_kind": "FREE", "raw_text": "我预算 3000 元，想低维护。",
    })
    row = db.query_one("SELECT * FROM work_items WHERE kind='ANALYSIS' AND answer_id=?", (sub["answer"]["answer_id"],))
    sub = dict(sub)
    sub["work_item"] = work_item_view(row)
    return w, t, qid, sub["answer"]["answer_id"], sub, sel


def _binding(db, w, t, key="binding-one"):
    now = "2026-12-19T00:00:00.000Z"
    bid = "bind_" + ("a" if key == "binding-one" else "b") * 32
    db.execute(
        "INSERT INTO host_bindings(id, workspace_id, task_id, profile_name, profile_home_hash, session_key, "
        "surface, role, status, binding_epoch, created_at, last_seen_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        (bid, w, t, "demo", "a" * 64, key, "local", "PRIMARY", "ACTIVE", 1, now, now),
    )
    return bid


def _delta(task_id, answer_id, rev, **extra):
    doc = {
        "schema_version": "1.1", "op_id": "op-b4-0001", "task_id": task_id, "answer_id": answer_id,
        "based_on_task_revision": rev,
        "answer_feedback": {"summary": "用户给出预算与维护偏好"},
        "info_node_proposals": [{
            "proposal_id": "summary-1", "kind": "DERIVED_SUMMARY",
            "content": "用户说明了预算与维护偏好。",
            "source_refs": [f"answer:{answer_id}"], "sensitivity": "NORMAL",
            "task_activation_proposal": "ACTIVATE",
        }],
        "relations": [], "premise_checks": [], "conflict_proposals": [],
        "coverage_update": {"touched_areas": ["预算"], "open_questions": []},
        "candidate_set": {"generation_mode": "brainstorm", "candidates": [
            _cand("你打算存多少数据？", [f"answer:{answer_id}"], 1),
            _cand("能接受命令行维护吗？", [f"answer:{answer_id}"], 2),
        ]},
        "evidence_refs": [],
    }
    doc.update(extra)
    return doc


def test_submit_answer_creates_work_item_outbox_and_baselines(env):
    db, cfg, tasks, cands, answers, analysis, context, wis = env
    w, t, qid, aid, sub, _ = _start(env)
    wi = sub["work_item"]
    assert wi["status"] == "OPEN"
    assert wi["kind"] == "ANALYSIS"
    assert wi["delivery_attempt_count"] == 0 and wi["claim_attempt_count"] == 0
    assert wi["base_task_revision"] == 4
    assert wi["base_graph_revision"] == 3
    assert wi["base_branch_revision"] == 4
    assert wi["base_question_revision"] == 2

    row = db.query_one("SELECT * FROM work_items WHERE id=?", (wi["work_item_id"],))
    assert row["analysis_id"] == sub["analysis"]["analysis_id"]
    assert row["answer_id"] == aid
    ana = db.query_one("SELECT * FROM analyses WHERE id=?", (sub["analysis"]["analysis_id"],))
    assert ana["work_item_id"] == wi["work_item_id"]
    assert ana["based_on_branch_revision"] == 4
    assert ana["based_on_question_revision"] == 2
    assert ana["branch_id"] == wi["branch_id"]
    outbox = db.query_one("SELECT * FROM host_outbox WHERE work_item_id=?", (wi["work_item_id"],))
    assert outbox["event_type"] == "ANALYSIS_REQUESTED" and outbox["status"] == "PENDING"
    payload = outbox["payload_json"]
    assert "我预算 3000" not in payload
    task = db.query_one("SELECT * FROM tasks WHERE id=?", (t,))
    assert task["graph_revision"] == 3
    assert db.query_one("SELECT revision FROM interview_branches WHERE id=?", (wi["branch_id"],))["revision"] == 4
    assert db.query_one("SELECT revision FROM question_nodes WHERE id=?", (qid,))["revision"] == 2


def test_claim_only_increments_claim_attempt_and_blocks_double_claim(env):
    db, cfg, tasks, cands, answers, analysis, context, wis = env
    w, t, qid, aid, sub, _ = _start(env)
    wi = sub["work_item"]["work_item_id"]
    bind = _binding(db, w, t)
    t0 = parse_iso(sub["work_item"]["available_at"]) + timedelta(seconds=1)
    before_graph = db.query_one("SELECT graph_revision FROM tasks WHERE id=?", (t,))["graph_revision"]

    claimed = wis.claim(wi, binding_id=bind, now=t0)
    assert claimed["status"] == "CLAIMED"
    assert claimed["claim_attempt_count"] == 1
    assert claimed["delivery_attempt_count"] == 0
    assert claimed["delivery_failure_count"] == 0
    assert claimed["claim_token"]
    assert db.query_one("SELECT claim_token_hash FROM work_items WHERE id=?", (wi,))["claim_token_hash"] != claimed["claim_token"]
    with pytest.raises(StateTransitionError):
        wis.claim(wi, binding_id=bind, now=t0 + timedelta(seconds=1))
    assert db.query_one("SELECT claim_attempt_count, delivery_attempt_count FROM work_items WHERE id=?", (wi,))["claim_attempt_count"] == 1
    assert db.query_one("SELECT graph_revision FROM tasks WHERE id=?", (t,))["graph_revision"] == before_graph


def test_delivered_updates_work_item_outbox_and_attempt_atomically(env):
    db, cfg, tasks, cands, answers, analysis, context, wis = env
    w, t, qid, aid, sub, _ = _start(env)
    wi = sub["work_item"]["work_item_id"]
    bind = _binding(db, w, t)
    t0 = parse_iso(sub["work_item"]["available_at"]) + timedelta(seconds=1)
    claimed = wis.claim(wi, binding_id=bind, now=t0)
    token = claimed["claim_token"]
    with pytest.raises(StateTransitionError):
        wis.mark_delivered(wi, claim_token="wrong-token", binding_id=bind, now=t0 + timedelta(seconds=1))

    delivered = wis.mark_delivered(wi, claim_token=token, binding_id=bind, now=t0 + timedelta(seconds=1))
    assert delivered["status"] == "DELIVERED"
    assert delivered["delivery_attempt_count"] == 1
    assert delivered["delivery_failure_count"] == 0
    assert delivered["claimed_by_binding_id"] is None and delivered["lease_expires_at"] is None
    outbox = db.query_one("SELECT * FROM host_outbox WHERE work_item_id=?", (wi,))
    assert outbox["status"] == "DELIVERED" and outbox["delivery_attempt_count"] == 1
    attempts = db.query("SELECT * FROM host_delivery_attempts WHERE work_item_id=?", (wi,))
    assert len(attempts) == 1 and attempts[0]["result"] == "ACCEPTED"
    assert attempts[0]["delivery_attempt_count_after"] == 1
    assert attempts[0]["delivery_failure_count_after"] == 0
    assert db.query_one("SELECT graph_revision FROM tasks WHERE id=?", (t,))["graph_revision"] == 3


def test_delivery_failures_retry_then_delivery_exhausted(env):
    db, cfg, tasks, cands, answers, analysis, context, wis = env
    w, t, qid, aid, sub, _ = _start(env)
    wi = sub["work_item"]["work_item_id"]
    bind = _binding(db, w, t)
    now = parse_iso(sub["work_item"]["available_at"]) + timedelta(seconds=1)
    for i in range(5):
        claimed = wis.claim(wi, binding_id=bind, now=now)
        failed = wis.mark_delivery_failed(
            wi, claim_token=claimed["claim_token"], binding_id=bind,
            error_code="INJECT_FAILED", error_message="host unavailable",
            now=now + timedelta(seconds=1),
        )
        if i < 4:
            assert failed["status"] == "RETRYABLE"
            assert failed["attention_reason"] is None
            next_avail = parse_iso(failed["available_at"])
            now = next_avail + timedelta(seconds=1)
        else:
            assert failed["status"] == "NEEDS_ATTENTION"
            assert failed["attention_reason"] == "DELIVERY_EXHAUSTED"
    row = db.query_one("SELECT * FROM work_items WHERE id=?", (wi,))
    assert row["delivery_attempt_count"] == 5 and row["delivery_failure_count"] == 5
    assert db.query_one("SELECT COUNT(*) AS c FROM host_delivery_attempts WHERE work_item_id=? AND result='REJECTED'", (wi,))["c"] == 5
    assert db.query_one("SELECT status FROM host_outbox WHERE work_item_id=?", (wi,))["status"] == "NEEDS_ATTENTION"
    assert db.query_one("SELECT graph_revision FROM tasks WHERE id=?", (t,))["graph_revision"] == 3


def test_four_successes_then_fifth_failure_is_attempts_exhausted_not_retryable(env):
    db, cfg, tasks, cands, answers, analysis, context, wis = env
    w, t, qid, aid, sub, _ = _start(env)
    wi = sub["work_item"]["work_item_id"]
    bind = _binding(db, w, t)
    now = parse_iso(sub["work_item"]["available_at"]) + timedelta(seconds=1)
    for i in range(4):
        claimed = wis.claim(wi, binding_id=bind, now=now)
        deliv = wis.mark_delivered(
            wi, claim_token=claimed["claim_token"], binding_id=bind,
            now=now + timedelta(seconds=1), redelivery_after_seconds=10,
        )
        assert deliv["status"] == "DELIVERED"
        expired = wis.enqueue_expired_delivered(now=now + timedelta(seconds=20))
        assert len(expired) == 1 and expired[0]["status"] == "RETRYABLE"
        now = parse_iso(expired[0]["available_at"]) + timedelta(seconds=1)
    assert db.query_one("SELECT delivery_attempt_count FROM work_items WHERE id=?", (wi,))["delivery_attempt_count"] == 4
    claimed = wis.claim(wi, binding_id=bind, now=now)
    failed = wis.mark_delivery_failed(
        wi, claim_token=claimed["claim_token"], binding_id=bind,
        error_code="INJECT_FALSE", error_message="queue rejected",
        now=now + timedelta(seconds=1),
    )
    assert failed["status"] == "NEEDS_ATTENTION"
    assert failed["attention_reason"] == "DELIVERY_ATTEMPTS_EXHAUSTED"
    assert failed["delivery_attempt_count"] == 5 and failed["delivery_failure_count"] == 1
    assert failed["status"] != "RETRYABLE"


def test_claim_lease_recovery_does_not_consume_delivery_and_stalls(env):
    db, cfg, tasks, cands, answers, analysis, context, wis = env
    w, t, qid, aid, sub, _ = _start(env)
    wi = sub["work_item"]["work_item_id"]
    bind = _binding(db, w, t)
    now = parse_iso(sub["work_item"]["available_at"]) + timedelta(seconds=1)
    for i in range(5):
        claimed = wis.claim(wi, binding_id=bind, now=now, lease_seconds=30)
        recovered = wis.recover_expired_claims(now=now + timedelta(seconds=31))
        assert len(recovered) == 1
        if i < 4:
            assert recovered[0]["status"] == "RETRYABLE"
            assert recovered[0]["claim_recovery_count"] == i + 1
            assert recovered[0]["delivery_attempt_count"] == 0
            assert recovered[0]["delivery_failure_count"] == 0
            now = parse_iso(recovered[0]["available_at"]) + timedelta(seconds=1)
        else:
            assert recovered[0]["status"] == "NEEDS_ATTENTION"
            assert recovered[0]["attention_reason"] == "CLAIM_STALLED"
    row = db.query_one("SELECT * FROM work_items WHERE id=?", (wi,))
    assert row["claim_attempt_count"] == 5 and row["claim_recovery_count"] == 5
    assert row["delivery_attempt_count"] == 0 and row["delivery_failure_count"] == 0
    assert db.query_one("SELECT status FROM host_outbox WHERE work_item_id=?", (wi,))["status"] == "NEEDS_ATTENTION"


def test_fifth_success_stays_delivered_until_redelivery_then_attempts_exhausted(env):
    db, cfg, tasks, cands, answers, analysis, context, wis = env
    w, t, qid, aid, sub, _ = _start(env)
    wi = sub["work_item"]["work_item_id"]
    bind = _binding(db, w, t)
    now = parse_iso(sub["work_item"]["available_at"]) + timedelta(seconds=1)
    for i in range(5):
        claimed = wis.claim(wi, binding_id=bind, now=now)
        delivered = wis.mark_delivered(
            wi, claim_token=claimed["claim_token"], binding_id=bind,
            now=now + timedelta(seconds=1), redelivery_after_seconds=10,
        )
        assert delivered["status"] == "DELIVERED"
        if i < 4:
            expired = wis.enqueue_expired_delivered(now=now + timedelta(seconds=20))
            now = parse_iso(expired[0]["available_at"]) + timedelta(seconds=1)
    assert db.query_one("SELECT delivery_attempt_count, status, attention_reason FROM work_items WHERE id=?", (wi,))["attention_reason"] is None
    exhausted = wis.enqueue_expired_delivered(now=now + timedelta(seconds=20))
    assert len(exhausted) == 1
    assert exhausted[0]["status"] == "NEEDS_ATTENTION"
    assert exhausted[0]["attention_reason"] == "DELIVERY_ATTEMPTS_EXHAUSTED"


def test_commit_analysis_completes_work_item_and_outbox_and_is_idempotent(env):
    db, cfg, tasks, cands, answers, analysis, context, wis = env
    w, t, qid, aid, sub, _ = _start(env)
    wi = sub["work_item"]
    delta = _delta(
        t, aid, 4,
        work_item_id=wi["work_item_id"],
        based_on_branch_revision=wi["base_branch_revision"],
        based_on_question_revision=wi["base_question_revision"],
    )
    res = analysis.commit_analysis({
        "idempotency_key": "b4-commit", "expected_revision": 4,
        "workspace_id": w, "task_id": t, "delta": delta,
    })
    assert res["work_item"]["status"] == "COMPLETED"
    row = db.query_one("SELECT * FROM work_items WHERE id=?", (wi["work_item_id"],))
    assert row["status"] == "COMPLETED" and row["completed_at"] is not None
    assert db.query_one("SELECT status FROM host_outbox WHERE work_item_id=?", (wi["work_item_id"],))["status"] == "COMPLETED"
    ana = db.query_one("SELECT * FROM analyses WHERE id=?", (sub["analysis"]["analysis_id"],))
    assert ana["status"] == "COMMITTED" and ana["work_item_id"] == wi["work_item_id"]
    assert db.query_one("SELECT graph_revision FROM tasks WHERE id=?", (t,))["graph_revision"] == 4
    assert db.query_one("SELECT revision FROM interview_branches WHERE id=?", (wi["branch_id"],))["revision"] == 5
    # replay same request is idempotent and creates no extra rows
    count_events = db.query_one("SELECT COUNT(*) AS c FROM events")["c"]
    count_nodes = db.query_one("SELECT COUNT(*) AS c FROM info_nodes")["c"]
    again = analysis.commit_analysis({
        "idempotency_key": "b4-commit", "expected_revision": 4,
        "workspace_id": w, "task_id": t, "delta": delta,
    })
    assert again == res
    assert db.query_one("SELECT COUNT(*) AS c FROM events")["c"] == count_events
    assert db.query_one("SELECT COUNT(*) AS c FROM info_nodes")["c"] == count_nodes


def test_cancelled_work_item_rejects_late_analysis_commit(env):
    db, cfg, tasks, cands, answers, analysis, context, wis = env
    w, t, qid, aid, sub, _ = _start(env)
    wi = sub["work_item"]["work_item_id"]
    cancelled = wis.cancel(wi, reason="USER_ABANDONED")
    assert cancelled["status"] == "CANCELLED"
    assert db.query_one("SELECT status FROM host_outbox WHERE work_item_id=?", (wi,))["status"] == "CANCELLED"
    with pytest.raises(WorkItemCancelledError) as ei:
        analysis.commit_analysis({
            "idempotency_key": "b4-cancelled-commit", "expected_revision": 4,
            "workspace_id": w, "task_id": t, "delta": _delta(t, aid, 4),
        })
    assert ei.value.code == "WORK_ITEM_CANCELLED"
    assert db.query_one("SELECT COUNT(*) AS c FROM info_nodes")["c"] == 0
    assert db.query_one("SELECT status FROM analyses WHERE answer_id=?", (aid,))["status"] != "COMMITTED"
    assert db.query_one("SELECT graph_revision FROM tasks WHERE id=?", (t,))["graph_revision"] == 3


def test_branch_and_question_cas_errors_and_stale_analysis_base(env):
    db, cfg, tasks, cands, answers, analysis, context, wis = env
    # First make a task and reach ACTIVE question without answering.
    w, t, qid, _, _, sel = _start(env, answer=False)
    branch_id = db.query_one("SELECT branch_id FROM question_nodes WHERE id=?", (qid,))["branch_id"]
    branch_rev = db.query_one("SELECT revision FROM interview_branches WHERE id=?", (branch_id,))["revision"]
    q_rev = db.query_one("SELECT revision FROM question_nodes WHERE id=?", (qid,))["revision"]

    with pytest.raises(StaleBranchRevisionError):
        answers.submit_answer({
            "idempotency_key": "bad-branch", "expected_revision": 3, "workspace_id": w, "task_id": t,
            "question_id": qid, "exit_kind": "FREE", "raw_text": "预算 3000",
            "expected_branch_revision": branch_rev + 99,
        })
    with pytest.raises(StaleQuestionRevisionError):
        answers.submit_answer({
            "idempotency_key": "bad-question", "expected_revision": 3, "workspace_id": w, "task_id": t,
            "question_id": qid, "exit_kind": "FREE", "raw_text": "预算 3000",
            "expected_branch_revision": branch_rev,
            "expected_question_revision": q_rev + 99,
        })
    sub = answers.submit_answer({
        "idempotency_key": "good-b4-ans", "expected_revision": 3, "workspace_id": w, "task_id": t,
        "question_id": qid, "exit_kind": "FREE", "raw_text": "预算 3000",
        "expected_branch_revision": branch_rev, "expected_question_revision": q_rev,
    })
    wi_row = db.query_one("SELECT * FROM work_items WHERE kind='ANALYSIS' AND answer_id=?", (sub["answer"]["answer_id"],))
    wi = work_item_view(wi_row)
    bad_delta = _delta(
        t, sub["answer"]["answer_id"], 4,
        based_on_branch_revision=wi["base_branch_revision"] + 99,
        based_on_question_revision=wi["base_question_revision"],
    )
    with pytest.raises(StaleBranchRevisionError):
        analysis.commit_analysis({
            "idempotency_key": "bad-analysis-branch", "expected_revision": 4,
            "workspace_id": w, "task_id": t, "delta": bad_delta,
        })
    assert db.query_one("SELECT COUNT(*) AS c FROM info_nodes")["c"] == 0
    good_delta = _delta(
        t, sub["answer"]["answer_id"], 4,
        based_on_branch_revision=wi["base_branch_revision"],
        based_on_question_revision=wi["base_question_revision"],
    )
    res = analysis.commit_analysis({
        "idempotency_key": "good-analysis-after-cas", "expected_revision": 4,
        "workspace_id": w, "task_id": t, "delta": good_delta,
    })
    assert res["analysis"]["status"] == "ANALYSIS_COMMITTED"


def test_context_supports_branch_work_item_and_work_item_terminal_flag(env):
    db, cfg, tasks, cands, answers, analysis, context, wis = env
    w, t, qid, aid, sub, _ = _start(env)
    wi = sub["work_item"]
    pkt = context.build(
        workspace_id=w, task_id=t, purpose="work_item",
        work_item_id=wi["work_item_id"],
    )
    assert pkt["purpose"] == "work_item"
    assert pkt["graph_revision"] == wi["base_graph_revision"]
    assert len(pkt["graph_hash"]) == 64
    assert pkt["branch"]["branch_id"] == wi["branch_id"]
    assert pkt["work_item"]["work_item_id"] == wi["work_item_id"]
    assert pkt["work_item"]["status"] == "OPEN"
    assert pkt["work_item"]["is_terminal"] is False
    # branch filter returns branch coverage (empty) and does not leak task coverage
    branch_pkt = context.build(workspace_id=w, task_id=t, purpose="branch", branch_id=wi["branch_id"])
    assert branch_pkt["branch"]["branch_id"] == wi["branch_id"]
    assert branch_pkt["coverage"] == {"touched_areas": [], "open_questions": []}
    with pytest.raises(ValidationError):
        context.build(workspace_id=w, task_id=t, branch_id="br_" + "f" * 32)

    analysis.commit_analysis({
        "idempotency_key": "b4-context-commit", "expected_revision": 4,
        "workspace_id": w, "task_id": t,
        "delta": _delta(
            t, aid, 4, based_on_branch_revision=wi["base_branch_revision"],
            based_on_question_revision=wi["base_question_revision"],
        ),
    })
    pkt_done = context.build(workspace_id=w, task_id=t, purpose="work_item", work_item_id=wi["work_item_id"])
    assert pkt_done["work_item"]["status"] == "COMPLETED"
    assert pkt_done["work_item"]["is_terminal"] is True
    assert pkt_done["work_item"]["delivery_attempt_count"] == 0
    assert "我预算 3000" not in str(pkt_done["work_item"])
    assert pkt_done["coverage"]["touched_areas"] == ["预算"]
    branch_done = context.build(workspace_id=w, task_id=t, purpose="branch", branch_id=wi["branch_id"])
    assert branch_done["coverage"]["touched_areas"] == ["预算"]


def test_graph_hash_is_stable_across_work_item_runtime_changes(env):
    db, cfg, tasks, cands, answers, analysis, context, wis = env
    w, t, qid, aid, sub, _ = _start(env)
    wi = sub["work_item"]
    bind = _binding(db, w, t)
    before = context.build(workspace_id=w, task_id=t)["graph_hash"]
    now = parse_iso(wi["available_at"]) + timedelta(seconds=1)
    claimed = wis.claim(wi["work_item_id"], binding_id=bind, now=now)
    assert context.build(workspace_id=w, task_id=t)["graph_hash"] == before
    wis.mark_delivered(wi["work_item_id"], claim_token=claimed["claim_token"], binding_id=bind,
                       now=now + timedelta(seconds=1))
    assert context.build(workspace_id=w, task_id=t)["graph_hash"] == before
    after_commit = analysis.commit_analysis({
        "idempotency_key": "b4-hash-commit", "expected_revision": 4,
        "workspace_id": w, "task_id": t,
        "delta": _delta(t, aid, 4, based_on_branch_revision=wi["base_branch_revision"],
                        based_on_question_revision=wi["base_question_revision"]),
    })
    after = context.build(workspace_id=w, task_id=t)["graph_hash"]
    assert after != before and len(after) == 64
    assert after_commit["work_item"]["status"] == "COMPLETED"


def test_outbox_payload_matches_host_outbox_contract(env):
    db, cfg, tasks, cands, answers, analysis, context, wis = env
    w, t, qid, aid, sub, _ = _start(env)
    row = db.query_one("SELECT * FROM host_outbox WHERE work_item_id=?", (sub["work_item"]["work_item_id"],))
    schema = json.loads((PROJECT_ROOT / "schemas" / "host-outbox.v1.schema.json").read_text(encoding="utf-8"))
    payload = json.loads(row["payload_json"])
    jsonschema.validate(payload, schema["properties"]["payload_json"])
    assert payload["work_item_kind"] == "ANALYSIS" and payload["task_id"] == t
    assert "raw_text" not in payload and "我预算 3000" not in json.dumps(payload, ensure_ascii=False)


def test_derived_question_gets_parent_question_id(env):
    db, cfg, tasks, cands, answers, analysis, context, wis = env
    w, t, qid, aid, sub, _ = _start(env)
    wi = sub["work_item"]
    res = analysis.commit_analysis({
        "idempotency_key": "b4-parent-commit", "expected_revision": 4,
        "workspace_id": w, "task_id": t,
        "delta": _delta(t, aid, 4, based_on_branch_revision=wi["base_branch_revision"],
                        based_on_question_revision=wi["base_question_revision"]),
    })
    cset = res["candidate_set"]
    cset_id = cset["candidate_set_id"]
    new_cid = cset["candidates"][0]["candidate_id"]
    sel = cands.select_candidates({
        "idempotency_key": "b4-parent-select", "expected_revision": 5,
        "workspace_id": w, "task_id": t,
        "candidate_set_id": cset_id, "candidate_ids": [new_cid],
    })
    new_qid = sel["question_nodes"][0]["question_id"]
    row = db.query_one("SELECT parent_question_id FROM question_nodes WHERE id=?", (new_qid,))
    assert row["parent_question_id"] == qid
    ev = db.query_one(
        "SELECT payload_json FROM events WHERE task_id=? AND event_type='QuestionActivated' "
        "ORDER BY task_seq DESC LIMIT 1", (t,)
    )
    assert json.loads(ev["payload_json"])["parent_question_id"] == qid
    # initial questions keep NULL parent (existing initial question)
    qrow = db.query_one("SELECT parent_question_id FROM question_nodes WHERE id=?", (qid,))
    assert qrow["parent_question_id"] is None


def test_outbox_projection_never_resurrects_cancelled_epoch_row(env):
    db, cfg, tasks, cands, answers, analysis, context, wis = env
    w, t, qid, aid, sub, _ = _start(env)
    wi = sub["work_item"]["work_item_id"]
    bind = _binding(db, w, t)
    old = db.query_one("SELECT * FROM host_outbox WHERE work_item_id=?", (wi,))
    now = "2026-12-19T00:00:00.000Z"
    db.execute("UPDATE host_outbox SET status='CANCELLED', updated_at=? WHERE id=?", (now, old["id"]))
    new_outbox_id = new_id("outbox")
    db.execute(
        "INSERT INTO host_outbox(id, event_id, task_id, branch_id, work_item_id, binding_id, binding_epoch, "
        "event_type, payload_json, status, delivery_attempt_count, available_at, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,'ANALYSIS_REQUESTED',?,'PENDING',0,?,?,?)",
        (new_outbox_id, new_id("evt"), t, old["branch_id"], wi, bind, 2,
         old["payload_json"], now, now, now),
    )
    t0 = parse_iso(sub["work_item"]["available_at"]) + timedelta(seconds=1)
    claimed = wis.claim(wi, binding_id=bind, binding_epoch=2, now=t0)
    delivered = wis.mark_delivered(
        wi, claim_token=claimed["claim_token"], binding_id=bind, binding_epoch=2,
        now=t0 + timedelta(seconds=1),
    )
    assert delivered["status"] == "DELIVERED"
    old_after = db.query_one("SELECT status FROM host_outbox WHERE id=?", (old["id"],))
    new_after = db.query_one("SELECT status FROM host_outbox WHERE id=?", (new_outbox_id,))
    assert old_after["status"] == "CANCELLED"
    assert new_after["status"] == "DELIVERED"


def test_graph_hash_matches_graph_revision_semantic_scope(env):
    db, cfg, tasks, cands, answers, analysis, context, wis = env
    created = tasks.create_task({
        "idempotency_key": "hash-create", "expected_revision": 0,
        "head_question": "hash scope", "workspace_name": "hash",
    })
    w, t = created["workspace_id"], created["task"]["task_id"]
    p0 = context.build(workspace_id=w, task_id=t)
    assert p0["graph_revision"] == 1
    init = cands.commit_initial_candidates({
        "idempotency_key": "hash-init", "expected_revision": 1, "workspace_id": w, "task_id": t,
        "candidates": _initial_doc(t, 1),
    })
    assert context.build(workspace_id=w, task_id=t)["graph_hash"] == p0["graph_hash"]
    assert context.build(workspace_id=w, task_id=t)["graph_revision"] == 1
    cset_id = init["candidate_set"]["candidate_set_id"]
    cid = init["candidate_set"]["candidates"][0]["candidate_id"]
    # defer_candidates must bump branch revision but not graph revision/hash
    branch_id = db.query_one("SELECT branch_id FROM candidate_sets WHERE id=?", (cset_id,))["branch_id"]
    branch_before = db.query_one("SELECT revision FROM interview_branches WHERE id=?", (branch_id,))["revision"]
    cands.defer_candidates({
        "idempotency_key": "hash-defer", "expected_revision": 2,
        "workspace_id": w, "task_id": t, "candidate_set_id": cset_id, "candidate_ids": [cid],
    })
    p1 = context.build(workspace_id=w, task_id=t)
    assert p1["graph_hash"] == p0["graph_hash"] and p1["graph_revision"] == 1
    branch_after = db.query_one("SELECT revision FROM interview_branches WHERE id=?", (branch_id,))["revision"]
    assert branch_after == branch_before + 1
    # pause/resume changes task revision/status only; graph revision/hash stay pinned
    tasks.pause_task({"idempotency_key": "hash-pause", "expected_revision": 3, "workspace_id": w, "task_id": t})
    tasks.resume_task({"idempotency_key": "hash-resume", "expected_revision": 4, "workspace_id": w, "task_id": t})
    p2 = context.build(workspace_id=w, task_id=t)
    assert p2["graph_hash"] == p0["graph_hash"] and p2["graph_revision"] == 1
    # semantic question activation bumps graph_revision and changes graph_hash
    # (create a fresh selectable candidate set path via normal service is covered elsewhere;
    #  here verify graph_hash includes semantic node content by direct question insert is avoided.)


def test_reset_attention_requires_explicit_reset_and_restarts_budget(env):
    db, cfg, tasks, cands, answers, analysis, context, wis = env
    w, t, qid, aid, sub, _ = _start(env)
    wi = sub["work_item"]["work_item_id"]
    bind = _binding(db, w, t)
    now = parse_iso(sub["work_item"]["available_at"]) + timedelta(seconds=1)
    for i in range(5):
        claimed = wis.claim(wi, binding_id=bind, now=now)
        failed = wis.mark_delivery_failed(
            wi, claim_token=claimed["claim_token"], binding_id=bind,
            error_code="INJECT_FAILED", error_message="x", now=now + timedelta(seconds=1),
        )
        if i < 4:
            now = parse_iso(failed["available_at"]) + timedelta(seconds=1)
    with pytest.raises(StateTransitionError):
        wis.mark_delivered(wi, claim_token="x", binding_id=bind, now=now + timedelta(seconds=2))
    reset = wis.reset_attention(wi, now=now + timedelta(seconds=10))
    assert reset["status"] == "RETRYABLE"
    assert reset["attention_reason"] is None
    assert reset["delivery_attempt_count"] == 0 and reset["delivery_failure_count"] == 0
    assert db.query_one("SELECT status FROM host_outbox WHERE work_item_id=?", (wi,))["status"] == "RETRYABLE"
    # can be claimed again after explicit reset
    again = wis.claim(wi, binding_id=bind, now=now + timedelta(seconds=11))
    assert again["status"] == "CLAIMED"
