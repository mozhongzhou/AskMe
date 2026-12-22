import json

import pytest

from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import run_migrations
from askme.application.candidates_service import CandidateService
from askme.application.tasks_service import TaskService
from askme.config import PROJECT_ROOT, load_config
from askme.errors import StateTransitionError, StaleRevisionError, ValidationError


@pytest.fixture()
def env(tmp_path):
    cfg = load_config(env={}, overrides={"storage.data_dir": str(tmp_path / "home")})
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    run_migrations(db, PROJECT_ROOT / "migrations")
    yield db, cfg, TaskService(db, cfg), CandidateService(db, cfg)
    db.close()


def _doc(task_id, revision, n=1, **kwargs):
    cands = []
    for i in range(n):
        cands.append({
            "candidate_id": f"c{i}",
            "text": f"问题 {i}：你的目标是什么？",
            "angle_tag": f"角度{i}",
            "why_asked": {"purpose": "澄清", "wanted_info": "目标", "helps_with": "后续问题"},
            "source_refs": kwargs.get("refs", []),
            **({"options": ["A", "B"]} if i == 0 else {}),
        })
    return {
        "schema_version": "1.1",
        "task_id": task_id,
        "based_on_task_revision": revision,
        "candidates": cands,
    }


def _create(tasks, **extra):
    req = {
        "schema_version": "1.0",
        "idempotency_key": "create-1",
        "expected_revision": 0,
        "head_question": "我想配一台 NAS",
        **extra,
    }
    return tasks.create_task(req)


def test_create_task_defaults_events_and_idempotency(env):
    db, cfg, tasks, cands = env
    res = _create(tasks, workspace_name="家庭")
    assert res["workspace_created"] is True
    task = res["task"]
    assert task["status"] == "CREATED" and task["revision"] == 1
    assert task["policy_id"] == "general-balanced" and task["policy_version"] == "1.0.0"
    assert len(task["config_hash"]) == 64
    assert task["current_question"] is None and task["pending_analysis"] is None
    assert task["counts"] == {"open_candidate_sets": 0, "info_nodes": 0, "open_conflicts": 0, "todos_pending": 0}
    assert res["turn"] == {"state": "NEEDS_INITIAL_CANDIDATES", "next_expected_action": "commit_initial_candidates"}
    assert res["provisional_settings"]["product.opening.mode"] == {"value": "anchor_then_expand", "provisional": True}
    # replay
    again = _create(tasks, workspace_name="家庭")
    assert again == res
    rows = db.query("SELECT event_type FROM events ORDER BY task_seq")
    assert [r["event_type"] for r in rows] == ["WorkspaceCreated", "TaskCreated", "PolicyBound"]
    # replay did not add events
    assert len(db.query("SELECT * FROM events")) == 3
    # get_task and list
    got = tasks.get_task(workspace_id=res["workspace_id"], task_id=task["task_id"])
    assert got["task"]["task_id"] == task["task_id"]
    listed = tasks.list_tasks(workspace_id=res["workspace_id"])
    assert len(listed["tasks"]) == 1 and listed["tasks"][0]["has_pending_analysis"] is False
    assert tasks.list_workspaces()["workspaces"][0]["workspace_id"] == res["workspace_id"]


def test_create_task_policy_not_found(env):
    db, cfg, tasks, cands = env
    with pytest.raises(Exception) as ei:
        _create(tasks, policy_id="unknown-policy")
    assert ei.value.code == "POLICY_NOT_FOUND"


def test_initial_candidates_modes_and_duplicates(env):
    db, cfg, tasks, cands = env
    created = _create(tasks)
    task_id = created["task"]["task_id"]
    ws_id = created["workspace_id"]
    # anchor mode: 2 candidates rejected
    with pytest.raises(ValidationError):
        cands.commit_initial_candidates({
            "idempotency_key": "init-bad", "expected_revision": 1,
            "workspace_id": ws_id, "task_id": task_id,
            "candidates": _doc(task_id, 1, n=2),
        })
    # opening_set + size 2 accepted via task override
    created2 = _create(tasks, idempotency_key="create-2", opening_mode="opening_set")
    t2 = created2["task"]["task_id"]
    w2 = created2["workspace_id"]
    assert created2["provisional_settings"]["product.opening.mode"]["value"] == "opening_set"
    res = cands.commit_initial_candidates({
        "idempotency_key": "init-1", "expected_revision": 1,
        "workspace_id": w2, "task_id": t2,
        "candidates": _doc(t2, 1, n=2),
    })
    assert res["candidate_set"]["status"] == "PROPOSED"
    assert len(res["candidate_set"]["candidates"]) == 2
    assert res["turn"] == {"state": "READY_FOR_SELECTION", "next_expected_action": "select_candidates"}
    assert db.query_one("SELECT revision FROM tasks WHERE id=?", (t2,))["revision"] == 2
    # duplicate text rejected
    created3 = _create(tasks, idempotency_key="create-3", workspace_name="x")
    t3, w3 = created3["task"]["task_id"], created3["workspace_id"]
    doc = _doc(t3, 1, n=2)
    doc["candidates"][1]["text"] = "  " + doc["candidates"][0]["text"] + " "
    with pytest.raises(ValidationError):
        cands.commit_initial_candidates({
            "idempotency_key": "init-dup", "expected_revision": 1,
            "workspace_id": w3, "task_id": t3, "candidates": doc,
        })


