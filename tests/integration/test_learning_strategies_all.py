"""Parameterized coverage for every pluggable learning-strategy engine."""
from __future__ import annotations

import json

import pytest

from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import run_migrations
from askme.application.analysis_service import AnalysisService
from askme.application.answers_service import AnswerService
from askme.application.candidates_service import CandidateService
from askme.application.context_assembler import ContextAssembler
from askme.application.learning_strategies import STRATEGIES, get_engine
from askme.application.tasks_service import TaskService
from askme.application.tx import UnitOfWork
from askme.config import PROJECT_ROOT, load_config
from askme.timeutil import now_iso

MODES = [
    "adaptive", "prereq_backward", "mastery", "scaffolding", "socratic",
    "feynman_teachback", "paper_3pass", "case_pbl", "project_based",
    "inquiry", "contrastive", "retrieval_spaced", "interleaving",
    "concept_map", "metacognition", "exam_drill",
]


@pytest.fixture()
def env(tmp_path):
    cfg = load_config(env={}, overrides={"storage.data_dir": str(tmp_path / "home")})
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    run_migrations(db, PROJECT_ROOT / "migrations")
    yield db, cfg
    db.close()


def _start(db, cfg):
    tasks, cands, answers = TaskService(db, cfg), CandidateService(db, cfg), AnswerService(db, cfg)
    created = tasks.create_task({
        "idempotency_key": "create", "expected_revision": 0,
        "head_question": "学习目标", "workspace_name": "学习",
    })
    w, t = created["workspace_id"], created["task"]["task_id"]
    init = cands.commit_initial_candidates({
        "idempotency_key": "init", "expected_revision": 1, "workspace_id": w, "task_id": t,
        "candidates": {"schema_version": "1.1", "task_id": t, "based_on_task_revision": 1,
                       "candidates": [{"candidate_id": "c1", "text": "先学会什么？", "angle_tag": "基础",
                                       "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
                                       "source_refs": [], "options": ["选项一", "选项二"]}]},
    })
    cset = init["candidate_set"]["candidate_set_id"]
    cid = init["candidate_set"]["candidates"][0]["candidate_id"]
    sel = cands.select_candidates({
        "idempotency_key": "sel", "expected_revision": 2, "workspace_id": w, "task_id": t,
        "candidate_set_id": cset, "candidate_ids": [cid],
    })
    qid = sel["active_question_id"]
    answers.submit_answer({
        "idempotency_key": "ans", "expected_revision": 3, "workspace_id": w, "task_id": t,
        "question_id": qid, "exit_kind": "FREE", "raw_text": "我的回答",
    })
    uow = UnitOfWork(db)
    with uow.transaction():
        uow.execute(
            "INSERT OR REPLACE INTO question_learning_states(question_id, task_id, verdict, next_move, note, updated_at) "
            "VALUES (?,?,?,?,?,?)",
            (qid, t, "NOT_YET", "CONTINUE", "初始", now_iso()),
        )
    return uow, w, t, qid


@pytest.mark.parametrize("strategy_id", MODES)
def test_engine_roundtrip_and_serialization(env, strategy_id):
    db, cfg = env
    uow, w, t, qid = _start(db, cfg)
    engine = get_engine(strategy_id)
    assert engine.strategy_id == strategy_id
    with uow.transaction():
        uow.execute(
            "INSERT OR REPLACE INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?)",
            (t, "learning.strategy", json.dumps(strategy_id), now_iso()),
        )
    for verdict in ("NOT_YET", "PARTIAL", "MASTERED", "UNKNOWN"):
        signal = {"verdict": verdict, "next_move": "CONTINUE", "note": f"测试 {verdict}"}
        if strategy_id == "exam_drill":
            signal["error_tag"] = "CALC" if verdict == "NOT_YET" else "NONE"
        with uow.transaction():
            engine.on_analysis(uow, t, qid, signal, {}, now_iso())
        cs = engine.context_state(uow, t)
        plan = engine.plan(uow, t)
        json.dumps(cs, ensure_ascii=False)
        json.dumps(plan, ensure_ascii=False)
        assert plan["strategy_id"] == strategy_id
        assert isinstance(plan.get("items"), list)
        summary = plan["summary"]
        assert isinstance(summary.get("chips"), list) and summary["chips"]
        specs = summary.get("chip_specs")
        assert isinstance(specs, list) and specs
        for spec in specs:
            assert isinstance(spec["key"], str) and spec["key"]
            assert isinstance(spec["params"], dict)
            assert isinstance(spec["text"], str) and spec["text"]
        rec = plan.get("recommendation")
        if rec is not None:
            assert rec.get("reason_code"), strategy_id


