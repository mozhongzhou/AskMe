"""WP-2A-1: Panel direct answer endpoint tests."""

import json

import pytest
from fastapi.testclient import TestClient

from askme.adapters.http.app import create_app
from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import run_migrations
from askme.application.answers_service import AnswerService
from askme.application.auth_service import AuthService
from askme.application.candidates_service import CandidateService
from askme.application.recovery import doctor_verify
from askme.application.tasks_service import TaskService
from askme.config import PROJECT_ROOT, load_config

RAW_MARKER = "PANEL-RAW-MARKER-7f3a9c"
TABLES = ("answers", "answer_revisions", "analyses", "events", "checkpoints", "idempotency_records")


@pytest.fixture()
def web(tmp_path):
    cfg = load_config(env={}, overrides={"storage.data_dir": str(tmp_path / "home"), "server.port": 18741})
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    run_migrations(db, PROJECT_ROOT / "migrations")
    tasks = TaskService(db, cfg)
    cands = CandidateService(db, cfg)
    answers = AnswerService(db, cfg)
    auth = AuthService(db, cfg.runtime_dir)
    created = tasks.create_task({
        "idempotency_key": "panel-test-create-001", "expected_revision": 0,
        "head_question": "我想配一台 NAS", "workspace_name": "家庭",
        "opening_mode": "opening_set",
    })
    w, t = created["workspace_id"], created["task"]["task_id"]
    doc = {
        "schema_version": "1.1", "task_id": t, "based_on_task_revision": 1,
        "candidates": [{
            "candidate_id": "c1", "text": "预算区间是多少？", "angle_tag": "预算",
            "why_asked": {"purpose": "确定预算边界", "wanted_info": "预算区间", "helps_with": "筛选方案"},
            "options": ["低预算", "高预算"], "source_refs": [],
        }],
    }
    init = cands.commit_initial_candidates({
        "idempotency_key": "panel-test-init-001", "expected_revision": 1,
        "workspace_id": w, "task_id": t, "candidates": doc,
    })
    cset = init["candidate_set"]["candidate_set_id"]
    cid = init["candidate_set"]["candidates"][0]["candidate_id"]
    sel = cands.select_candidates({
        "idempotency_key": "panel-test-select-001", "expected_revision": 2,
        "workspace_id": w, "task_id": t, "candidate_set_id": cset, "candidate_ids": [cid],
    })
    qid = sel["active_question_id"]
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18741") as client:
        yield {
            "client": client, "app": app, "cfg": cfg, "db": db,
            "tasks": tasks, "cands": cands, "answers": answers, "auth": auth,
            "w": w, "t": t, "qid": qid, "rev": 3,
        }
    db.close()


def _pair(web):
    r = web["client"].post("/api/v1/auth/pair", json={"code": web["auth"].create_pairing_code()["code"]})
    assert r.status_code == 200, r.text
    return r.json()


def _body(qid, key, rev, **extra):
    body = {
        "schema_version": "1.0",
        "idempotency_key": key,
        "expected_revision": rev,
        "question_id": qid,
        "exit_kind": "FREE",
        "raw_text": RAW_MARKER,
    }
    body.update(extra)
    return body


def _post(web, body, csrf=None, task_id=None):
    headers = {}
    if csrf is not None:
        headers["X-AskMe-CSRF"] = csrf
    tid = task_id or web["t"]
    return web["client"].post(f"/api/v1/panel/tasks/{tid}/answers", json=body, headers=headers)


def _counts(db):
    return {t: db.query_one(f"SELECT COUNT(*) AS c FROM {t}")["c"] for t in TABLES}


def _assert_ok_envelope(r):
    assert r.status_code == 200, r.text
    env = r.json()
    assert env["envelope_version"] == "1.0"
    assert env["ok"] is True
    assert env["replayed"] in (True, False)
    assert env["request_id"].startswith("req_")
    assert isinstance(env["new_revision"], int)
    assert isinstance(env["result"], dict)
    return env


def _assert_error_envelope(r, status, code):
    assert r.status_code == status, r.text
    env = r.json()
    assert env["envelope_version"] == "1.0"
    assert env["ok"] is False
    assert env["replayed"] is False
    assert env["error"]["code"] == code
    return env


