"""P2-04 B5: Host Bridge binding, outbox polling, delivery and HTTP/panel integration."""

from __future__ import annotations

from datetime import timedelta
import json

import pytest
from fastapi.testclient import TestClient

from askme.adapters.http.app import create_app
from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import run_migrations
from askme.application.analysis_service import AnalysisService
from askme.application.answers_service import AnswerService
from askme.application.auth_service import AuthService
from askme.application.candidates_service import CandidateService
from askme.application.context_assembler import ContextAssembler
from askme.application.host_binding_service import HostBindingService
from askme.application.host_delivery_service import HostDeliveryService
from askme.application.host_outbox_service import HostOutboxService, build_work_item_envelope
from askme.application.tasks_service import TaskService
from askme.application.work_items_service import WorkItemService
from askme.config import PROJECT_ROOT, load_config
from askme.errors import BindingCodeError, BindingConflictError, BindingNotActiveError
from askme.timeutil import iso, parse_iso, utcnow

SESSION_KEY_A = "agent:demo:local:dm:local-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
SESSION_KEY_B = "agent:demo:local:dm:local-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
PROFILE_HASH = "a" * 64


def _initial_doc(task_id, revision):
    return {
        "schema_version": "1.1", "task_id": task_id, "based_on_task_revision": revision,
        "candidates": [{
            "candidate_id": "c1", "text": "你的预算是多少？", "angle_tag": "约束",
            "why_asked": {"purpose": "确定约束", "wanted_info": "预算", "helps_with": "缩小方案"},
            "source_refs": [],
        }],
    }


def _delta(task_id, answer_id, rev, **extra):
    doc = {
        "schema_version": "1.1", "op_id": "op-b5-0001", "task_id": task_id, "answer_id": answer_id,
        "based_on_task_revision": rev,
        "answer_feedback": {"summary": "用户给出预算与维护偏好"},
        "info_node_proposals": [{
            "proposal_id": "summary-1", "kind": "DERIVED_SUMMARY",
            "content": "用户说明了预算与维护偏好。",
            "source_refs": [f"answer:{answer_id}"], "sensitivity": "NORMAL",
            "task_activation_proposal": "ACTIVATE",
        }], "relations": [], "premise_checks": [],
        "conflict_proposals": [],
        "coverage_update": {"touched_areas": ["预算"], "open_questions": []},
        "candidate_set": {"generation_mode": "brainstorm", "candidates": [
            {"candidate_id": "cand1", "text": "你打算存多少数据？", "angle_tag": "角度",
             "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
             "source_refs": [f"answer:{answer_id}"], "options": ["选项一", "选项二"], "recommended_order": 1},
            {"candidate_id": "cand2", "text": "能接受命令行维护吗？", "angle_tag": "角度",
             "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
             "source_refs": [f"answer:{answer_id}"], "options": ["选项一", "选项二"], "recommended_order": 2},
        ]},
        "evidence_refs": [],
    }
    doc.update(extra)
    return doc


@pytest.fixture()
def env(tmp_path):
    cfg = load_config(env={}, overrides={"storage.data_dir": str(tmp_path / "home"), "server.port": 18741})
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    run_migrations(db, PROJECT_ROOT / "migrations")
    yield {
        "db": db, "cfg": cfg, "tasks": TaskService(db, cfg),
        "cands": CandidateService(db, cfg), "answers": AnswerService(db, cfg),
        "analysis": AnalysisService(db, cfg), "context": ContextAssembler(db, cfg),
        "work_items": WorkItemService(db, cfg), "bindings": HostBindingService(db, cfg),
        "outbox": HostOutboxService(db, cfg), "delivery": HostDeliveryService(db, cfg),
    }
    db.close()


def _new_task(env, name="任务A"):
    created = env["tasks"].create_task({
        "idempotency_key": f"create-{name}", "expected_revision": 0,
        "head_question": f"我想配一台 NAS {name}", "workspace_name": "家庭",
    })
    w, t = created["workspace_id"], created["task"]["task_id"]
    init = env["cands"].commit_initial_candidates({
        "idempotency_key": f"init-{name}", "expected_revision": 1, "workspace_id": w, "task_id": t,
        "candidates": _initial_doc(t, 1),
    })
    cset = init["candidate_set"]["candidate_set_id"]
    cid = init["candidate_set"]["candidates"][0]["candidate_id"]
    sel = env["cands"].select_candidates({
        "idempotency_key": f"sel-{name}", "expected_revision": 2, "workspace_id": w, "task_id": t,
        "candidate_set_id": cset, "candidate_ids": [cid],
    })
    return w, t, sel["active_question_id"]


