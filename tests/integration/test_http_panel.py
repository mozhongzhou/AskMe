import json

import pytest
from fastapi.testclient import TestClient

from askme.adapters.http.app import create_app
from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import run_migrations
from askme.application.answers_service import AnswerService
from askme.application.auth_service import AuthService
from askme.application.candidates_service import CandidateService
from askme.application.confirmation_service import ConfirmationService, operation_fingerprint
from askme.application.tasks_service import TaskService
from askme.config import PROJECT_ROOT, load_config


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
    conf = ConfirmationService(db)
    created = tasks.create_task({
        "idempotency_key": "create", "expected_revision": 0, "head_question": "我想配 NAS",
        "workspace_name": "家庭",
    })
    w, t = created["workspace_id"], created["task"]["task_id"]
    doc = {
        "schema_version": "1.1", "task_id": t, "based_on_task_revision": 1,
        "candidates": [{
            "candidate_id": "c1", "text": "预算是多少？", "angle_tag": "预算",
            "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
            "source_refs": [],
        }],
    }
    cands.commit_initial_candidates({
        "idempotency_key": "init", "expected_revision": 1, "workspace_id": w, "task_id": t,
        "candidates": doc,
    })
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18741") as client:
        yield client, app, cfg, db, tasks, cands, answers, auth, conf, w, t
    db.close()


def _pair(client, auth):
    pc = auth.create_pairing_code()
    r = client.post("/api/v1/auth/pair", json={"code": pc["code"]})
    assert r.status_code == 200, r.text
    data = r.json()
    assert "HttpOnly" in r.headers.get("set-cookie", "") and "SameSite=Strict" in r.headers["set-cookie"]
    return data