def test_select_partial_and_queue(env):
    db, cfg, tasks, cands = env
    created = _create(tasks, opening_mode="opening_set")
    t, w = created["task"]["task_id"], created["workspace_id"]
    init = cands.commit_initial_candidates({
        "idempotency_key": "init", "expected_revision": 1, "workspace_id": w, "task_id": t,
        "candidates": _doc(t, 1, n=3),
    })
    cset_id = init["candidate_set"]["candidate_set_id"]
    cids = [c["candidate_id"] for c in init["candidate_set"]["candidates"]]
    # select two of three (allowed in multi regardless of selection_mode)
    sel = cands.select_candidates({
        "idempotency_key": "sel", "expected_revision": 2, "workspace_id": w, "task_id": t,
        "candidate_set_id": cset_id, "candidate_ids": cids[:2],
    })
    assert sel["candidate_set"]["status"] == "PARTIALLY_SELECTED"
    assert len(sel["question_nodes"]) == 2
    statuses = [q["status"] for q in sel["question_nodes"]]
    assert statuses == ["ACTIVE", "ACTIVE"]
    assert len(sel["branches"]) == 2
    assert sel["active_question_id"] == sel["question_nodes"][0]["question_id"]
    assert sel["turn"] == {"state": "QUESTION_ACTIVE", "next_expected_action": "submit_answer"}
    task = tasks.get_task(workspace_id=w, task_id=t)["task"]
    assert task["status"] == "ACTIVE" and task["active_candidate_set_id"] is None
    # replay same idempotency returns identical
    again = cands.select_candidates({
        "idempotency_key": "sel", "expected_revision": 2, "workspace_id": w, "task_id": t,
        "candidate_set_id": cset_id, "candidate_ids": cids[:2],
    })
    assert again == sel
    # stale revision
    with pytest.raises(StaleRevisionError):
        cands.select_candidates({
            "idempotency_key": "sel-2", "expected_revision": 2, "workspace_id": w, "task_id": t,
            "candidate_set_id": cset_id, "candidate_ids": [cids[2]],
        })
    # idempotency conflict
    with pytest.raises(Exception) as ei:
        cands.select_candidates({
            "idempotency_key": "sel", "expected_revision": 3, "workspace_id": w, "task_id": t,
            "candidate_set_id": cset_id, "candidate_ids": cids[:2],
        })
    assert ei.value.code == "IDEMPOTENCY_CONFLICT"


def test_defer_and_select_deferred(env):
    db, cfg, tasks, cands = env
    created = _create(tasks)
    t, w = created["task"]["task_id"], created["workspace_id"]
    init = cands.commit_initial_candidates({
        "idempotency_key": "init", "expected_revision": 1, "workspace_id": w, "task_id": t,
        "candidates": _doc(t, 1, n=1),
    })
    cset_id = init["candidate_set"]["candidate_set_id"]
    deferred = cands.defer_candidates({
        "idempotency_key": "defer", "expected_revision": 2, "workspace_id": w, "task_id": t,
        "candidate_set_id": cset_id, "reason_code": "later",
    })
    assert deferred["candidate_set"]["status"] == "DEFERRED"
    assert deferred["candidate_set"]["candidates"][0]["status"] == "DEFERRED"
    assert deferred["turn"] == {"state": "READY_FOR_SELECTION", "next_expected_action": "select_candidates"}
    cid = deferred["candidate_set"]["candidates"][0]["candidate_id"]
    sel = cands.select_candidates({
        "idempotency_key": "sel-deferred", "expected_revision": 3, "workspace_id": w, "task_id": t,
        "candidate_set_id": cset_id, "candidate_ids": [cid],
    })
    assert sel["candidate_set"]["status"] == "SELECTED"
    assert sel["question_nodes"][0]["status"] == "ACTIVE"
    assert sel["turn"]["state"] == "QUESTION_ACTIVE"


def test_pause_resume_transitions(env):
    db, cfg, tasks, cands = env
    created = _create(tasks)
    t, w = created["task"]["task_id"], created["workspace_id"]
    paused = tasks.pause_task({
        "idempotency_key": "pause", "expected_revision": 1, "workspace_id": w, "task_id": t,
        "reason_code": "USER_PAUSED",
    })
    assert paused["task_status"] == "PAUSED"
    assert paused["turn"] == {"state": "PAUSED", "next_expected_action": "resume_task"}
    with pytest.raises(StateTransitionError):
        tasks.pause_task({
            "idempotency_key": "pause-2", "expected_revision": 2, "workspace_id": w, "task_id": t,
        })
    resumed = tasks.resume_task({
        "idempotency_key": "resume", "expected_revision": 2, "workspace_id": w, "task_id": t,
    })
    assert resumed["task_status"] == "ACTIVE"
    # with no candidate set yet, next action is still commit_initial_candidates
    assert resumed["turn"]["next_expected_action"] == "commit_initial_candidates"


def test_task_not_found_in_other_workspace(env):
    db, cfg, tasks, cands = env
    created = _create(tasks)
    other = _create(tasks, idempotency_key="create-x", workspace_name="other")
    with pytest.raises(Exception) as ei:
        tasks.get_task(workspace_id=other["workspace_id"], task_id=created["task"]["task_id"])
    assert ei.value.code == "TASK_NOT_FOUND"


def test_question_options_are_required_in_strict_mode(monkeypatch):
    monkeypatch.delenv("ASKME_RELAX_OPTIONS_VALIDATION", raising=False)
    from askme.application.candidates_service import _validate_question_options
    from askme.errors import ValidationError
    for bad in ([], ["只有一个"], ["", "空"], ["a", "b", "c", "d", "e", "f"], None):
        try:
            _validate_question_options({"options": bad}, "candidates[0].options")
        except ValidationError:
            pass
        else:
            raise AssertionError(f"options should be rejected: {bad!r}")
    _validate_question_options({"options": ["是的", "不是"]}, "candidates[0].options")