def _create_second_active_task(web):
    suffix = "2"
    created = web["tasks"].create_task({
        "idempotency_key": f"panel-test-create-{suffix}", "expected_revision": 0,
        "workspace_id": web["w"], "head_question": "第二个任务", "opening_mode": "opening_set",
    })
    t2 = created["task"]["task_id"]
    doc = {
        "schema_version": "1.1", "task_id": t2, "based_on_task_revision": 1,
        "candidates": [{
            "candidate_id": "c1", "text": "第二个任务的问题？", "angle_tag": "角度",
            "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
            "source_refs": [],
        }],
    }
    init = web["cands"].commit_initial_candidates({
        "idempotency_key": f"panel-test-init-{suffix}", "expected_revision": 1,
        "workspace_id": web["w"], "task_id": t2, "candidates": doc,
    })
    sel = web["cands"].select_candidates({
        "idempotency_key": f"panel-test-select-{suffix}", "expected_revision": 2,
        "workspace_id": web["w"], "task_id": t2,
        "candidate_set_id": init["candidate_set"]["candidate_set_id"],
        "candidate_ids": [init["candidate_set"]["candidates"][0]["candidate_id"]],
    })
    return t2, sel["active_question_id"]


def test_panel_free_answer_persists_and_derives_panel_origin(web):
    paired = _pair(web)
    csrf, sid = paired["csrf_token"], paired["session_id"]
    before = _counts(web["db"])
    r = _post(web, _body(web["qid"], "panel-free-0001", 3), csrf)
    env = _assert_ok_envelope(r)
    assert env["replayed"] is False
    assert env["workspace_id"] == web["w"] and env["task_id"] == web["t"]
    assert env["new_revision"] == 4
    result = env["result"]
    assert set(result) == {"answer", "analysis", "turn"}
    assert result["answer"]["origin_type"] == "PANEL_USER"
    assert result["answer"]["exit_kind"] == "FREE"
    assert result["analysis"]["status"] == "ANALYSIS_PENDING"
    assert result["turn"] == {"state": "ANALYSIS_PENDING", "next_expected_action": "commit_analysis"}
    assert RAW_MARKER not in r.text
    # DB atomic state
    ans = web["db"].query_one("SELECT * FROM answers WHERE task_id=?", (web["t"],))
    assert ans["origin_type"] == "PANEL_USER" and ans["channel"] == "panel"
    assert ans["actor_type"] == "PANEL_USER" and ans["actor_id"] == sid
    assert ans["analysis_status"] == "ANALYSIS_PENDING"
    ana = web["db"].query_one("SELECT * FROM analyses WHERE task_id=?", (web["t"],))
    assert ana["status"] == "PENDING" and ana["answer_id"] == ans["id"]
    assert int(ana["based_on_task_revision"]) == 4
    task = web["db"].query_one("SELECT * FROM tasks WHERE id=?", (web["t"],))
    assert int(task["revision"]) == 4
    assert task["pending_answer_id"] == ans["id"] and task["pending_analysis_id"] == ana["id"]
    assert task["current_question_id"] is None
    assert web["db"].query_one("SELECT status FROM question_nodes WHERE id=?", (web["qid"],))["status"] == "ANSWERED"
    # event + checkpoint + idempotency record in same commit
    ev = web["db"].query_one("SELECT * FROM events WHERE task_id=? AND event_type='AnswerSubmitted'", (web["t"],))
    assert ev is not None and ev["aggregate_revision"] == 4
    assert ev["actor_type"] == "PANEL_USER" and ev["source_channel"] == "panel"
    assert RAW_MARKER not in (ev["payload_json"] or "")
    after = _counts(web["db"])
    assert after["answers"] == before["answers"] + 1
    assert after["answer_revisions"] == before["answer_revisions"] + 1
    assert after["analyses"] == before["analyses"] + 1
    assert after["events"] > before["events"]
    assert after["checkpoints"] == before["checkpoints"] + 1
    assert web["db"].query_one(
        "SELECT 1 AS p FROM idempotency_records WHERE tool_name='panel_submit_answer' AND idempotency_key='panel-free-0001'"
    ) is not None
    assert doctor_verify(web["db"])["ok"] is True
    # existing privacy views keep raw text hidden
    assert RAW_MARKER not in web["client"].get(f"/api/v1/panel/tasks/{web['t']}/graph").text
    assert RAW_MARKER not in web["client"].get(f"/api/v1/panel/tasks/{web['t']}/context").text
    assert RAW_MARKER not in web["client"].get(f"/api/v1/panel/tasks/{web['t']}").text