def test_mastery_threshold_and_scaffolding_socratic_boundaries(env):
    db, cfg = env
    uow, w, t, qid = _start(db, cfg)
    mastery = get_engine("mastery")
    with uow.transaction():
        mastery.on_analysis(uow, t, qid, {"verdict": "MASTERED", "next_move": "CONTINUE"}, {}, now_iso())
    row = uow.query_one("SELECT * FROM question_learning_states WHERE question_id=?", (qid,))
    assert json.loads(row["strategy_data_json"])["mastered_effective"] is False
    assert row["next_move"] == "REVIEW"
    with uow.transaction():
        mastery.on_analysis(uow, t, qid, {"verdict": "MASTERED", "next_move": "CONTINUE"}, {}, now_iso())
    data = json.loads(uow.query_one("SELECT strategy_data_json FROM question_learning_states WHERE question_id=?", (qid,))["strategy_data_json"])
    assert data["mastered_effective"] is True and data["attempts"] == 2

    # reset state row for scaffolding / socratic
    with uow.transaction():
        uow.execute("UPDATE question_learning_states SET strategy_data_json=NULL WHERE question_id=?", (qid,))
    sc = get_engine("scaffolding")
    for expected in (1, 2, 3, 3):
        with uow.transaction():
            sc.on_analysis(uow, t, qid, {"verdict": "NOT_YET", "next_move": "CONTINUE"}, {}, now_iso())
        assert json.loads(uow.query_one("SELECT strategy_data_json FROM question_learning_states WHERE question_id=?", (qid,))["strategy_data_json"])["hint_level"] == expected
    with uow.transaction():
        sc.on_analysis(uow, t, qid, {"verdict": "MASTERED", "next_move": "CONTINUE"}, {}, now_iso())
    assert json.loads(uow.query_one("SELECT strategy_data_json FROM question_learning_states WHERE question_id=?", (qid,))["strategy_data_json"])["hint_level"] == 0

    with uow.transaction():
        uow.execute("UPDATE question_learning_states SET strategy_data_json=NULL WHERE question_id=?", (qid,))
    soc = get_engine("socratic")
    for i in range(3):
        with uow.transaction():
            soc.on_analysis(uow, t, qid, {"verdict": "NOT_YET", "next_move": "CONTINUE"}, {}, now_iso())
    assert uow.query_one("SELECT next_move FROM question_learning_states WHERE question_id=?", (qid,))["next_move"] == "HINT"
    with uow.transaction():
        soc.on_analysis(uow, t, qid, {"verdict": "MASTERED", "next_move": "CONTINUE"}, {}, now_iso())
    assert json.loads(uow.query_one("SELECT strategy_data_json FROM question_learning_states WHERE question_id=?", (qid,))["strategy_data_json"])["probe_depth"] == 0


def test_paper_stage_retrieval_interval_exam_errors_metacognition(env):
    db, cfg = env
    uow, w, t, qid = _start(db, cfg)
    paper = get_engine("paper_3pass")
    for _ in range(5):
        with uow.transaction():
            paper.on_analysis(uow, t, qid, {"verdict": "MASTERED", "next_move": "CONTINUE"}, {}, now_iso())
    state = json.loads(uow.query_one("SELECT state_json FROM task_learning_states WHERE task_id=?", (t,))["state_json"])
    assert state["pass_stage"] == 2  # capped at third pass

    ret = get_engine("retrieval_spaced")
    intervals = []
    for _ in range(8):
        with uow.transaction():
            ret.on_analysis(uow, t, qid, {"verdict": "MASTERED", "next_move": "CONTINUE"}, {}, now_iso())
        d = json.loads(uow.query_one("SELECT strategy_data_json FROM question_learning_states WHERE question_id=?", (qid,))["strategy_data_json"])
        intervals.append(d["review_interval_days"])
    assert intervals[0] == 1 and max(intervals) <= ret.MAX_INTERVAL and intervals == sorted(intervals)
    with uow.transaction():
        ret.on_analysis(uow, t, qid, {"verdict": "NOT_YET", "next_move": "REVIEW"}, {}, now_iso())
    d = json.loads(uow.query_one("SELECT strategy_data_json FROM question_learning_states WHERE question_id=?", (qid,))["strategy_data_json"])
    assert d["review_interval_days"] == 1 and d["lapses"] >= 1

    exam = get_engine("exam_drill")
    with uow.transaction():
        exam.on_analysis(uow, t, qid, {"verdict": "NOT_YET", "next_move": "REVIEW", "error_tag": "CALC"}, {}, now_iso())
    with uow.transaction():
        exam.on_analysis(uow, t, qid, {"verdict": "NOT_YET", "next_move": "REVIEW", "error_tag": "CONCEPT"}, {}, now_iso())
    cs = exam.context_state(uow, t)
    assert cs["error_counts"]["CALC"] == 1 and cs["error_counts"]["CONCEPT"] == 1
    with uow.transaction():
        exam.on_analysis(uow, t, qid, {"verdict": "MASTERED", "next_move": "CONTINUE", "error_tag": "CONCEPT"}, {}, now_iso())
    assert exam.context_state(uow, t)["error_counts"]["CALC"] == 1

    meta = get_engine("metacognition")
    phases = []
    for _ in range(4):
        phases.append(meta.context_state(uow, t)["next_phase"])
        with uow.transaction():
            meta.on_analysis(uow, t, qid, {"verdict": "UNKNOWN", "next_move": "CONTINUE"}, {}, now_iso())
    assert len(set(phases)) == 4