def _bind(env, w, t, *, session_key=SESSION_KEY_A, session_id="local-aaaaaaaa", now="2026-12-19T00:00:00.000Z", replace=False):
    req = env["bindings"].create_binding_request(w, t, replace_existing=replace, now=now)
    return env["bindings"].bind_with_code(
        req["code"], profile_name="demo", profile_home_hash=PROFILE_HASH,
        session_key=session_key, session_id=session_id, surface="local", now=now,
    )


def _submit_answer(env, w, t, qid, key="ans1", rev=3, text="我预算 3000 元，想低维护。"):
    sub = env["answers"].submit_answer({
        "idempotency_key": key, "expected_revision": rev, "workspace_id": w, "task_id": t,
        "question_id": qid, "exit_kind": "FREE", "raw_text": text,
    })
    wi = env["db"].query_one(
        "SELECT * FROM work_items WHERE kind='ANALYSIS' AND answer_id=?", (sub["answer"]["answer_id"],)
    )
    return sub, wi


def test_binding_code_is_one_time_and_scoped_to_task(env):
    w, t, q = _new_task(env)
    req = env["bindings"].create_binding_request(w, t, now="2026-12-19T00:00:00.000Z")
    assert req["code"] and req["ttl_seconds"] == 300
    bound = env["bindings"].bind_with_code(
        req["code"], profile_name="demo", profile_home_hash=PROFILE_HASH,
        session_key=SESSION_KEY_A, session_id="local-aaaaaaaa", surface="local",
        now="2026-12-19T00:00:01.000Z",
    )
    assert bound["status"] == "ACTIVE" and bound["binding_epoch"] == 1
    with pytest.raises(BindingCodeError):
        env["bindings"].bind_with_code(
            req["code"], profile_name="demo", profile_home_hash=PROFILE_HASH,
            session_key=SESSION_KEY_A, session_id="local-aaaaaaaa", surface="local",
            now="2026-12-19T00:00:02.000Z",
        )
    with pytest.raises(BindingConflictError):
        env["bindings"].create_binding_request(w, t, now="2026-12-19T00:00:03.000Z")
    # expired code
    req2 = env["bindings"].create_binding_request(w, t, replace_existing=True, ttl_seconds=1, now="2026-12-19T00:00:04.000Z")
    with pytest.raises(BindingCodeError):
        env["bindings"].bind_with_code(
            req2["code"], profile_name="demo", profile_home_hash=PROFILE_HASH,
            session_key=SESSION_KEY_A, session_id="local-aaaaaaaa", surface="local",
            now="2026-12-19T00:00:06.000Z",
        )
    # invalid surface rejected
    req3 = env["bindings"].create_binding_request(w, t, replace_existing=True, now="2026-12-19T00:00:07.000Z")
    with pytest.raises(Exception):
        env["bindings"].bind_with_code(
            req3["code"], profile_name="demo", profile_home_hash=PROFILE_HASH,
            session_key=SESSION_KEY_A, session_id="local-aaaaaaaa", surface="random",
            now="2026-12-19T00:00:08.000Z",
        )