def test_panel_choice_answer(web):
    csrf = _pair(web)["csrf_token"]
    r = _post(web, _body(web["qid"], "panel-choice-0001", 3, exit_kind="CHOICE",
                          selected_option_index=1, raw_text=None), csrf)
    # raw_text=None is not valid against the existing schema; omit it instead.
    assert r.status_code == 400
    body = _body(web["qid"], "panel-choice-0002", 3, exit_kind="CHOICE", selected_option_index=1)
    body.pop("raw_text")
    body["workspace_id"] = web["w"]
    body["task_id"] = web["t"]
    env = _assert_ok_envelope(_post(web, body, csrf))
    assert env["result"]["answer"]["origin_type"] == "PANEL_USER"
    assert env["result"]["answer"]["exit_kind"] == "CHOICE"
    row = web["db"].query_one("SELECT * FROM answers WHERE task_id=?", (web["t"],))
    assert row["exit_kind"] == "CHOICE" and int(row["selected_option_index"]) == 1
    assert row["raw_text"] == "高预算"
    assert row["content_quality"] == "SUBSTANTIVE"


@pytest.mark.parametrize("exit_kind", ["SKIP", "UNSURE", "DONT_UNDERSTAND"])
def test_panel_other_existing_exit_kinds(web, exit_kind):
    csrf = _pair(web)["csrf_token"]
    body = _body(web["qid"], f"panel-{exit_kind.lower()}-0001", 3, exit_kind=exit_kind)
    body.pop("raw_text")
    env = _assert_ok_envelope(_post(web, body, csrf))
    assert env["result"]["answer"]["origin_type"] == "PANEL_USER"
    assert env["result"]["answer"]["exit_kind"] == exit_kind
    assert env["result"]["analysis"]["status"] == "ANALYSIS_PENDING"


def test_panel_answer_requires_session_and_csrf(web):
    body = _body(web["qid"], "panel-auth-0001", 3)
    # unauthenticated
    r = _post(web, body)
    _assert_error_envelope(r, 401, "SESSION_INVALID")
    # authenticated, missing CSRF
    csrf = _pair(web)["csrf_token"]
    before = _counts(web["db"])
    _assert_error_envelope(_post(web, body), 403, "CSRF_INVALID")
    _assert_error_envelope(_post(web, body, "wrong-csrf"), 403, "CSRF_INVALID")
    assert _counts(web["db"]) == before


def test_panel_answer_rejects_forged_source_fields(web):
    csrf = _pair(web)["csrf_token"]
    before = _counts(web["db"])
    for extra in (
        {"origin_type": "HOST_REPORTED_USER_INPUT"},
        {"actor_type": "HOST_AGENT"},
        {"source_channel": "mcp"},
        {"actor_id": "agent"},
    ):
        r = _post(web, _body(web["qid"], "panel-forge-0001", 3, **extra), csrf)
        _assert_error_envelope(r, 400, "SCHEMA_VIOLATION")
        assert RAW_MARKER not in r.text
    # Path-owned ids may be echoed only if they match the path; mismatch is rejected.
    r_bad = _post(web, _body(web["qid"], "panel-forge-0002", 3, task_id="task_" + "0" * 32), csrf)
    _assert_error_envelope(r_bad, 400, "SCHEMA_VIOLATION")
    r_bad_w = _post(web, _body(web["qid"], "panel-forge-0003", 3, workspace_id="ws_" + "0" * 32), csrf)
    _assert_error_envelope(r_bad_w, 400, "SCHEMA_VIOLATION")
    assert _counts(web["db"]) == before
    assert web["db"].query_one("SELECT revision FROM tasks WHERE id=?", (web["t"],))["revision"] == 3


