"""P2-04 B6: index switch, multi-branch domain, feature flag and LEGACY_READ_ONLY."""
from __future__ import annotations

import json

import pytest

from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import run_migrations
from askme.application.analysis_service import AnalysisService
from askme.application.answers_service import AnswerService
from askme.application.branches_service import (
    list_branches,
    reconcile_task_compat_mode,
)
from askme.application.candidates_service import CandidateService
from askme.application.export_service import ExportService
from askme.application.tasks_service import TaskService
from askme.config import PROJECT_ROOT, load_config
from askme.errors import LegacyReadOnlyError
from askme.application.tx import UnitOfWork


def _cfg(tmp_path, flag=True):
    cfg = load_config(env={}, overrides={
        "storage.data_dir": str(tmp_path / "home"),
        "product.opening.mode": "opening_set",
        "product.branch.multi_branch_enabled": flag,
    })
    cfg.ensure_dirs()
    return cfg


@pytest.fixture()
def env(tmp_path):
    cfg = _cfg(tmp_path, True)
    db = Database(cfg.db_path)
    run_migrations(db, PROJECT_ROOT / "migrations")
    yield db, cfg
    db.close()


def _candidates(task_id, revision, n=3):
    return {
        "schema_version": "1.1", "task_id": task_id, "based_on_task_revision": revision,
        "candidates": [
            {
                "candidate_id": f"c{i}", "text": f"方向{i}的问题是什么？", "angle_tag": f"A{i}",
                "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
                "source_refs": [], "options": ["选项一", "选项二"], "recommended_order": i,
            } for i in range(n)
        ],
    }


def _create_init(cands, tasks, *, n=3):
    created = tasks.create_task({
        "idempotency_key": "create", "expected_revision": 0,
        "head_question": "我想配一台 NAS", "workspace_name": "家庭",
    })
    t, w = created["task"]["task_id"], created["workspace_id"]
    init = cands.commit_initial_candidates({
        "idempotency_key": "init", "expected_revision": 1, "workspace_id": w, "task_id": t,
        "candidates": _candidates(t, 1, n),
    })
    return w, t, init["candidate_set"]["candidate_set_id"], [c["candidate_id"] for c in init["candidate_set"]["candidates"]]


def _delta(task_id, answer_id, rev, *, op="op-b6-0001"):
    return {
        "schema_version": "1.1", "op_id": op, "task_id": task_id, "answer_id": answer_id,
        "based_on_task_revision": rev,
        "answer_feedback": {"summary": "用户给出偏好"},
        "info_node_proposals": [{
            "proposal_id": "summary-1", "kind": "DERIVED_SUMMARY",
            "content": "用户说明了预算与维护偏好。",
            "source_refs": [f"answer:{answer_id}"], "sensitivity": "NORMAL",
            "task_activation_proposal": "ACTIVATE",
        }],
        "relations": [], "premise_checks": [], "conflict_proposals": [],
        "coverage_update": {"touched_areas": ["预算"], "open_questions": []},
        "candidate_set": {"generation_mode": "brainstorm", "candidates": [
            {
                "candidate_id": "b1", "text": ("关于预算上限还想确认什么？" if op.endswith("a1") else "关于维护频率还想确认什么？"), "angle_tag": "B1",
                "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
                "source_refs": [f"answer:{answer_id}"], "options": ["选项一", "选项二"], "recommended_order": 1,
            },
            {
                "candidate_id": "b2", "text": ("如果预算不够打算怎么取舍？" if op.endswith("a1") else "如果维护太麻烦会怎么处理？"), "angle_tag": "B2",
                "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
                "source_refs": [f"answer:{answer_id}"], "options": ["选项一", "选项二"], "recommended_order": 2,
            },
        ]},
        "evidence_refs": [],
    }


def test_b6_migration_switches_index_and_adds_cancelled_analysis(env):
    db, cfg = env
    idx = {r["name"]: r for r in db.query(
        "SELECT name, sql FROM sqlite_master WHERE type='index' AND tbl_name='question_nodes'"
    )}
    assert "ux_question_one_active_per_task" not in idx
    assert "ux_question_one_active_per_branch" in idx
    sql = idx["ux_question_one_active_per_branch"]["sql"]
    assert "branch_id" in sql and "status = 'ACTIVE'" in sql and "branch_id IS NOT NULL" in sql
    analyses_sql = db.query_one(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='analyses'"
    )["sql"]
    assert "'CANCELLED'" in analyses_sql and "cancelled_at" in analyses_sql
    # recreate runs are no-op
    assert run_migrations(db, PROJECT_ROOT / "migrations") == []