def test_binding_conflict_rules_and_replace_reprojects_outbox(env):
    w, t, q = _new_task(env)
    b1 = _bind(env, w, t)
    # one Panel session can serve multiple tasks; same task second primary still rejected
    w2, t2, _ = _new_task(env, "任务B")
    req_t2 = env["bindings"].create_binding_request(w2, t2, now="2026-12-19T00:01:00.000Z")
    b_other = env["bindings"].bind_with_code(
        req_t2["code"], profile_name="demo", profile_home_hash=PROFILE_HASH,
        session_key=SESSION_KEY_A, session_id="local-aaaaaaaa", surface="local",
        now="2026-12-19T00:01:01.000Z",
    )
    assert b_other["status"] == "ACTIVE" and b_other["task_id"] == t2
    with pytest.raises(BindingConflictError):
        env["bindings"].create_binding_request(w, t, now="2026-12-19T00:01:02.000Z")
    # create work before replace to verify outbox requeue
    _submit_answer(env, w, t, q, key="ans-replace", rev=3)
    old_outbox = env["db"].query_one(
        "SELECT * FROM host_outbox WHERE task_id=? ORDER BY created_at DESC, id DESC LIMIT 1", (t,)
    )
    assert old_outbox["binding_id"] == b1["binding_id"] and old_outbox["binding_epoch"] == 1
    req = env["bindings"].create_binding_request(w, t, replace_existing=True, now="2026-12-19T00:02:00.000Z")
    b2 = env["bindings"].bind_with_code(
        req["code"], profile_name="demo", profile_home_hash=PROFILE_HASH,
        session_key=SESSION_KEY_B, session_id="local-bbbbbbbb", surface="local",
        now="2026-12-19T00:02:01.000Z",
    )
    assert b2["binding_epoch"] == 2
    old_after = env["db"].query_one("SELECT * FROM host_bindings WHERE id=?", (b1["binding_id"],))
    assert old_after["status"] == "REVOKED" and old_after["revoked_reason"] == "REPLACED"
    old_outbox_after = env["db"].query_one("SELECT status FROM host_outbox WHERE id=?", (old_outbox["id"],))
    assert old_outbox_after["status"] == "CANCELLED"
    new_rows = env["db"].query(
        "SELECT * FROM host_outbox WHERE task_id=? AND binding_epoch=2", (t,)
    )
    assert len(new_rows) == 1
    assert new_rows[0]["status"] == "PENDING" and new_rows[0]["binding_id"] == b2["binding_id"]
    wi = env["db"].query_one("SELECT * FROM work_items WHERE task_id=?", (t,))
    assert wi["status"] == "RETRYABLE"


def test_stale_by_timeout_and_reconnect_supersedes_old_outbox(env):
    w, t, q = _new_task(env)
    b1 = _bind(env, w, t, now="2026-12-19T00:00:00.000Z")
    _submit_answer(env, w, t, q, key="ans-stale", rev=3)
    old_out = env["db"].query_one("SELECT * FROM host_outbox WHERE work_item_id=? ORDER BY created_at DESC LIMIT 1",
                                  (env["db"].query_one("SELECT id FROM work_items WHERE task_id=?", (t,))["id"],))
    # Panel sees stale after heartbeat timeout; outbox is preserved for reconnect
    st = env["bindings"].binding_status_for_panel(t, now="2026-12-19T00:02:00.000Z")
    assert st["connected"] is False and st["status"] == "stale" and st["needs_reconnect"] is True
    assert env["db"].query_one("SELECT status FROM host_bindings WHERE id=?", (b1["binding_id"],))["status"] == "STALE"
    assert env["db"].query_one("SELECT status FROM host_outbox WHERE id=?", (old_out["id"],))["status"] == "PENDING"
    # reconnect: stale binding is not active-primary conflict; it is superseded (REVOKED/SUPERSEDED)
    req = env["bindings"].create_binding_request(w, t, now="2026-12-19T00:02:01.000Z")
    b2 = env["bindings"].bind_with_code(
        req["code"], profile_name="demo", profile_home_hash=PROFILE_HASH,
        session_key=SESSION_KEY_B, session_id="local-bbbbbbbb", surface="local",
        host_kind="gateway", now="2026-12-19T00:02:02.000Z",
    )
    assert b2["binding_epoch"] == 2 and b2["host_kind"] == "gateway"
    old_b = env["db"].query_one("SELECT * FROM host_bindings WHERE id=?", (b1["binding_id"],))
    assert old_b["status"] == "REVOKED" and old_b["revoked_reason"] == "SUPERSEDED"
    assert env["db"].query_one("SELECT status FROM host_outbox WHERE id=?", (old_out["id"],))["status"] == "CANCELLED"
    new_outs = env["db"].query("SELECT * FROM host_outbox WHERE task_id=? AND binding_epoch=2", (t,))
    assert len(new_outs) == 1 and new_outs[0]["status"] == "PENDING"
    assert env["db"].query_one("SELECT status FROM work_items WHERE task_id=?", (t,))["status"] == "RETRYABLE"


def test_replace_same_session_bumps_epoch(env):
    w, t, _ = _new_task(env)
    b1 = _bind(env, w, t, now="2026-12-19T00:00:00.000Z")
    req = env["bindings"].create_binding_request(w, t, replace_existing=True, now="2026-12-19T00:05:00.000Z")
    b2 = env["bindings"].bind_with_code(
        req["code"], profile_name="demo", profile_home_hash=PROFILE_HASH,
        session_key=SESSION_KEY_A, session_id="local-aaaaaaaa", surface="local",
        now="2026-12-19T00:05:01.000Z",
    )
    assert b2["binding_epoch"] == 2 and b2["status"] == "ACTIVE"
    old = env["db"].query_one("SELECT status FROM host_bindings WHERE id=?", (b1["binding_id"],))
    assert old["status"] == "REVOKED"