def test_health_headers_host_and_static(web):
    client, *_ = web
    r = client.get("/healthz")
    assert r.status_code == 200 and r.json()["status"] == "ok"
    assert "Content-Security-Policy" in r.headers
    assert r.headers["Cache-Control"] == "no-store"
    # cross-origin Host rejected
    r = client.get("/healthz", headers={"Host": "evil.example:18741"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "HOST_FORBIDDEN"
    # static page/js/json
    assert client.get("/").status_code == 200
    assert client.get("/legacy").status_code == 404
    js = client.get("/static/workbench.js")
    assert js.status_code == 200 and "javascript" in js.headers["content-type"]
    loc = client.get("/static/i18n/en.json")
    assert loc.status_code == 200 and "json" in loc.headers["content-type"]
    # path traversal blocked
    assert client.get("/static/..%2Fapp.py").status_code in (404, 400)
    # unauthenticated panel access
    assert client.get("/api/v1/panel/tasks").status_code == 401


def test_pair_session_csrf_and_panel_flow(web):
    client, app, cfg, db, tasks, cands, answers, auth, conf, w, t = web
    # Origin enforced on mutating requests only if present
    r = client.post("/api/v1/auth/pair", json={"code": "AAAA-BBBB-CCCC"}, headers={"Origin": "http://evil.example"})
    assert r.status_code == 403
    paired = _pair(client, auth)
    csrf = paired["csrf_token"]
    # session endpoint rotates csrf
    sess = client.get("/api/v1/session")
    assert sess.status_code == 200 and sess.json()["authenticated"] is True
    csrf = sess.json()["csrf_token"]
    # list tasks
    lst = client.get("/api/v1/panel/tasks")
    assert lst.status_code == 200 and lst.json()["tasks"][0]["task_id"] == t
    # detail
    detail = client.get(f"/api/v1/panel/tasks/{t}")
    assert detail.status_code == 200
    d = detail.json()
    assert d["task"]["task_id"] == t and d["candidate_set"]["candidates"][0]["status"] == "PROPOSED"
    cset_id = d["candidate_set"]["candidate_set_id"]
    cid = d["candidate_set"]["candidates"][0]["candidate_id"]
    # missing csrf -> 403
    r = client.post(f"/api/v1/panel/tasks/{t}/select", json={
        "candidate_set_id": cset_id, "candidate_ids": [cid], "expected_revision": 2,
    })
    assert r.status_code == 403 and r.json()["error"]["code"] == "CSRF_INVALID"
    # wrong csrf -> 403
    r = client.post(f"/api/v1/panel/tasks/{t}/select", headers={"X-AskMe-CSRF": "wrong"}, json={
        "candidate_set_id": cset_id, "candidate_ids": [cid], "expected_revision": 2,
    })
    assert r.status_code == 403
    # correct select -> active question
    r = client.post(f"/api/v1/panel/tasks/{t}/select", headers={"X-AskMe-CSRF": csrf}, json={
        "candidate_set_id": cset_id, "candidate_ids": [cid], "expected_revision": 2,
    })
    assert r.status_code == 200, r.text
    d2 = client.get(f"/api/v1/panel/tasks/{t}").json()
    assert d2["turn"]["state"] == "QUESTION_ACTIVE"
    assert d2["task"]["current_question"]["text"] == "预算是多少？"
    # submit answer for pending analysis (via service) then context summary should not expose raw text
    qid = d2["task"]["current_question"]["question_id"]
    answers.submit_answer({
        "idempotency_key": "ans", "expected_revision": 3, "workspace_id": w, "task_id": t,
        "question_id": qid, "exit_kind": "FREE", "raw_text": "SECRET RAW ANSWER 3000",
    })
    ctx = client.get(f"/api/v1/panel/tasks/{t}/context")
    assert ctx.status_code == 200
    text = json.dumps(ctx.json(), ensure_ascii=False)
    assert "SECRET RAW ANSWER" not in text
    assert ctx.json()["data_handling"]["contains_raw_user_text"] is True
    # confirmation approval via panel; agent token cannot use cookie-less endpoint
    fp = operation_fingerprint({"task": t})
    ch = conf.create_challenge(
        workspace_id=w, task_id=t, purpose="EXPORT_RAW_QUOTES", target_type="task", target_id=t,
        operation_fingerprint=fp, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp"},
    )
    with TestClient(app, base_url="http://127.0.0.1:18741") as fresh:
        r_agent = fresh.post(
            f"/api/v1/confirmations/{ch['challenge_id']}/approve",
            headers={"Authorization": "Bearer " + auth.get_agent_token()},
        )
        assert r_agent.status_code == 401
    assert client.post(f"/api/v1/confirmations/{ch['challenge_id']}/approve").status_code == 403
    r = client.post(
        f"/api/v1/confirmations/{ch['challenge_id']}/approve",
        headers={"X-AskMe-CSRF": csrf, "Authorization": "Bearer " + auth.get_agent_token()},
    )
    assert r.status_code == 200, r.text
    assert r.json()["decision"] == "APPROVED"
    # export via Panel (default no raw quotes), download and verify
    ex = client.post(
        f"/api/v1/panel/tasks/{t}/export", headers={"X-AskMe-CSRF": csrf},
        json={"format": "markdown", "preset": "conclusion", "expected_revision": 4},
    )
    assert ex.status_code == 200, ex.text
    art = ex.json()["artifact"]
    dl = client.get(art["download_path"])
    assert dl.status_code == 200
    assert "我想配 NAS" in dl.text and "SECRET RAW ANSWER" not in dl.text
    # panel direct raw-quote export needs no challenge (PANEL_SESSION)
    ex_raw = client.post(
        f"/api/v1/panel/tasks/{t}/export", headers={"X-AskMe-CSRF": csrf},
        json={"format": "json", "preset": "full", "include_raw_quotes": True, "expected_revision": 4},
    )
    assert ex_raw.status_code == 200, ex_raw.text
    dl_raw = client.get(ex_raw.json()["artifact"]["download_path"])
    assert dl_raw.status_code == 200 and "SECRET RAW ANSWER" in dl_raw.text
    # unknown export id still 404
    assert client.get("/api/v1/panel/exports/exp_" + "a" * 32 + "/download").status_code == 404
    # logout
    out = client.post("/api/v1/auth/logout", headers={"X-AskMe-CSRF": csrf})
    assert out.status_code == 200
    assert client.get("/api/v1/session").status_code == 401

def test_panel_error_details_carry_message_key_for_ui_localization(web):
    client, app, cfg, db, tasks, cands, answers, auth, conf, w, t = web
    csrf = _pair(client, auth)["csrf_token"]
    r = client.post("/api/v1/panel/workspaces", headers={"X-AskMe-CSRF": csrf}, json={"name": "  "})
    assert r.status_code == 400
    err = r.json()["error"]
    assert err["code"] == "SCHEMA_VIOLATION"
    assert err["details"]["message_key"] == "workspace.nameRequired"
    r2 = client.post("/api/v1/panel/workspaces", headers={"X-AskMe-CSRF": csrf}, json={"name": "x" * 61})
    assert r2.status_code == 400
    assert r2.json()["error"]["details"] == {"message_key": "workspace.nameTooLong", "params": {"max": 60}}
    # canonical message remains unchanged for older clients
    assert r2.json()["error"]["message"] == "工作区名称不能超过 60 个字符"