def test_panel_answer_idempotent_replay_after_revision_changed(web):
    csrf = _pair(web)["csrf_token"]
    body = _body(web["qid"], "panel-replay-0001", 3)
    first = _assert_ok_envelope(_post(web, body, csrf))
    assert first["new_revision"] == 4 and first["replayed"] is False
    counts_after_first = _counts(web["db"])
    rev_after_first = web["db"].query_one("SELECT revision FROM tasks WHERE id=?", (web["t"],))["revision"]
    # Same key + same body, with the now-stale expected_revision=3: must replay before revision check.
    second = _assert_ok_envelope(_post(web, body, csrf))
    assert second["replayed"] is True
    assert second["result"] == first["result"]
    assert second["notice"] == {"code": "IDEMPOTENT_REPLAY", "message": "请求已按幂等键重放，返回首次结果。"}
    assert second["new_revision"] == rev_after_first
    assert _counts(web["db"]) == counts_after_first
    assert RAW_MARKER not in json.dumps(second, ensure_ascii=False)


def test_panel_answer_same_key_different_body_conflict(web):
    csrf = _pair(web)["csrf_token"]
    body = _body(web["qid"], "panel-conflict-0001", 3)
    first = _assert_ok_envelope(_post(web, body, csrf))
    counts_after_first = _counts(web["db"])
    changed = dict(body)
    changed["raw_text"] = "a different synthetic answer"
    r = _post(web, changed, csrf)
    _assert_error_envelope(r, 409, "IDEMPOTENCY_CONFLICT")
    assert RAW_MARKER not in r.text and "a different synthetic answer" not in r.text
    assert _counts(web["db"]) == counts_after_first
    assert web["db"].query_one("SELECT revision FROM tasks WHERE id=?", (web["t"],))["revision"] == 4
    assert first["replayed"] is False


def test_panel_answer_stale_revision_and_no_state_change(web):
    csrf = _pair(web)["csrf_token"]
    before = _counts(web["db"])
    r = _post(web, _body(web["qid"], "panel-stale-0001", 2), csrf)
    env = _assert_error_envelope(r, 409, "STALE_REVISION")
    assert env["error"]["retryable"] is True
    assert env["error"]["details"] == {"expected_revision": 2, "current_revision": 3}
    assert RAW_MARKER not in r.text
    assert _counts(web["db"]) == before
    assert web["db"].query_one("SELECT revision FROM tasks WHERE id=?", (web["t"],))["revision"] == 3


def test_panel_answer_rejected_when_task_paused(web):
    paused = web["tasks"].pause_task({
        "idempotency_key": "panel-test-pause-001", "expected_revision": 3,
        "workspace_id": web["w"], "task_id": web["t"],
    })
    assert paused["task_status"] == "PAUSED"
    csrf = _pair(web)["csrf_token"]
    before = _counts(web["db"])
    r = _post(web, _body(web["qid"], "panel-paused-0001", 4), csrf)
    _assert_error_envelope(r, 409, "INVALID_STATE_TRANSITION")
    assert RAW_MARKER not in r.text
    assert _counts(web["db"]) == before
    assert web["db"].query_one("SELECT revision FROM tasks WHERE id=?", (web["t"],))["revision"] == 4


def test_panel_answer_while_analysis_pending_rejects_new_answer(web):
    csrf = _pair(web)["csrf_token"]
    first = _assert_ok_envelope(_post(web, _body(web["qid"], "panel-pending-0001", 3), csrf))
    first_ans = first["result"]["answer"]["answer_id"]
    first_ana = first["result"]["analysis"]["analysis_id"]
    counts_after_first = _counts(web["db"])
    # New idempotency key + current revision, same answered question → must be rejected, not overwrite.
    r = _post(web, _body(web["qid"], "panel-pending-0002", 4), csrf)
    env = _assert_error_envelope(r, 409, "ANALYSIS_PENDING")
    assert env["error"]["retryable"] is True
    assert RAW_MARKER not in r.text
    assert _counts(web["db"]) == counts_after_first
    task = web["db"].query_one("SELECT * FROM tasks WHERE id=?", (web["t"],))
    assert task["pending_answer_id"] == first_ans and task["pending_analysis_id"] == first_ana
    assert int(task["revision"]) == 4
    assert web["db"].query_one("SELECT COUNT(*) AS c FROM answers WHERE task_id=?", (web["t"],))["c"] == 1