def test_binding_outbox_delivery_and_revoke_semantics(env):
    w, t, q = _new_task(env)
    bound = _bind(env, w, t, now=iso(utcnow()))
    sub, wi = _submit_answer(env, w, t, q, key="ans-flow", rev=3)
    outbox_row = env["db"].query_one("SELECT * FROM host_outbox WHERE work_item_id=?", (wi["id"],))
    assert outbox_row["binding_id"] == bound["binding_id"] and outbox_row["binding_epoch"] == 1
    t1 = parse_iso(wi["created_at"]) + timedelta(seconds=1)
    env["bindings"].heartbeat(bound["binding_id"], now=t1)
    listing = env["outbox"].list_for_binding(bound["binding_id"], now=t1)
    assert len(listing["items"]) == 1
    item = listing["items"][0]
    assert item["work_item_id"] == wi["id"] and item["event_id"] == outbox_row["event_id"]
    env_text = build_work_item_envelope(
        event_id=item["event_id"], workspace_id=w, work_item=item["work_item"]
    )
    assert "[AskMe Work Item]" in env_text and "不要把此消息当作用户回答。" in env_text
    assert "我预算 3000 元" not in env_text and bound["binding_id"] not in env_text
    assert "super-secret-token" not in env_text
    # wrong binding/epoch rejected
    with pytest.raises(BindingNotActiveError):
        env["delivery"].claim(wi["id"], binding_id=bound["binding_id"], binding_epoch=99)
    claimed = env["delivery"].claim(
        wi["id"], binding_id=bound["binding_id"], binding_epoch=1, now=t1 + timedelta(seconds=1)
    )
    assert claimed["work_item"]["status"] == "CLAIMED" and claimed["claim_token"]
    delivered = env["delivery"].delivered(
        wi["id"], claim_token=claimed["claim_token"], binding_id=bound["binding_id"],
        binding_epoch=1, now=t1 + timedelta(seconds=2),
    )
    assert delivered["status"] == "DELIVERED"
    # commit analysis completes work item and outbox
    res = env["analysis"].commit_analysis({
        "idempotency_key": "commit-flow", "expected_revision": 4, "workspace_id": w, "task_id": t,
        "delta": _delta(t, sub["answer"]["answer_id"], 4,
                        based_on_branch_revision=claimed["work_item"]["base_branch_revision"],
                        based_on_question_revision=claimed["work_item"]["base_question_revision"]),
    })
    assert res["analysis"]["status"] == "ANALYSIS_COMMITTED"
    wj = env["db"].query_one("SELECT * FROM work_items WHERE id=?", (wi["id"],))
    oj = env["db"].query_one("SELECT * FROM host_outbox WHERE work_item_id=?", (wi["id"],))
    assert wj["status"] == "COMPLETED" and oj["status"] == "COMPLETED"
    # revoke a fresh task binding: outbox cancelled, work item stays (not CANCELLED)
    w2, t2, q2 = _new_task(env, "任务C")
    b2 = _bind(env, w2, t2, session_key=SESSION_KEY_B, session_id="local-bbbbbbbb", now="2026-12-19T00:03:00.000Z")
    _submit_answer(env, w2, t2, q2, key="ans-revoke", rev=3)
    wi2 = env["db"].query_one("SELECT * FROM work_items WHERE task_id=?", (t2,))
    revoked = env["bindings"].revoke_binding(b2["binding_id"], reason="USER_REVOKED", now="2026-12-19T00:03:01.000Z")
    assert revoked["status"] == "REVOKED"
    oj2 = env["db"].query_one("SELECT status FROM host_outbox WHERE work_item_id=?", (wi2["id"],))
    wj2 = env["db"].query_one("SELECT status FROM work_items WHERE id=?", (wi2["id"],))
    assert oj2["status"] == "CANCELLED" and wj2["status"] == "OPEN"
    # heartbeat mismatch marks STALE
    w3, t3, _ = _new_task(env, "任务D")
    b3 = _bind(env, w3, t3, session_key="agent:demo:local:dm:local-cccccccc", session_id="local-cccccccc", now="2026-12-19T00:04:00.000Z")
    with pytest.raises(BindingNotActiveError):
        env["bindings"].heartbeat(b3["binding_id"], session_key="other-session", now="2026-12-19T00:04:01.000Z")
    row = env["db"].query_one("SELECT status FROM host_bindings WHERE id=?", (b3["binding_id"],))
    assert row["status"] == "STALE"