def test_multi_select_creates_one_branch_and_active_question_per_direction(env):
    db, cfg = env
    tasks, cands = TaskService(db, cfg), CandidateService(db, cfg)
    w, t, cset, cids = _create_init(cands, tasks, n=3)
    sel = cands.select_candidates({
        "idempotency_key": "sel-all", "expected_revision": 2, "workspace_id": w, "task_id": t,
        "candidate_set_id": cset, "candidate_ids": cids,
    })
    assert [q["status"] for q in sel["question_nodes"]] == ["ACTIVE", "ACTIVE", "ACTIVE"]
    branches = db.query(
        "SELECT * FROM interview_branches WHERE task_id=? ORDER BY created_at, id", (t,)
    )
    assert len(branches) == 3
    assert len({q["branch_id"] for q in sel["question_nodes"]}) == 3
    # each branch has exactly one ACTIVE question
    for br in branches:
        active = db.query(
            "SELECT * FROM question_nodes WHERE branch_id=? AND status='ACTIVE'", (br["id"],)
        )
        assert len(active) == 1
    # Branch-level partial unique index truly rejects a second ACTIVE in one branch
    q = sel["question_nodes"][0]
    with pytest.raises(Exception):
        db.execute(
            "INSERT INTO question_nodes(id, task_id, branch_id, candidate_set_id, source_candidate_id, "
            "generation_mode, queue_position, text, why_purpose, why_wanted_info, why_helps_with, "
            "options_json, status, revision, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("q_" + "f" * 32, t, q["branch_id"], cset, cids[0], "initial", 99, "duplicate",
             "p", "w", "h", "[]", "ACTIVE", 1, "2026-12-19T00:00:00Z"),
        )
    # branches endpoint view is read-only stable and exposes active question per branch
    uow = UnitOfWork(db)
    views = list_branches(uow, t)
    assert len(views) == 3 and all(v["active_question"] for v in views)


def test_two_branches_answer_and_commit_independently_then_child_branch(env):
    db, cfg = env
    tasks, cands = TaskService(db, cfg), CandidateService(db, cfg)
    answers, analysis = AnswerService(db, cfg), AnalysisService(db, cfg)
    w, t, cset, cids = _create_init(cands, tasks, n=2)
    sel = cands.select_candidates({
        "idempotency_key": "sel-2", "expected_revision": 2, "workspace_id": w, "task_id": t,
        "candidate_set_id": cset, "candidate_ids": cids,
    })
    q1, q2 = sel["question_nodes"][0], sel["question_nodes"][1]
    # both branches can have pending answers at the same time
    a1 = answers.submit_answer({
        "idempotency_key": "ans-1", "expected_revision": 3, "workspace_id": w, "task_id": t,
        "question_id": q1["question_id"], "exit_kind": "FREE", "raw_text": "方向一：预算 3000",
    })
    a2 = answers.submit_answer({
        "idempotency_key": "ans-2", "expected_revision": 4, "workspace_id": w, "task_id": t,
        "question_id": q2["question_id"], "exit_kind": "FREE", "raw_text": "方向二：安静低功耗",
    })
    rows = db.query("SELECT * FROM analyses WHERE task_id=? ORDER BY created_at, id", (t,))
    assert len(rows) == 2 and {r["status"] for r in rows} == {"PENDING"}
    # task legacy pointer is a compatibility projection, not a uniqueness gate
    task_row = db.query_one("SELECT * FROM tasks WHERE id=?", (t,))
    assert task_row["compatibility" if False else "pending_analysis_id"] in {r["id"] for r in rows}
    # committing analysis for answer 1 targets answer 1, leaving answer 2 pending
    c1 = analysis.commit_analysis({
        "idempotency_key": "commit-1", "expected_revision": 5, "workspace_id": w, "task_id": t,
        "delta": _delta(t, a1["answer"]["answer_id"], 5, op="op-b6-a1"),
    })
    assert c1["analysis"]["status"] == "ANALYSIS_COMMITTED"
    row2 = db.query_one("SELECT * FROM analyses WHERE answer_id=?", (a2["answer"]["answer_id"],))
    assert row2["status"] == "PENDING"
    # still can commit answer 2 while branch 1 already committed and generated a child branch
    c2 = analysis.commit_analysis({
        "idempotency_key": "commit-2", "expected_revision": 6, "workspace_id": w, "task_id": t,
        "delta": _delta(t, a2["answer"]["answer_id"], 6, op="op-b6-a2"),
    })
    assert c2["analysis"]["status"] == "ANALYSIS_COMMITTED"
    task_row = db.query_one("SELECT * FROM tasks WHERE id=?", (t,))
    assert task_row["pending_analysis_id"] is None and task_row["pending_answer_id"] is None
    # select a generated candidate from branch 1 -> child QUESTION branch with parent links
    cset1 = c1["candidate_set"]
    assert cset1["generation_mode"] == "brainstorm"
    child_cid = cset1["candidates"][0]["candidate_id"]
    sel_child = cands.select_candidates({
        "idempotency_key": "sel-child", "expected_revision": 7, "workspace_id": w, "task_id": t,
        "candidate_set_id": cset1["candidate_set_id"], "candidate_ids": [child_cid],
    })
    child_q = sel_child["question_nodes"][0]
    assert child_q["parent_question_id"] == q1["question_id"]
    child_branch = db.query_one("SELECT * FROM interview_branches WHERE id=?", (child_q["branch_id"],))
    assert child_branch["origin_kind"] == "QUESTION"
    assert child_branch["origin_question_id"] == q1["question_id"]
    assert child_branch["parent_branch_id"] == q1["branch_id"]
    assert child_branch["origin_analysis_id"] == c1["analysis"]["analysis_id"]