def test_panel_answer_validation_error_does_not_echo_raw_text(web):
    csrf = _pair(web)["csrf_token"]
    before = _counts(web["db"])
    # Invalid exit_kind (schema enum) while carrying the raw marker.
    r = _post(web, _body(web["qid"], "panel-invalid-0001", 3, exit_kind="INVALID_KIND"), csrf)
    _assert_error_envelope(r, 400, "SCHEMA_VIOLATION")
    assert RAW_MARKER not in r.text
    # raw_text too long (json-schema maxLength message may contain the value; route must scrub).
    long_text = RAW_MARKER + "x" * 50010
    r2 = _post(web, _body(web["qid"], "panel-invalid-0002", 3, raw_text=long_text), csrf)
    _assert_error_envelope(r2, 400, "SCHEMA_VIOLATION")
    assert RAW_MARKER not in r2.text
    assert long_text not in r2.text
    # missing schema_version (existing schema requires it)
    bad = _body(web["qid"], "panel-invalid-0003", 3)
    bad.pop("schema_version")
    _assert_error_envelope(_post(web, bad, csrf), 400, "SCHEMA_VIOLATION")
    assert _counts(web["db"]) == before


def test_panel_answer_security_headers_and_origin_host(web):
    csrf = _pair(web)["csrf_token"]
    r = web["client"].post(
        f"/api/v1/panel/tasks/{web['t']}/answers",
        headers={"X-AskMe-CSRF": csrf, "Origin": "http://evil.example"},
        json=_body(web["qid"], "panel-origin-0001", 3),
    )
    assert r.status_code == 403 and r.json()["error"]["code"] == "ORIGIN_FORBIDDEN"
    r2 = web["client"].post(
        f"/api/v1/panel/tasks/{web['t']}/answers",
        headers={"X-AskMe-CSRF": csrf, "Host": "evil.example:18741"},
        json=_body(web["qid"], "panel-host-0001", 3),
    )
    assert r2.status_code == 403 and r2.json()["error"]["code"] == "HOST_FORBIDDEN"
    ok = _post(web, _body(web["qid"], "panel-origin-0002", 3), csrf)
    _assert_ok_envelope(ok)
    assert "Content-Security-Policy" in ok.headers and ok.headers["Cache-Control"] == "no-store"


def test_panel_operation_namespace_is_separate_from_mcp_answer(web):
    csrf = _pair(web)["csrf_token"]
    t2, q2 = _create_second_active_task(web)
    shared_key = "shared-idempotency-0001"
    panel_env = _assert_ok_envelope(_post(web, _body(web["qid"], shared_key, 3), csrf))
    assert panel_env["result"]["answer"]["origin_type"] == "PANEL_USER"
    # Same idempotency_key via existing MCP AnswerService must be a different operation namespace.
    mcp_res = web["answers"].submit_answer({
        "schema_version": "1.0", "idempotency_key": shared_key, "expected_revision": 3,
        "workspace_id": web["w"], "task_id": t2, "question_id": q2,
        "exit_kind": "FREE", "raw_text": "host-relayed synthetic answer",
    }, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp", "actor_id": "agent"})
    assert mcp_res["answer"]["answer_id"] != panel_env["result"]["answer"]["answer_id"]
    assert mcp_res["answer"]["origin_type"] == "HOST_REPORTED_USER_INPUT"
    assert web["db"].query_one(
        "SELECT COUNT(*) AS c FROM idempotency_records WHERE idempotency_key=?", (shared_key,)
    )["c"] == 2
    assert web["db"].query_one(
        "SELECT COUNT(*) AS c FROM idempotency_records WHERE idempotency_key=? AND tool_name='panel_submit_answer'",
        (shared_key,),
    )["c"] == 1


def test_panel_answer_result_envelope_matches_existing_mcp_result_shape(web):
    csrf = _pair(web)["csrf_token"]
    env = _assert_ok_envelope(_post(web, _body(web["qid"], "panel-shape-0001", 3), csrf))
    result = env["result"]
    assert set(result) == {"answer", "analysis", "turn"}
    assert set(result["answer"]) == {
        "answer_id", "task_id", "question_id", "exit_kind", "origin_type",
        "content_quality", "analysis_status", "answered_at", "latest_revision_id",
    }
    assert set(result["analysis"]) >= {"analysis_id", "answer_id", "question_id", "status"}
    assert set(result["turn"]) == {"state", "next_expected_action"}