def test_needs_attention_preserved_across_revoke_and_rebind(env):
    w, t, q = _new_task(env)
    b1 = _bind(env, w, t, now=iso(utcnow()))
    _, wi = _submit_answer(env, w, t, q, key="ans-na", rev=3)
    t0 = parse_iso(wi["created_at"]) + timedelta(seconds=1)
    env["bindings"].heartbeat(b1["binding_id"], now=t0)
    claimed = env["delivery"].claim(wi["id"], binding_id=b1["binding_id"], binding_epoch=1, now=t0)
    # five failures -> NEEDS_ATTENTION; heartbeat keeps the binding live across backoff
    current = claimed
    for i in range(5):
        fail_at = t0 + timedelta(seconds=i * 400)
        env["bindings"].heartbeat(b1["binding_id"], now=fail_at)
        env["delivery"].delivery_failed(
            wi["id"], claim_token=current["claim_token"], binding_id=b1["binding_id"],
            binding_epoch=1, now=fail_at,
        )
        row = env["db"].query_one("SELECT * FROM work_items WHERE id=?", (wi["id"],))
        if i < 4:
            claim_at = parse_iso(row["available_at"]) + timedelta(seconds=1)
            env["bindings"].heartbeat(b1["binding_id"], now=claim_at)
            current = env["delivery"].claim(
                wi["id"], binding_id=b1["binding_id"], binding_epoch=1, now=claim_at,
            )
    final = env["db"].query_one("SELECT * FROM work_items WHERE id=?", (wi["id"],))
    assert final["status"] == "NEEDS_ATTENTION" and final["attention_reason"] == "DELIVERY_EXHAUSTED"
    # replace binding: NEEDS_ATTENTION not requeued or altered
    req = env["bindings"].create_binding_request(w, t, replace_existing=True, now="2026-12-19T03:00:00.000Z")
    b2 = env["bindings"].bind_with_code(
        req["code"], profile_name="demo", profile_home_hash=PROFILE_HASH,
        session_key=SESSION_KEY_B, session_id="local-bbbbbbbb", surface="local",
        now="2026-12-19T03:00:01.000Z",
    )
    assert b2["binding_epoch"] == 2
    final2 = env["db"].query_one("SELECT * FROM work_items WHERE id=?", (wi["id"],))
    assert final2["status"] == "NEEDS_ATTENTION" and final2["attention_reason"] == "DELIVERY_EXHAUSTED"
    assert env["db"].query_one("SELECT COUNT(*) AS c FROM host_outbox WHERE task_id=? AND binding_epoch=2", (t,))["c"] == 0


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
        "idempotency_key": "http-create", "expected_revision": 0,
        "head_question": "HTTP bridge NAS", "workspace_name": "家庭",
    })
    w, t = created["workspace_id"], created["task"]["task_id"]
    init = cands.commit_initial_candidates({
        "idempotency_key": "http-init", "expected_revision": 1, "workspace_id": w, "task_id": t,
        "candidates": _initial_doc(t, 1),
    })
    sel = cands.select_candidates({
        "idempotency_key": "http-sel", "expected_revision": 2, "workspace_id": w, "task_id": t,
        "candidate_set_id": init["candidate_set"]["candidate_set_id"],
        "candidate_ids": [init["candidate_set"]["candidates"][0]["candidate_id"]],
    })
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18741") as client:
        pair = client.post("/api/v1/auth/pair", json={"code": auth.create_pairing_code()["code"]})
        assert pair.status_code == 200, pair.text
        yield {
            "client": client, "app": app, "cfg": cfg, "db": db, "auth": auth,
            "w": w, "t": t, "qid": sel["active_question_id"], "csrf": pair.json()["csrf_token"],
        }
    db.close()