def test_flag_off_sets_legacy_read_only_and_reconcile_restores(env, tmp_path):
    db, cfg = env
    tasks, cands = TaskService(db, cfg), CandidateService(db, cfg)
    answers = AnswerService(db, cfg)
    w, t, cset, cids = _create_init(cands, tasks, n=2)
    sel = cands.select_candidates({
        "idempotency_key": "sel", "expected_revision": 2, "workspace_id": w, "task_id": t,
        "candidate_set_id": cset, "candidate_ids": cids,
    })
    q1 = sel["question_nodes"][0]
    # turn the feature flag off (rollback path)
    cfg_off = _cfg(tmp_path, False)
    # a write triggers compat sync -> LEGACY_READ_ONLY and then rejects
    with pytest.raises(LegacyReadOnlyError):
        AnswerService(db, cfg_off).submit_answer({
            "idempotency_key": "ans-blocked", "expected_revision": 3, "workspace_id": w, "task_id": t,
            "question_id": q1["question_id"], "exit_kind": "FREE", "raw_text": "blocked",
        })
    task_row = db.query_one("SELECT * FROM tasks WHERE id=?", (t,))
    assert task_row["compat_mode"] == "LEGACY_READ_ONLY"
    # branch view reports read_only; export still works as a read operation
    views = list_branches(UnitOfWork(db), t)
    assert all(v["read_only"] for v in views)
    exported = ExportService(db, cfg_off).export_task({
        "idempotency_key": "exp-ro", "expected_revision": int(task_row["revision"]),
        "workspace_id": w, "task_id": t, "format": "markdown", "preset": "conclusion",
        "include_raw_quotes": False, "include_evidence": True,
    }, actor={"actor_type": "PANEL_USER", "source_channel": "panel"}, panel_direct=False)
    assert exported["artifact"]["export_artifact_id"].startswith("exp_")
    # flag off reconcile does not reset
    u = UnitOfWork(db)
    with u.transaction():
        r0 = reconcile_task_compat_mode(u, t, cfg_off)
    assert r0["after"] == "LEGACY_READ_ONLY" and not r0["reset"]
    # flag on + reconcile clears to NORMAL and writes work again
    u = UnitOfWork(db)
    with u.transaction():
        r1 = reconcile_task_compat_mode(u, t, cfg)
    assert r1["after"] == "NORMAL" and r1["reset"]
    answers.submit_answer({
        "idempotency_key": "ans-ok", "expected_revision": 3, "workspace_id": w, "task_id": t,
        "question_id": q1["question_id"], "exit_kind": "FREE", "raw_text": "ok",
    })


def test_flag_off_single_branch_keeps_legacy_queue_and_branch_local_activation(env, tmp_path):
    db, cfg_on = env
    cfg = _cfg(tmp_path, False)
    tasks, cands = TaskService(db, cfg), CandidateService(db, cfg)
    answers, analysis = AnswerService(db, cfg), AnalysisService(db, cfg)
    w, t, cset, cids = _create_init(cands, tasks, n=2)
    sel = cands.select_candidates({
        "idempotency_key": "sel-legacy", "expected_revision": 2, "workspace_id": w, "task_id": t,
        "candidate_set_id": cset, "candidate_ids": cids,
    })
    assert [q["status"] for q in sel["question_nodes"]] == ["ACTIVE", "QUEUED"]
    q_active = sel["question_nodes"][0]
    sub = answers.submit_answer({
        "idempotency_key": "ans-hand", "expected_revision": 3, "workspace_id": w, "task_id": t,
        "question_id": q_active["question_id"], "exit_kind": "FREE", "raw_text": "3000 元",
    })
    analysis.commit_analysis({
        "idempotency_key": "commit-hand", "expected_revision": 4, "workspace_id": w, "task_id": t,
        "delta": _delta(t, sub["answer"]["answer_id"], 4, op="op-b6-hand"),
    })
    qs = db.query(
        "SELECT * FROM question_nodes WHERE task_id=? ORDER BY queue_position", (t,)
    )
    assert [q["status"] for q in qs] == ["ANSWERED", "ACTIVE"]
    assert len({q["branch_id"] for q in qs}) == 1