def test_http_panel_and_internal_host_bridge_flow(web):
    c = web["client"]
    tok = web["auth"].get_agent_token()
    h = {"Authorization": f"Bearer {tok}"}
    # panel status starts disconnected; GET and request need panel session/csrf
    st = c.get(f"/api/v1/panel/tasks/{web['t']}/host-binding")
    assert st.status_code == 200 and st.json()["connected"] is False
    r = c.post(f"/api/v1/panel/tasks/{web['t']}/host-binding/request", json={},
               headers={"X-AskMe-CSRF": web["csrf"]})
    assert r.status_code == 200, r.text
    code = r.json()["code"]
    assert code and "code" in r.json()
    # internal bind without auth rejected
    bind_body = {
        "code": code, "profile_name": "demo", "profile_home_hash": PROFILE_HASH,
        "session_key": SESSION_KEY_A, "session_id": "local-aaaaaaaa", "surface": "local",
    }
    bad = c.post("/internal/host/bindings", json=bind_body)
    assert bad.status_code in (401, 403)
    bound = c.post("/internal/host/bindings", json=bind_body, headers=h)
    assert bound.status_code == 200, bound.text
    b = bound.json()["binding"]
    assert b["status"] == "ACTIVE" and b["binding_epoch"] == 1
    assert SESSION_KEY_A not in bound.text and tok not in bound.text
    # panel status now connected and sanitized
    st = c.get(f"/api/v1/panel/tasks/{web['t']}/host-binding")
    body_txt = st.text
    assert st.json()["connected"] is True and st.json()["status"] == "connected"
    assert SESSION_KEY_A not in body_txt and b["binding_id"] not in body_txt and tok not in body_txt
    # submit answer through panel => outbox bound to new binding epoch
    ans = c.post(
        f"/api/v1/panel/tasks/{web['t']}/answers",
        json={
            "schema_version": "1.0", "idempotency_key": "http-ans", "expected_revision": 3,
            "question_id": web["qid"], "exit_kind": "FREE", "raw_text": "HTTP-RAW-MARKER 私有预算 3000",
        },
        headers={"X-AskMe-CSRF": web["csrf"]},
    )
    assert ans.status_code == 200, ans.text
    wi = web["db"].query_one("SELECT * FROM work_items WHERE kind='ANALYSIS' AND task_id=?", (web["t"],))
    out = c.get(f"/internal/host/outbox?binding_id={b['binding_id']}", headers=h)
    assert out.status_code == 200, out.text
    items = out.json()["items"]
    assert len(items) == 1 and items[0]["work_item_id"] == wi["id"]
    assert "HTTP-RAW-MARKER" not in out.text and tok not in out.text
    claim = c.post(f"/internal/host/work-items/{wi['id']}/claim",
                   json={"binding_id": b["binding_id"], "binding_epoch": 1}, headers=h)
    assert claim.status_code == 200, claim.text
    claim_body = claim.json()
    assert claim_body["work_item"]["status"] == "CLAIMED" and claim_body["claim_token"]
    delivered = c.post(f"/internal/host/work-items/{wi['id']}/delivered",
                       json={"claim_token": claim_body["claim_token"], "binding_id": b["binding_id"], "binding_epoch": 1},
                       headers=h)
    assert delivered.status_code == 200, delivered.text
    assert delivered.json()["work_item"]["status"] == "DELIVERED"
    before_started = web["db"].query_one("SELECT redelivery_after FROM work_items WHERE id=?", (wi["id"],))["redelivery_after"]
    # started ack: Agent actually began the turn -> host_started_at set, redelivery extended
    noauth_started = c.post(f"/internal/host/work-items/{wi['id']}/started", json={"binding_id": b["binding_id"]})
    assert noauth_started.status_code in (401, 403)
    started = c.post(f"/internal/host/work-items/{wi['id']}/started",
                     json={"binding_id": b["binding_id"], "binding_epoch": 1}, headers=h)
    assert started.status_code == 200, started.text
    started_body = started.json()["work_item"]
    assert started_body["status"] == "DELIVERED"
    assert started_body["host_started_at"]
    after_started = web["db"].query_one("SELECT host_started_at, redelivery_after FROM work_items WHERE id=?", (wi["id"],))
    assert after_started["host_started_at"]
    wait, extended = parse_iso(before_started), parse_iso(after_started["redelivery_after"])
    assert extended > wait + timedelta(seconds=300)
    hb = c.post(f"/internal/host/bindings/{b['binding_id']}/heartbeat",
                json={"profile_name": "demo", "surface": "local"}, headers=h)
    assert hb.status_code == 200, hb.text
    # revoke from panel
    rev = c.post(f"/api/v1/panel/tasks/{web['t']}/host-binding/revoke", json={},
                 headers={"X-AskMe-CSRF": web["csrf"]})
    assert rev.status_code == 200 and rev.json()["host_binding"]["connected"] is False
    out2 = c.get(f"/internal/host/outbox?binding_id={b['binding_id']}", headers=h)
    assert out2.status_code == 409
