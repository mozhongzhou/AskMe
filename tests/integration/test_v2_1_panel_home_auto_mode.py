"""2.x: Panel home launch, auto-connect (no matching code), and interview modes."""
from __future__ import annotations

import json

import pytest

from fastapi.testclient import TestClient

from askme.adapters.http.app import create_app
from askme.adapters.mcp.dispatch import dispatch_tool
from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import run_migrations
from askme.application.analysis_service import AnalysisService
from askme.application.answers_service import AnswerService
from askme.application.candidates_service import CandidateService
from askme.application.context_assembler import ContextAssembler, _coach_material_excerpt
from askme.application.host_binding_service import HostBindingService
from askme.application.launch_service import create_panel_launch
from askme.application.tasks_service import TaskService
from askme.application.tx import UnitOfWork
from askme.config import PROJECT_ROOT, load_config


def _setup(tmp_path, opening_mode="opening_set"):
    overrides = {"storage.data_dir": str(tmp_path / "home"), "server.port": 18745}
    if opening_mode:
        overrides["product.opening.mode"] = opening_mode
    cfg = load_config(env={}, overrides=overrides)
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    run_migrations(db, PROJECT_ROOT / "migrations")
    return cfg, db


def _reopen_cfg(tmp_path):
    cfg = load_config(env={}, overrides={"storage.data_dir": str(tmp_path / "home"), "server.port": 18745})
    return cfg, Database(cfg.db_path)


def _create(cfg, db, *, mode="brainstorm"):
    tasks = TaskService(db, cfg)
    out = tasks.create_task({
        "idempotency_key": "v21-create", "expected_revision": 0,
        "head_question": "我想配一台低维护 NAS", "workspace_name": "家庭",
        "interview_mode": mode,
    })
    return out["workspace_id"], out["task"]["task_id"]


def _cands(task_id, rev, n=3, prefix="c"):
    return {
        "schema_version": "1.1", "task_id": task_id, "based_on_task_revision": rev,
        "candidates": [{
            "candidate_id": f"{prefix}{i}", "text": f"方向{i}要确认什么？", "angle_tag": f"A{i}",
            "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
            "source_refs": [], "options": ["选项一", "选项二"], "recommended_order": i,
        } for i in range(n)],
    }


def _delta(task_id, answer_id, rev, *, n=2, mode="deliberation", tag="x"):
    return {
        "schema_version": "1.1", "op_id": f"op-v21-{tag}-0001", "task_id": task_id, "answer_id": answer_id,
        "based_on_task_revision": rev,
        "answer_feedback": {"summary": "收到"},
        "info_node_proposals": [{
            "proposal_id": "summary-1", "kind": "DERIVED_SUMMARY",
            "content": "用户说明了预算与维护偏好。",
            "source_refs": [f"answer:{answer_id}"], "sensitivity": "NORMAL",
            "task_activation_proposal": "ACTIVATE",
        }], "relations": [], "premise_checks": [], "conflict_proposals": [],
        "coverage_update": {"touched_areas": ["预算"], "open_questions": []},
        "candidate_set": {"generation_mode": mode, "candidates": [{
            "candidate_id": f"{tag}{i}", "text": f"{tag}后续问题{i}？", "angle_tag": f"T{i}",
            "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
            "source_refs": [f"answer:{answer_id}"], "options": ["选项一", "选项二"], "recommended_order": i,
        } for i in range(n)]},
        "evidence_refs": [],
    }


def _host_generate_opening(cfg, db, tid, *, texts=None):
    """Simulate the host Agent handling an OPENING Work Item via Context + MCP-equivalent service."""
    wi = db.query_one(
        "SELECT * FROM work_items WHERE task_id=? AND kind='OPENING' ORDER BY created_at DESC, id DESC LIMIT 1",
        (tid,),
    )
    assert wi is not None and wi["status"] in ("OPEN", "CLAIMED", "DELIVERED", "RETRYABLE")
    task = db.query_one("SELECT * FROM tasks WHERE id=?", (tid,))
    ctx = ContextAssembler(db, cfg).build(
        workspace_id=task["workspace_id"], task_id=tid, purpose="work_item", work_item_id=wi["id"]
    )
    opening = ctx["opening"]
    n = int(opening["max_questions"])
    chosen = list(texts) if texts is not None else [f"协作 Agent 首批问题 {i + 1}？" for i in range(n)]
    assert len(chosen) == n
    doc = {
        "schema_version": "1.1", "task_id": tid, "based_on_task_revision": ctx["task_revision"],
        "candidates": [{
            "candidate_id": f"agent-open-{i}", "text": text, "angle_tag": f"角度{i}",
            "why_asked": {"purpose": "先了解你的处境", "wanted_info": f"第{i}个关键信息", "helps_with": "决定下一步从哪切入"},
            "source_refs": [f"task:{tid}"], "options": ["选项一", "选项二"], "recommended_order": i,
        } for i, text in enumerate(chosen)],
    }
    return CandidateService(db, cfg).commit_initial_candidates({
        "schema_version": "1.0", "idempotency_key": f"opening-{wi['id']}",
        "expected_revision": ctx["task_revision"], "workspace_id": task["workspace_id"],
        "task_id": tid, "work_item_id": wi["id"], "candidates": doc,
    }, actor={"actor_type": "HOST_AGENT", "source_channel": "mcp", "actor_id": "test-host"})


def _start_opening(client, headers, cfg, db, tid, *, texts=None):
    r = client.post(f"/api/v1/panel/tasks/{tid}/opening", json={}, headers=headers)
    assert r.status_code == 200, r.text
    assert r.json()["queued"] is True and r.json()["seeded"] is False
    return r, _host_generate_opening(cfg, db, tid, texts=texts)


def test_home_launch_without_task_and_auto_connect_offer(tmp_path):
    cfg, db = _setup(tmp_path)
    w, t = _create(cfg, db)
    # no task -> Panel home ticket
    home = create_panel_launch(db, cfg)
    assert home["task_id"] is None and home["purpose"] == "OPEN_PANEL"
    assert "#launch=" in home["launch_url"] and "task=" not in home["launch_url"]
    assert home["auto_connect_available"] is False

    # Hermes plugin registers an offer (real session route, no code shown to user)
    bindings = HostBindingService(db, cfg)
    offer = bindings.create_auto_connect_offer(
        profile_name="demo", profile_home_hash="a" * 64, session_key="agent:demo:local:dm:session123",
        session_id="session123", surface="local", host_kind="gateway", ttl_seconds=900,
    )
    assert offer["offer_id"].startswith("acoff_")
    launch = create_panel_launch(db, cfg)
    assert launch["auto_connect_available"] is True
    assert launch["task_id"] is None
    ticket = launch["launch_url"].split("#launch=", 1)[1]

    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        r = client.post("/api/v1/auth/launch", json={"ticket": ticket})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["task_id"] is None and body["auto_connect_available"] is True
        sess = client.get("/api/v1/session")
        assert sess.status_code == 200 and sess.json()["auto_connect_available"] is True
        csrf = sess.json()["csrf_token"]
        # user picks an existing task in Panel -> auto-bind, no matching code
        auto = client.post(f"/api/v1/panel/tasks/{t}/host-binding/auto", headers={"X-AskMe-CSRF": csrf}, json={})
        assert auto.status_code == 200, auto.text
        data = auto.json()
        assert data["connected"] is True and data["reason"] == "BOUND"
        assert data["host_binding"]["connected"] is True
        # plugin sync endpoint lists the active binding with durable session key
        active = bindings.list_active_for_profile(
            profile_name="demo", profile_home_hash="a" * 64, host_kind="gateway",
        )
        assert len(active) == 1
        assert active[0]["task_id"] == t
        assert active[0]["session_key"] == "agent:demo:local:dm:session123"
        # re-selecting the same task is idempotent
        again = client.post(f"/api/v1/panel/tasks/{t}/host-binding/auto", headers={"X-AskMe-CSRF": csrf}, json={})
        assert again.status_code == 200 and again.json()["reason"] == "ALREADY_BOUND"
    db.close()


def test_manual_panel_without_offer_reports_no_launch_offer(tmp_path):
    cfg, db = _setup(tmp_path)
    _w, t = _create(cfg, db)
    launch = create_panel_launch(db, cfg, task_id=t)
    ticket = launch["launch_url"].split("#launch=", 1)[1].split("&task=")[0]
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        r = client.post("/api/v1/auth/launch", json={"ticket": ticket})
        assert r.status_code == 200 and r.json()["auto_connect_available"] is False
        auto = client.post(f"/api/v1/panel/tasks/{t}/host-binding/auto",
                           headers={"X-AskMe-CSRF": r.json()["csrf_token"]}, json={})
        assert auto.status_code == 200
        assert auto.json()["connected"] is False and auto.json()["reason"] == "NO_LAUNCH_OFFER"
    db.close()


def test_interview_mode_switch_endpoint_and_deliberation_batch_gate(tmp_path):
    cfg, db = _setup(tmp_path)
    tasks, cands = TaskService(db, cfg), CandidateService(db, cfg)
    answers, analysis = AnswerService(db, cfg), AnalysisService(db, cfg)
    w, t = _create(cfg, db, mode="deliberation")
    init = cands.commit_initial_candidates({
        "idempotency_key": "v21-init", "expected_revision": 1, "workspace_id": w, "task_id": t,
        "candidates": _cands(t, 1, 3),
    })
    cset = init["candidate_set"]["candidate_set_id"]
    ids = [c["candidate_id"] for c in init["candidate_set"]["candidates"]]
    sel = cands.select_candidates({
        "idempotency_key": "v21-sel", "expected_revision": 2, "workspace_id": w, "task_id": t,
        "candidate_set_id": cset, "candidate_ids": ids[:2],
    })
    q1, q2 = sel["question_nodes"][0], sel["question_nodes"][1]
    a1 = answers.submit_answer({
        "idempotency_key": "v21-a1", "expected_revision": 3, "workspace_id": w, "task_id": t,
        "question_id": q1["question_id"], "exit_kind": "FREE", "raw_text": "方向一回答",
    })
    # answer 1 analysis still has another open question in the batch -> candidates suppressed
    c1 = analysis.commit_analysis({
        "idempotency_key": "v21-c1", "expected_revision": 4, "workspace_id": w, "task_id": t,
        "delta": _delta(t, a1["answer"]["answer_id"], 4, n=2, tag="s1"),
    })
    assert c1["candidates_suppressed"] is True and c1["candidate_set"] is None
    assert db.query_one("SELECT COUNT(*) c FROM candidate_sets WHERE task_id=?", (t,))["c"] == 1

    a2 = answers.submit_answer({
        "idempotency_key": "v21-a2", "expected_revision": 5, "workspace_id": w, "task_id": t,
        "question_id": q2["question_id"], "exit_kind": "FREE", "raw_text": "方向二回答",
    })
    c2 = analysis.commit_analysis({
        "idempotency_key": "v21-c2", "expected_revision": 6, "workspace_id": w, "task_id": t,
        "delta": _delta(t, a2["answer"]["answer_id"], 6, n=3, tag="d3"),
    })
    assert c2["candidates_suppressed"] is False
    assert c2["candidate_set"]["generation_mode"] == "deliberation"
    assert len(c2["candidate_set"]["candidates"]) == 3

    # Panel endpoint switches the task to brainstorm and persists it
    launch = create_panel_launch(db, cfg, task_id=t)
    ticket = launch["launch_url"].split("#launch=", 1)[1].split("&task=")[0]
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        r = client.post("/api/v1/auth/launch", json={"ticket": ticket})
        assert r.status_code == 200
        csrf = r.json()["csrf_token"]
        detail = client.get(f"/api/v1/panel/tasks/{t}")
        assert detail.status_code == 200 and detail.json()["interview_mode"] == "deliberation"
        rev = detail.json()["task"]["revision"]
        upd = client.put(f"/api/v1/panel/tasks/{t}/interview-mode",
                         headers={"X-AskMe-CSRF": csrf}, json={"mode": "brainstorm", "expected_revision": rev})
        assert upd.status_code == 200, upd.text
        assert upd.json()["changed"] is True and upd.json()["interview_mode"] == "brainstorm"
        detail2 = client.get(f"/api/v1/panel/tasks/{t}")
        assert detail2.json()["interview_mode"] == "brainstorm"
        assert detail2.json()["task"]["revision"] == rev + 1
        ev = db.query_one("SELECT * FROM events WHERE task_id=? AND event_type='TaskInterviewModeChanged'", (t,))
        assert ev is not None
    db.close()


def test_open_panel_in_system_browser_is_single_step(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from askme.adapters.mcp.dispatch import dispatch_tool
    from askme.application import launch_service

    cfg, db = _setup(tmp_path)
    _w, t = _create(cfg, db)
    opened = []
    res = launch_service.open_panel_in_browser(db, cfg, task_id=t, opener=opened.append)
    assert res["opened"] is True and opened == [res["launch_url"]]
    assert f"task={t}" in res["launch_url"]

    mcp_opened = []
    monkeypatch.setattr(launch_service, "open_url_in_browser", lambda url, **kw: (mcp_opened.append(url) or True))
    state = SimpleNamespace(db=db, config=cfg)
    env = dispatch_tool(state, "askme_get_panel_launch", {
        "schema_version": "1.0", "open_browser": True,
    }, {"actor_type": "HOST_AGENT", "source_channel": "mcp"})
    assert env["ok"] is True
    assert env["result"]["opened"] is True
    assert mcp_opened == [env["result"]["launch_url"]]
    assert env["result"]["task_id"] is None
    assert "task=" not in env["result"]["launch_url"]
    db.close()


def test_logout_landing_has_no_pairing_code_and_local_reentry_works(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        home = client.get("/")
        assert home.status_code == 200
        assert "welcome-view" in home.text and "pair-code" not in home.text
        assert 'id="home-view"' not in home.text  # home landing removed; direct panel entry
        assert "askme pair" not in home.text and "配对码" not in home.text.split("工作台，直接进入即可", 1)[0]
        # direct localhost entry: no pairing code
        r = client.post("/api/v1/auth/local-session", json={})
        assert r.status_code == 200, r.text
        sess = client.get("/api/v1/session")
        assert sess.status_code == 200 and sess.json()["authenticated"] is True
        csrf = sess.json()["csrf_token"]
        out = client.post("/api/v1/auth/logout", headers={"X-AskMe-CSRF": csrf}, json={})
        assert out.status_code == 200
        assert client.get("/api/v1/session").status_code == 401
        # one click re-entry after logout, still no code
        again = client.post("/api/v1/auth/local-session", json={})
        assert again.status_code == 200
        assert client.get("/api/v1/session").status_code == 200
        # non-local Host / Origin / cross-site requests cannot mint a Panel session
        remote = client.post("/api/v1/auth/local-session", json={}, headers={"Host": "evil.example"})
        assert remote.status_code == 403
        cross_site = client.post("/api/v1/auth/local-session", json={}, headers={"Sec-Fetch-Site": "cross-site"})
        assert cross_site.status_code == 403
        bad_origin = client.post("/api/v1/auth/local-session", json={}, headers={"Origin": "https://evil.example"})
        assert bad_origin.status_code == 403
    db.close()


def test_panel_create_task_starts_with_root_and_generates_only_after_start(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        h = {"X-AskMe-CSRF": csrf}
        created = client.post("/api/v1/panel/tasks", json={
            "idempotency_key": "seed-ui-0001", "head_question": "如何开始系统学习摄影",
            "workspace_name": "摄影", "interview_mode": "brainstorm",
        }, headers=h)
        assert created.status_code == 200, created.text
        data = created.json()
        tid = data["task"]["task_id"]
        assert "opening" not in data  # no automatic vague questions on create
        detail = client.get(f"/api/v1/panel/tasks/{tid}").json()["task"]
        assert detail["questioning_method"] is None
        assert detail["opening_request"] is None
        graph = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        assert not any(n["type"] == "Question" for n in graph["nodes"])
        root = next(n for n in graph["nodes"] if n["type"] == "TaskRoot")
        assert root["data"]["questioning_method"] is None
        # generation is gated: no default method -> rejected
        early = client.post(f"/api/v1/panel/tasks/{tid}/opening", json={}, headers=h)
        assert early.status_code == 400
        assert "默认追问方式" in early.json()["error"]["message"]
        # step 1: choose default method on the root node
        chosen = client.put(f"/api/v1/panel/tasks/{tid}/questioning-method", json={"method": "handoff"}, headers=h)
        assert chosen.status_code == 200, chosen.text
        # step 2: click start -> an OPENING Work Item is queued; no local questions yet
        started = client.post(f"/api/v1/panel/tasks/{tid}/opening", json={}, headers=h)
        assert started.status_code == 200, started.text
        body = started.json()
        assert body["seeded"] is False and body["queued"] is True
        assert body["questioning_method"] == "handoff"
        assert body["work_item"]["kind"] == "OPENING" and body["work_item"]["status"] == "OPEN"
        assert body["task"]["opening_request"]["status"] == "OPEN"
        graph_queued = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        assert not any(n["type"] == "Question" for n in graph_queued["nodes"])
        # step 3: the host Agent reads Context and submits the first questions
        texts = ["你学摄影想先弄懂器材，还是先学会看懂好照片？", "你过去试过哪些入门方法，卡在哪里？", "能不能举一张你希望拍出来的照片？"]
        committed = _host_generate_opening(cfg, db, tid, texts=texts)
        assert committed["candidate_set"]["status"] == "SELECTED"
        assert committed["turn"]["state"] == "QUESTION_ACTIVE"
        graph2 = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        qs = [n for n in graph2["nodes"] if n["type"] == "Question"]
        assert len(qs) == 3
        assert {q["data"]["text"] for q in qs} == set(texts)
        assert all(q["data"]["questioning_method"] == "handoff" for q in qs)
        assert len([q for q in qs if q["data"]["status"] == "ACTIVE"]) == 3
        root2 = next(n for n in graph2["nodes"] if n["type"] == "TaskRoot")
        assert all(q["data"]["parent_question_id"] is None for q in qs)
        root_targets = {e["target"] for e in graph2["edges"] if e["source"] == root2["id"]}
        assert not any(t.startswith("info_node:") for t in root_targets)
        detail2 = client.get(f"/api/v1/panel/tasks/{tid}").json()["task"]
        assert detail2["opening_request"]["status"] == "COMPLETED"
        wi = db.query_one("SELECT * FROM work_items WHERE task_id=? AND kind='OPENING'", (tid,))
        assert wi["status"] == "COMPLETED"
        # idempotent: second start does nothing
        again = client.post(f"/api/v1/panel/tasks/{tid}/opening", json={}, headers=h)
        assert again.status_code == 200 and again.json()["seeded"] is False and again.json()["queued"] is False
    db.close()


def test_empty_existing_task_can_be_healed_with_opening_questions(tmp_path):
    cfg, db = _setup(tmp_path, opening_mode=None)
    w, t = _create(cfg, db)  # legacy task created without opening seed
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        before = client.get(f"/api/v1/panel/tasks/{t}/graph").json()
        assert not any(n["type"] == "Question" for n in before["nodes"])
        h = {"X-AskMe-CSRF": csrf}
        early = client.post(f"/api/v1/panel/tasks/{t}/opening", json={}, headers=h)
        assert early.status_code == 400
        setm = client.put(f"/api/v1/panel/tasks/{t}/questioning-method", json={"method": "handoff"}, headers=h)
        assert setm.status_code == 200, setm.text
        healed = client.post(f"/api/v1/panel/tasks/{t}/opening", json={}, headers=h)
        assert healed.status_code == 200, healed.text
        assert healed.json()["queued"] is True and healed.json()["seeded"] is False
        texts = ["你想先拿到可直接照做的方案，还是先理清取舍？", "你手头已经有哪些条件和尝试？", "哪些做法是你一开始就不想要的？"]
        _host_generate_opening(cfg, db, t, texts=texts)
        again = client.post(f"/api/v1/panel/tasks/{t}/opening", json={}, headers={"X-AskMe-CSRF": csrf})
        assert again.status_code == 200 and again.json()["seeded"] is False
        graph = client.get(f"/api/v1/panel/tasks/{t}/graph").json()
        qs = [n for n in graph["nodes"] if n["type"] == "Question"]
        assert len(qs) == 3 and {q["data"]["text"] for q in qs} == set(texts)
        assert all(q["data"]["questioning_method"] == "handoff" for q in qs)
    db.close()


def test_opening_context_passes_method_instruction_to_host_agent(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        h = {"X-AskMe-CSRF": csrf}
        created = client.post("/api/v1/panel/tasks", json={
            "idempotency_key": "opening-ctx-0001", "head_question": "要不要换工作",
            "workspace_name": "决策", "interview_mode": "brainstorm",
        }, headers=h).json()
        tid = created["task"]["task_id"]
        assert client.put(f"/api/v1/panel/tasks/{tid}/questioning-method", json={"method": "handoff"}, headers=h).status_code == 200
        assert client.post(f"/api/v1/panel/tasks/{tid}/opening", json={}, headers=h).status_code == 200
        wi = db.query_one("SELECT * FROM work_items WHERE task_id=? AND kind='OPENING'", (tid,))
        task = db.query_one("SELECT * FROM tasks WHERE id=?", (tid,))
        pkt = ContextAssembler(db, cfg).build(
            workspace_id=task["workspace_id"], task_id=tid, purpose="work_item", work_item_id=wi["id"]
        )
        assert pkt["work_item"]["kind"] == "OPENING"
        opening = pkt["opening"]
        assert opening["questioning_method"] == "handoff" and opening["questioning_method_label"] == "谋定追问"
        assert "取舍" in opening["questioning_method_instruction"]
        assert opening["opening_mode"] == "opening_set" and opening["max_questions"] == 3
        # Custom method instruction is injected verbatim for the host Agent.
        created2 = client.post("/api/v1/panel/tasks", json={
            "idempotency_key": "opening-ctx-0002", "head_question": "怎么判断一个项目值不值得做",
            "workspace_name": "决策", "interview_mode": "brainstorm",
        }, headers=h).json()
        tid2 = created2["task"]["task_id"]
        custom_text = "每轮先追问一个反例，再追问一个具体例子；不要重复我已经说过的内容。"
        assert client.put(f"/api/v1/panel/tasks/{tid2}/questioning-method",
                          json={"method": "custom", "instruction": custom_text}, headers=h).status_code == 200
        assert client.post(f"/api/v1/panel/tasks/{tid2}/opening", json={}, headers=h).status_code == 200
        wi2 = db.query_one("SELECT * FROM work_items WHERE task_id=? AND kind='OPENING'", (tid2,))
        task2 = db.query_one("SELECT * FROM tasks WHERE id=?", (tid2,))
        pkt2 = ContextAssembler(db, cfg).build(
            workspace_id=task2["workspace_id"], task_id=tid2, purpose="work_item", work_item_id=wi2["id"]
        )
        assert pkt2["opening"]["questioning_method"] == "custom"
        assert pkt2["opening"]["questioning_method_instruction"].startswith(custom_text)
        assert "输出语言" in pkt2["opening"]["questioning_method_instruction"]
    db.close()


def test_questioning_method_is_defined_and_user_can_switch_it(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        created = client.post("/api/v1/panel/tasks", json={
            "idempotency_key": "method-ui-0001", "head_question": "如何看待美国中期选举",
            "workspace_name": "时事", "interview_mode": "brainstorm",
        }, headers={"X-AskMe-CSRF": csrf})
        data = created.json()
        tid = data["task"]["task_id"]
        assert "opening" not in data
        g0 = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        assert not any(n["type"] == "Question" for n in g0["nodes"])
        set_default = client.put(
            f"/api/v1/panel/tasks/{tid}/questioning-method",
            json={"method": "handoff"}, headers={"X-AskMe-CSRF": csrf},
        )
        assert set_default.status_code == 200, set_default.text
        started = client.post(
            f"/api/v1/panel/tasks/{tid}/opening", json={}, headers={"X-AskMe-CSRF": csrf},
        )
        assert started.status_code == 200 and started.json()["questioning_method"] == "handoff"
        _host_generate_opening(cfg, db, tid)
        catalog_resp = client.get("/api/v1/panel/questioning-methods")
        assert catalog_resp.status_code == 200
        catalog = {m["id"]: m for m in catalog_resp.json()["methods"]}
        assert set(catalog) == {"handoff", "custom"}
        assert catalog["custom"]["built_in"] is False and catalog["handoff"]["built_in"] is True
        assert "成功标准" in catalog["handoff"]["instruction"] and len(catalog["handoff"]["instruction"]) > 40
        graph = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        qs = [n for n in graph["nodes"] if n["type"] == "Question"]
        assert qs and all(q["data"]["questioning_method"] == "handoff" for q in qs)
        qid = qs[0]["ref_id"]
        changed = client.put(
            f"/api/v1/panel/tasks/{tid}/questions/{qid}/questioning-method",
            json={"method": "handoff"}, headers={"X-AskMe-CSRF": csrf},
        )
        assert changed.status_code == 200, changed.text
        assert changed.json()["questioning_method"] == "handoff"
        graph2 = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        q2 = next(n for n in graph2["nodes"] if n["type"] == "Question" and n["ref_id"] == qid)
        assert q2["data"]["questioning_method"] == "handoff"
        bad = client.put(
            f"/api/v1/panel/tasks/{tid}/questions/{qid}/questioning-method",
            json={"method": "not-a-method"}, headers={"X-AskMe-CSRF": csrf},
        )
        assert bad.status_code == 400
        # root-node task-level default applies to all open/queued questions
        root_changed = client.put(
            f"/api/v1/panel/tasks/{tid}/questioning-method",
            json={"method": "handoff"}, headers={"X-AskMe-CSRF": csrf},
        )
        assert root_changed.status_code == 200, root_changed.text
        assert root_changed.json()["questions_updated"] == 2
        assert root_changed.json()["questions_skipped_overridden"] == 1
        detail = client.get(f"/api/v1/panel/tasks/{tid}").json()
        assert detail["task"]["questioning_method"] == "handoff"
        graph3 = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        qs3 = [n for n in graph3["nodes"] if n["type"] == "Question"]
        # individually adjusted node keeps its override; untouched nodes follow the root default
        assert next(q for q in qs3 if q["ref_id"] == qid)["data"]["questioning_method"] == "handoff"
        assert all(q["data"]["questioning_method"] == "handoff" for q in qs3 if q["ref_id"] != qid)
        root3 = next(n for n in graph3["nodes"] if n["type"] == "TaskRoot")
        assert root3["data"]["questioning_method"] == "handoff"
        from askme.application.context_assembler import ContextAssembler as _CA
        p3 = _CA(db, cfg).build(workspace_id=detail["task"]["workspace_id"], task_id=tid)
        assert p3["turn"]["active_question"]["questioning_method_instruction"].startswith(catalog["handoff"]["instruction"])
        assert p3["output_language"] == "zh"
        assert p3["language_directive"] and p3["language_directive"] in p3["turn"]["active_question"]["questioning_method_instruction"]
        # custom method requires user-written instruction and is injected into Context Packet
        bad_custom = client.put(
            f"/api/v1/panel/tasks/{tid}/questioning-method",
            json={"method": "custom", "instruction": "   "}, headers={"X-AskMe-CSRF": csrf},
        )
        assert bad_custom.status_code == 400
        text = "每轮先追问一个反例，再追问一个具体例子；不要重复我已经说过的内容。"
        custom = client.put(
            f"/api/v1/panel/tasks/{tid}/questioning-method",
            json={"method": "custom", "instruction": text}, headers={"X-AskMe-CSRF": csrf},
        )
        assert custom.status_code == 200, custom.text
        detail_c = client.get(f"/api/v1/panel/tasks/{tid}").json()["task"]
        assert detail_c["questioning_method"] == "custom"
        assert detail_c["questioning_method_instruction"] == text
        # per-question override can also opt into the task custom method
        q_custom = client.put(
            f"/api/v1/panel/tasks/{tid}/questions/{qid}/questioning-method",
            json={"method": "custom"}, headers={"X-AskMe-CSRF": csrf},
        )
        assert q_custom.status_code == 200, q_custom.text
        graph4 = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        assert all(n["data"]["questioning_method"] == "custom" for n in graph4["nodes"] if n["type"] == "Question")
        from askme.application.context_assembler import ContextAssembler
        packet = ContextAssembler(db, cfg).build(workspace_id=detail_c["workspace_id"], task_id=tid)
        aq = packet["turn"]["active_question"]
        assert aq["questioning_method"] == "custom" and aq["questioning_method_label"] == "自定义"
        assert aq["questioning_method_instruction"].startswith(text)
    db.close()


def test_answers_on_different_active_questions_can_be_pending_together(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        h = {"X-AskMe-CSRF": csrf}
        created = client.post("/api/v1/panel/tasks", json={
            "idempotency_key": "concurrent-ui-0001", "head_question": "如何看待美国中期选举",
            "workspace_name": "时事", "interview_mode": "brainstorm",
        }, headers=h).json()
        tid = created["task"]["task_id"]
        setm = client.put(f"/api/v1/panel/tasks/{tid}/questioning-method", json={"method": "handoff"}, headers=h)
        assert setm.status_code == 200, setm.text
        started = client.post(f"/api/v1/panel/tasks/{tid}/opening", json={}, headers=h)
        assert started.status_code == 200, started.text
        _host_generate_opening(cfg, db, tid)
        graph = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        qs = [n["ref_id"] for n in graph["nodes"] if n["type"] == "Question" and n["data"]["status"] == "ACTIVE"]
        assert len(qs) == 3
        # answer two different ACTIVE questions back-to-back without waiting for analysis
        a = {}
        for i, qid in enumerate(qs[:2]):
            rev = client.get(f"/api/v1/panel/tasks/{tid}").json()["task"]["revision"]
            r = client.post(f"/api/v1/panel/tasks/{tid}/answers", json={
                "schema_version": "1.0", "idempotency_key": f"concurrent-ans-{i}",
                "expected_revision": rev, "question_id": qid,
                "exit_kind": "FREE", "raw_text": f"回答 {i}",
            }, headers=h)
            assert r.status_code == 200, r.text
            a[qid] = r.json()
        rows = db.query("SELECT status, answer_id FROM analyses WHERE task_id=? ORDER BY created_at, id", (tid,))
        assert len(rows) == 2 and {r["status"] for r in rows} == {"PENDING"}
        wis = db.query("SELECT kind, status FROM work_items WHERE task_id=? AND kind='ANALYSIS'", (tid,))
        assert len(wis) == 2 and all(w["kind"] == "ANALYSIS" for w in wis)
        graph2 = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        by_q = {n["ref_id"]: n["data"]["status"] for n in graph2["nodes"] if n["type"] == "Question"}
        assert by_q[qs[0]] == "ANSWERED" and by_q[qs[1]] == "ANSWERED" and by_q[qs[2]] == "ACTIVE"
    db.close()


def test_panel_delete_task_hides_it_and_soft_deletes(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        h = {"X-AskMe-CSRF": csrf}
        created = client.post("/api/v1/panel/tasks", json={
            "idempotency_key": "delete-ui-0001", "head_question": "临时任务-准备删除",
            "workspace_name": "删除测试", "interview_mode": "brainstorm",
        }, headers=h).json()
        tid = created["task"]["task_id"]
        assert any(t["task_id"] == tid for t in client.get("/api/v1/panel/tasks").json()["tasks"])
        deleted = client.delete(f"/api/v1/panel/tasks/{tid}", headers=h)
        assert deleted.status_code == 200, deleted.text
        assert deleted.json()["deleted"] is True
        assert all(t["task_id"] != tid for t in client.get("/api/v1/panel/tasks").json()["tasks"])
        row = db.query_one("SELECT status, deleted_at, archived_at FROM tasks WHERE id=?", (tid,))
        assert row["status"] == "ARCHIVED" and row["deleted_at"] and row["archived_at"]
        wis = db.query("SELECT status FROM work_items WHERE task_id=?", (tid,))
        assert all(w["status"] == "CANCELLED" for w in wis)
        again = client.delete(f"/api/v1/panel/tasks/{tid}", headers=h)
        assert again.status_code == 400
    db.close()


def test_panel_precreates_workspace_types_and_creates_task_inside_one(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        h = {"X-AskMe-CSRF": csrf}
        listing = client.get("/api/v1/panel/tasks").json()
        names = [w["name"] for w in listing["workspaces"] if w["is_default"]]
        assert names == ["谋定项目", "学习教练", "创作与写作", "生活决策", "其他"]
        created = client.post("/api/v1/panel/tasks", json={
            "idempotency_key": "workspace-default-0001", "head_question": "怎样安排今年的阅读计划",
            "workspace_id": "ws_default_learn", "interview_mode": "brainstorm",
        }, headers=h)
        assert created.status_code == 200, created.text
        data = created.json()
        assert data["task"]["workspace_id"] == "ws_default_learn"
        listing2 = client.get("/api/v1/panel/tasks").json()
        ws = next(w for w in listing2["workspaces"] if w["workspace_id"] == "ws_default_learn")
        assert ws["task_count"] == 1
        row = next(t for t in listing2["tasks"] if t["task_id"] == data["task"]["task_id"])
        assert row["workspace_name"] == "学习教练"
    db.close()


def test_panel_move_task_between_workspaces_and_delete_category(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        h = {"X-AskMe-CSRF": csrf}
        created = client.post("/api/v1/panel/tasks", json={
            "idempotency_key": "move-ws-0001", "head_question": "换工作区测试",
            "workspace_id": "ws_default_learn", "interview_mode": "brainstorm",
        }, headers=h).json()
        tid = created["task"]["task_id"]
        moved = client.put(f"/api/v1/panel/tasks/{tid}/workspace", json={"workspace_id": "ws_default_life"}, headers=h)
        assert moved.status_code == 200, moved.text
        assert moved.json()["workspace_name"] == "生活决策"
        listing = client.get("/api/v1/panel/tasks").json()
        row = next(t for t in listing["tasks"] if t["task_id"] == tid)
        assert row["workspace_id"] == "ws_default_life" and row["workspace_name"] == "生活决策"
        # non-empty workspace cannot be deleted
        blocked = client.delete("/api/v1/panel/workspaces/ws_default_life", headers=h)
        assert blocked.status_code == 400 and "任务" in blocked.json()["error"]["message"]
        # empty workspace can be deleted and is not re-seeded on next load
        deleted = client.delete("/api/v1/panel/workspaces/ws_default_learn", headers=h)
        assert deleted.status_code == 200, deleted.text
        listing2 = client.get("/api/v1/panel/tasks").json()
        ids = [w["workspace_id"] for w in listing2["workspaces"]]
        assert "ws_default_learn" not in ids and "ws_default_life" in ids
        # invalid target workspace is rejected
        bad = client.put(f"/api/v1/panel/tasks/{tid}/workspace", json={"workspace_id": "ws_missing"}, headers=h)
        assert bad.status_code == 400
    db.close()


def test_nonanswer_exits_work_in_precreated_default_workspace(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        h = {"X-AskMe-CSRF": csrf}
        created = client.post("/api/v1/panel/tasks", json={
            "idempotency_key": "nonanswer-ws-0001", "head_question": "如何看待美国中期选举",
            "workspace_id": "ws_default_learn", "interview_mode": "brainstorm",
        }, headers=h).json()
        tid = created["task"]["task_id"]
        assert created["task"]["workspace_id"] == "ws_default_learn"
        assert client.put(f"/api/v1/panel/tasks/{tid}/questioning-method", json={"method": "handoff"}, headers=h).status_code == 200
        assert client.post(f"/api/v1/panel/tasks/{tid}/opening", json={}, headers=h).status_code == 200
        _host_generate_opening(cfg, db, tid)
        g = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        qids = [n["ref_id"] for n in g["nodes"] if n["type"] == "Question" and n["data"]["status"] == "ACTIVE"]
        assert len(qids) == 3
        # Non-answer exits used to fail schema because ws_default_* was not 32-hex.
        for i, (kind, qid) in enumerate(zip(["SKIP", "UNSURE", "DONT_UNDERSTAND"], qids)):
            rev = client.get(f"/api/v1/panel/tasks/{tid}").json()["task"]["revision"]
            resp = client.post(f"/api/v1/panel/tasks/{tid}/answers", json={
                "schema_version": "1.0", "idempotency_key": f"nonanswer-{i}",
                "expected_revision": rev, "question_id": qid,
                "exit_kind": kind, "raw_text": "",
            }, headers=h)
            assert resp.status_code == 200, resp.text
            assert resp.json()["ok"] is True
        rows = db.query("SELECT exit_kind, raw_text FROM answers WHERE task_id=? ORDER BY exit_kind", (tid,))
        assert [r["exit_kind"] for r in rows] == ["DONT_UNDERSTAND", "SKIP", "UNSURE"]
        assert all(r["raw_text"] == "" for r in rows)
    db.close()


def test_answered_question_can_be_answered_again_with_supersedes(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        h = {"X-AskMe-CSRF": csrf}
        created = client.post("/api/v1/panel/tasks", json={
            "idempotency_key": "reanswer-0001", "head_question": "如何看待美国中期选举",
            "workspace_id": "ws_default_learn", "interview_mode": "brainstorm",
        }, headers=h).json()
        tid = created["task"]["task_id"]
        assert client.put(f"/api/v1/panel/tasks/{tid}/questioning-method", json={"method": "handoff"}, headers=h).status_code == 200
        assert client.post(f"/api/v1/panel/tasks/{tid}/opening", json={}, headers=h).status_code == 200
        _host_generate_opening(cfg, db, tid)
        g = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        qid = next(n["ref_id"] for n in g["nodes"] if n["type"] == "Question" and n["data"]["status"] == "ACTIVE")
        rev = client.get(f"/api/v1/panel/tasks/{tid}").json()["task"]["revision"]
        first = client.post(f"/api/v1/panel/tasks/{tid}/answers", json={
            "schema_version": "1.0", "idempotency_key": "reanswer-a1", "expected_revision": rev,
            "question_id": qid, "exit_kind": "FREE", "raw_text": "第一次回答（误点前）",
        }, headers=h)
        assert first.status_code == 200, first.text
        g1 = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        ans1 = next(n for n in g1["nodes"] if n["type"] == "Answer" and n["data"]["question_id"] == qid)
        a1 = ans1["ref_id"]
        assert ans1["data"]["analysis_status"] == "ANALYSIS_PENDING"
        # user abandons the analysis -> question stays ANSWERED, answer text retained
        ab = client.post(f"/api/v1/panel/tasks/{tid}/answers/{a1}/abandon", json={
            "idempotency_key": "reanswer-abandon", "reason_code": "USER_CANCELLED",
        }, headers=h)
        assert ab.status_code == 200, ab.text
        g2 = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        q2 = next(n for n in g2["nodes"] if n["type"] == "Question" and n["ref_id"] == qid)
        assert q2["data"]["status"] == "ANSWERED"
        # re-answer the same question: the questioning method can be changed first
        chm = client.put(f"/api/v1/panel/tasks/{tid}/questions/{qid}/questioning-method", json={"method": "handoff"}, headers=h)
        assert chm.status_code == 200, chm.text
        assert db.query_one("SELECT questioning_method FROM question_nodes WHERE id=?", (qid,))["questioning_method"] == "handoff"
        # re-answer the same question: supersedes the old answer, old raw text preserved
        rev2 = client.get(f"/api/v1/panel/tasks/{tid}").json()["task"]["revision"]
        second = client.post(f"/api/v1/panel/tasks/{tid}/answers", json={
            "schema_version": "1.0", "idempotency_key": "reanswer-a2", "expected_revision": rev2,
            "question_id": qid, "exit_kind": "FREE", "raw_text": "第二次回答（重新作答）",
            "supersedes_answer_id": a1,
        }, headers=h)
        assert second.status_code == 200, second.text
        rows = db.query("SELECT id, raw_text, supersedes_answer_id FROM answers WHERE question_id=? ORDER BY created_at, id", (qid,))
        assert len(rows) == 2
        assert rows[0]["raw_text"] == "第一次回答（误点前）"
        assert rows[1]["raw_text"] == "第二次回答（重新作答）"
        assert rows[1]["supersedes_answer_id"] == rows[0]["id"]
        qrow = db.query_one("SELECT latest_answer_id, status FROM question_nodes WHERE id=?", (qid,))
        assert qrow["latest_answer_id"] == rows[1]["id"]
        assert qrow["status"] == "ANSWERED"
        g3 = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        ans2 = next(n for n in g3["nodes"] if n["type"] == "Answer" and n["ref_id"] == rows[1]["id"])
        assert ans2["data"]["analysis_status"] == "ANALYSIS_PENDING"
        assert ans2["data"]["supersedes_answer_id"] == a1
    db.close()


def test_graph_exposes_analysis_work_item_progress_for_thinking_node(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        h = {"X-AskMe-CSRF": csrf}
        created = client.post("/api/v1/panel/tasks", json={
            "idempotency_key": "think-graph-0001", "head_question": "如何看待美国中期选举",
            "workspace_id": "ws_default_learn", "interview_mode": "brainstorm",
        }, headers=h).json()
        tid = created["task"]["task_id"]
        assert client.put(f"/api/v1/panel/tasks/{tid}/questioning-method", json={"method": "handoff"}, headers=h).status_code == 200
        assert client.post(f"/api/v1/panel/tasks/{tid}/opening", json={}, headers=h).status_code == 200
        _host_generate_opening(cfg, db, tid)
        g = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        qid = next(n["ref_id"] for n in g["nodes"] if n["type"] == "Question" and n["data"]["status"] == "ACTIVE")
        rev = client.get(f"/api/v1/panel/tasks/{tid}").json()["task"]["revision"]
        submitted = client.post(f"/api/v1/panel/tasks/{tid}/answers", json={
            "schema_version": "1.0", "idempotency_key": "think-graph-a1", "expected_revision": rev,
            "question_id": qid, "exit_kind": "FREE", "raw_text": "我的回答",
        }, headers=h)
        assert submitted.status_code == 200, submitted.text
        g2 = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        ana = next(n for n in g2["nodes"] if n["type"] == "Analysis")
        wi = ana["data"]["work_item"]
        assert wi is not None and wi["status"] in ("OPEN", "CLAIMED", "DELIVERED")
        assert wi["claimed_at"] is None and wi["host_started_at"] is None
        # graph reflects real work-item transitions (what the thinking node renders)
        db.execute(
            "UPDATE work_items SET status='CLAIMED', claimed_at=?, updated_at=? WHERE analysis_id=?",
            ("2026-12-19T01:00:00.000Z", "2026-12-19T01:00:00.000Z", ana["ref_id"]),
        )
        g3 = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        wi3 = next(n for n in g3["nodes"] if n["type"] == "Analysis")["data"]["work_item"]
        assert wi3["status"] == "CLAIMED" and wi3["claimed_at"].startswith("2026-12-19T01:00")
        db.execute(
            "UPDATE work_items SET status='DELIVERED', delivered_at=?, host_started_at=? WHERE analysis_id=?",
            ("2026-12-19T01:00:05.000Z", "2026-12-19T01:00:09.000Z", ana["ref_id"]),
        )
        g4 = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        wi4 = next(n for n in g4["nodes"] if n["type"] == "Analysis")["data"]["work_item"]
        assert wi4["status"] == "DELIVERED"
        assert wi4["delivered_at"].startswith("2026-12-19T01:00:05")
        assert wi4["host_started_at"].startswith("2026-12-19T01:00:09")
        assert next(n for n in g4["nodes"] if n["type"] == "Analysis")["data"]["produced_info_node_ids"] == []
    db.close()


def _seed_pending_analysis(client, csrf, key, cfg, db):
    h = {"X-AskMe-CSRF": csrf}
    created = client.post("/api/v1/panel/tasks", json={
        "idempotency_key": f"{key}-task", "head_question": "如何看待美国中期选举",
        "workspace_id": "ws_default_learn", "interview_mode": "brainstorm",
    }, headers=h).json()
    tid = created["task"]["task_id"]
    assert client.put(f"/api/v1/panel/tasks/{tid}/questioning-method", json={"method": "handoff"}, headers=h).status_code == 200
    assert client.post(f"/api/v1/panel/tasks/{tid}/opening", json={}, headers=h).status_code == 200
    _host_generate_opening(cfg, db, tid)
    g = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
    qid = next(n["ref_id"] for n in g["nodes"] if n["type"] == "Question" and n["data"]["status"] == "ACTIVE")
    rev = client.get(f"/api/v1/panel/tasks/{tid}").json()["task"]["revision"]
    resp = client.post(f"/api/v1/panel/tasks/{tid}/answers", json={
        "schema_version": "1.0", "idempotency_key": f"{key}-ans", "expected_revision": rev,
        "question_id": qid, "exit_kind": "FREE", "raw_text": "崩溃前保存的回答原话",
    }, headers=h)
    assert resp.status_code == 200, resp.text
    g2 = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
    ana = next(n for n in g2["nodes"] if n["type"] == "Analysis")
    return h, tid, qid, ana["ref_id"], ana["data"]["work_item"]["work_item_id"]


def test_crashed_agent_claim_recovers_then_needs_attention_on_panel_open(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        h, tid, qid, ana_id, wi_id = _seed_pending_analysis(client, csrf, "crash1", cfg, db)
        # Agent claimed the work item and died without finishing; lease is expired.
        db.execute(
            "UPDATE work_items SET status='CLAIMED', claimed_at=?, lease_expires_at=?, claim_recovery_count=0 WHERE id=?",
            ("2000-01-01T00:00:00.000Z", "2000-01-01T00:01:00.000Z", wi_id),
        )
        g = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        ana = next(n for n in g["nodes"] if n["type"] == "Analysis" and n["ref_id"] == ana_id)
        wi = ana["data"]["work_item"]
        assert wi["status"] == "RETRYABLE"  # recovered on panel open
        assert wi["attention_reason"] is None
        assert wi["claim_recovery_count"] == 1
        assert ana["data"]["status"] == "PENDING"
        assert ana["data"]["produced_info_node_ids"] == []
        arow = db.query_one("SELECT raw_text FROM answers WHERE question_id=?", (qid,))
        assert arow["raw_text"] == "崩溃前保存的回答原话"
        # Repeated crash on the last allowed recovery -> NEEDS_ATTENTION, answer still safe.
        db.execute(
            "UPDATE work_items SET status='CLAIMED', claimed_at=?, lease_expires_at=?, claim_recovery_count=4 WHERE id=?",
            ("2000-01-01T00:10:00.000Z", "2000-01-01T00:11:00.000Z", wi_id),
        )
        g2 = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        wi2 = next(n for n in g2["nodes"] if n["type"] == "Analysis" and n["ref_id"] == ana_id)["data"]["work_item"]
        assert wi2["status"] == "NEEDS_ATTENTION"
        assert wi2["attention_reason"] == "CLAIM_STALLED"
        assert db.query_one("SELECT status FROM analyses WHERE id=?", (ana_id,))["status"] == "PENDING"
        assert db.query_one("SELECT raw_text FROM answers WHERE question_id=?", (qid,))["raw_text"] == "崩溃前保存的回答原话"
    db.close()


def test_crashed_delivered_analysis_redelivers_and_survives_daemon_restart(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        h, tid, qid, ana_id, wi_id = _seed_pending_analysis(client, csrf, "crash2", cfg, db)
        # Delivered + host started, then the host/daemon died; redelivery deadline passed.
        db.execute(
            "UPDATE work_items SET status='DELIVERED', delivered_at=?, host_started_at=?, redelivery_after=?, delivery_attempt_count=1 WHERE id=?",
            ("2000-01-01T00:00:00.000Z", "2000-01-01T00:00:02.000Z", "2000-01-01T00:01:00.000Z", wi_id),
        )
        g = client.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        ana = next(n for n in g["nodes"] if n["type"] == "Analysis" and n["ref_id"] == ana_id)
        wi = ana["data"]["work_item"]
        assert wi["status"] == "RETRYABLE"
        assert wi["available_at"] and wi["available_at"] > "2000-01-01T00:01:00"
        assert ana["data"]["status"] == "PENDING"
    db.close()
    # Reopen the same home with a fresh app (simulated daemon restart): nothing lost.
    cfg2, db2 = _reopen_cfg(tmp_path)
    app2 = create_app(cfg2)
    with TestClient(app2, base_url="http://127.0.0.1:18745") as client2:
        assert client2.post("/api/v1/auth/local-session", json={}).status_code == 200
        g2 = client2.get(f"/api/v1/panel/tasks/{tid}/graph").json()
        ana2 = next(n for n in g2["nodes"] if n["type"] == "Analysis" and n["ref_id"] == ana_id)
        assert ana2["data"]["status"] == "PENDING"
        assert ana2["data"]["work_item"]["status"] == "RETRYABLE"
        arow = db2.query_one("SELECT raw_text FROM answers WHERE question_id=?", (qid,))
        assert arow["raw_text"] == "崩溃前保存的回答原话"
        assert not any(n["type"] == "InfoNode" for n in g2["nodes"])
    db2.close()


def test_new_task_and_new_askme_session_rebind_automatically(tmp_path):
    cfg, db = _setup(tmp_path)
    _w, t1 = _create(cfg, db)
    bindings = HostBindingService(db, cfg)
    hash_ = "a" * 64
    offer1 = bindings.create_auto_connect_offer(
        profile_name="demo", profile_home_hash=hash_, session_key="agent:demo:local:dm:session-one",
        session_id="session-one", surface="local", host_kind="gateway", ttl_seconds=900,
    )
    launch = create_panel_launch(db, cfg)
    ticket = launch["launch_url"].split("#launch=", 1)[1]
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        r = client.post("/api/v1/auth/launch", json={"ticket": ticket})
        csrf = r.json()["csrf_token"]
        h = {"X-AskMe-CSRF": csrf}
        assert client.post(f"/api/v1/panel/tasks/{t1}/host-binding/auto", headers=h, json={}).json()["connected"] is True
        # Creating a new task in the same Panel must bind to the same host session immediately.
        created = client.post("/api/v1/panel/tasks", headers=h, json={
            "head_question": "新任务也要自动连上当前会话", "interview_mode": "brainstorm",
            "opening_mode": "opening_set", "workspace_name": "默认",
        })
        assert created.status_code == 200, created.text
        t2 = created.json()["task"]["task_id"]
        assert created.json()["host_binding_result"]["connected"] is True, created.json().get("host_binding_result")
        st2 = client.get(f"/api/v1/panel/tasks/{t2}/host-binding").json()
        assert st2["connected"] is True
        active2 = [b for b in bindings.list_active_for_profile(
            profile_name="demo", profile_home_hash=hash_, host_kind="gateway") if b["task_id"] == t2]
        assert len(active2) == 1 and active2[0]["session_key"] == "agent:demo:local:dm:session-one"
        # New Hermes context runs /askme -> new pending offer; Panel adopts it and keeps it
        # as the active host identity for subsequent tasks even after the offer is consumed.
        bindings.create_auto_connect_offer(
            profile_name="demo", profile_home_hash=hash_, session_key="agent:demo:local:dm:session-two",
            session_id="session-two", surface="local", host_kind="gateway", ttl_seconds=900,
        )
        rebind = client.post(f"/api/v1/panel/tasks/{t1}/host-binding/auto", headers=h, json={})
        assert rebind.status_code == 200 and rebind.json()["connected"] is True
        assert client.get(f"/api/v1/panel/tasks/{t1}/host-binding").json()["connected"] is True
        created2 = client.post("/api/v1/panel/tasks", headers=h, json={
            "head_question": "换会话后新任务继续自动连新会话", "interview_mode": "brainstorm",
            "opening_mode": "opening_set", "workspace_name": "默认",
        })
        assert created2.status_code == 200, created2.text
        t3 = created2.json()["task"]["task_id"]
        active3 = [b for b in bindings.list_active_for_profile(
            profile_name="demo", profile_home_hash=hash_, host_kind="gateway") if b["task_id"] == t3]
        assert len(active3) == 1 and active3[0]["session_key"] == "agent:demo:local:dm:session-two"
    db.close()


def test_coach_task_stores_material_and_mode(tmp_path):
    cfg, db = _setup(tmp_path)
    svc = TaskService(db, cfg)
    res = svc.create_task({
        "idempotency_key": "coach-create-1", "expected_revision": 0,
        "head_question": "请以教练方式带我读懂一篇论文",
        "workspace_name": "学习", "task_mode": "coach",
        "coach_material": "Sample paper text. It explains a structured reading method.",
        "coach_source_title": "Sample Paper Title",
        "opening_mode": "anchor_then_expand",
    })
    task = res["task"]
    assert task["task_mode"] == "coach"
    assert task["coach_material_chars"] > 0
    assert task["coach_source_title"] == "Sample Paper Title"
    rows = {r["key"]: r["value_json"] for r in db.query(
        "SELECT key, value_json FROM task_settings WHERE task_id=?", (task["task_id"],))}
    assert json.loads(rows["task.mode"]) == "coach"
    assert json.loads(rows["question.method"]) == "coach"
    assert "structured reading method" in json.loads(rows["coach.material"])
    db.close()


def test_coach_long_material_excerpt_prefers_relevant_paragraphs():
    txt = "开头介绍。\n\n" + "\n\n".join(
        f"第{i}段：" + ("普通内容。" * 200) + ("注意力机制 QK^T 缩放点积。" if i == 17 else "")
        for i in range(1, 40)
    )
    out = _coach_material_excerpt(txt, "请解释注意力公式里 QK^T 为什么要除以 sqrt(d_k)")
    assert len(out) <= 12000
    assert out.startswith("（长材料节选")
    assert "QK^T" in out


def test_deliberation_waits_for_all_pending_batch_analyses(tmp_path):
    cfg, db = _setup(tmp_path)
    tasks, cands = TaskService(db, cfg), CandidateService(db, cfg)
    answers, analysis = AnswerService(db, cfg), AnalysisService(db, cfg)
    w, t = _create(cfg, db, mode="deliberation")
    init = cands.commit_initial_candidates({
        "idempotency_key": "dlb-init", "expected_revision": 1, "workspace_id": w, "task_id": t,
        "candidates": _cands(t, 1, 3),
    })
    cset = init["candidate_set"]["candidate_set_id"]
    ids = [c["candidate_id"] for c in init["candidate_set"]["candidates"]]
    sel = cands.select_candidates({
        "idempotency_key": "dlb-sel", "expected_revision": 2, "workspace_id": w, "task_id": t,
        "candidate_set_id": cset, "candidate_ids": ids[:2],
    })
    q1, q2 = sel["question_nodes"][0], sel["question_nodes"][1]
    a1 = answers.submit_answer({
        "idempotency_key": "dlb-a1", "expected_revision": 3, "workspace_id": w, "task_id": t,
        "question_id": q1["question_id"], "exit_kind": "FREE", "raw_text": "先答第一个",
    })
    a2 = answers.submit_answer({
        "idempotency_key": "dlb-a2", "expected_revision": 4, "workspace_id": w, "task_id": t,
        "question_id": q2["question_id"], "exit_kind": "FREE", "raw_text": "立刻答第二个",
    })
    # Both questions are ANSWERED already, but q2's analysis is still PENDING: q1 must not fan out.
    c1 = analysis.commit_analysis({
        "idempotency_key": "dlb-c1", "expected_revision": 5, "workspace_id": w, "task_id": t,
        "delta": _delta(t, a1["answer"]["answer_id"], 5, n=2, tag="s1"),
    })
    assert c1["candidates_suppressed"] is True and c1["candidate_set"] is None
    c2 = analysis.commit_analysis({
        "idempotency_key": "dlb-c2", "expected_revision": 6, "workspace_id": w, "task_id": t,
        "delta": _delta(t, a2["answer"]["answer_id"], 6, n=3, tag="d3"),
    })
    assert c2["candidates_suppressed"] is False
    assert c2["candidate_set"]["generation_mode"] == "deliberation"


def test_questioning_methods_are_mode_specific(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        h = {"X-AskMe-CSRF": csrf}
        handoff = client.post("/api/v1/panel/tasks", json={
            "head_question": "帮我设计一个家庭 NAS", "interview_mode": "brainstorm",
            "task_mode": "handoff", "workspace_name": "谋定项目",
        }, headers=h).json()["task"]["task_id"]
        coach = client.post("/api/v1/panel/tasks", json={
            "head_question": "教练带读示例论文", "interview_mode": "brainstorm",
            "task_mode": "coach", "coach_material": "Scaled dot-product attention uses Q, K, V.",
            "workspace_name": "学习教练",
        }, headers=h).json()["task"]["task_id"]
        hc = client.get(f"/api/v1/panel/questioning-methods?task_id={handoff}").json()
        cc = client.get(f"/api/v1/panel/questioning-methods?task_id={coach}").json()
        assert {m["id"] for m in hc["methods"]} == {"handoff", "custom"}
        assert {m["id"] for m in cc["methods"]} == {"coach", "custom"}
        assert hc["task_mode"] == "handoff" and cc["task_mode"] == "coach"
        # Handoff-only method is rejected on a coach task; legacy ids still normalize.
        bad = client.put(f"/api/v1/panel/tasks/{coach}/questioning-method", json={"method": "nonexistent"}, headers=h)
        assert bad.status_code == 400
        legacy = client.put(f"/api/v1/panel/tasks/{coach}/questioning-method", json={"method": "opinion"}, headers=h)
        assert legacy.status_code == 200 and legacy.json()["questioning_method"] == "coach"
    db.close()


def test_panel_can_create_custom_workspace(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        h = {"X-AskMe-CSRF": csrf}
        assert client.post("/api/v1/panel/workspaces", json={"name": "  "}, headers=h).status_code == 400
        created = client.post("/api/v1/panel/workspaces", json={
            "name": "数学复习", "description": "代数、几何、概率",
        }, headers=h)
        assert created.status_code == 200, created.text
        ws = created.json()["workspace"]
        assert ws["name"] == "数学复习" and ws["is_default"] is False and ws["workspace_id"].startswith("ws_")
        listing = client.get("/api/v1/panel/tasks").json()
        assert any(w["workspace_id"] == ws["workspace_id"] and w["name"] == "数学复习" for w in listing["workspaces"])
        dup = client.post("/api/v1/panel/workspaces", json={"name": "数学复习"}, headers=h)
        assert dup.status_code == 400
    db.close()


def test_katex_assets_are_served_from_panel(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        css = client.get("/static/vendor/katex/katex.min.css")
        js = client.get("/static/vendor/katex/katex.min.js")
        font = client.get("/static/vendor/katex/fonts/KaTeX_Main-Regular.woff2")
        assert css.status_code == 200 and "text/css" in css.headers["content-type"]
        assert js.status_code == 200 and "javascript" in js.headers["content-type"]
        assert font.status_code == 200 and "woff2" in font.headers["content-type"]
        html = client.get("/")
        assert "/static/vendor/katex/katex.min.js" in html.text and "katex.min.css" in html.text
    db.close()


@pytest.mark.enforce_panel_mode
def test_generic_mcp_host_open_panel_next_work_item_and_close(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        # Generic host (Claude Code / Codex / any MCP agent) opens the panel via MCP.
        opened = dispatch_tool(app.state, "askme_host_open_panel", {
            "schema_version": "1.0", "host_kind": "claude_code", "open_browser": False,
        }, actor={"actor_type": "HOST_AGENT"})
        assert opened["ok"] is True, opened
        res = opened["result"]
        assert res["host_kind"] == "claude_code" and res["session_key"].startswith("claude_code-")
        assert res["auto_connect_available"] is True and res["panel_mode_activated"] is True
        ticket = res["launch_url"].split("launch=", 1)[1].split("&", 1)[0]

        # The panel opens via the one-time ticket and creates a task; auto-bind uses the offer.
        launched = client.post("/api/v1/auth/launch", json={"ticket": ticket})
        assert launched.status_code == 200, launched.text
        assert launched.json()["auto_connect_available"] is True
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        h = {"X-AskMe-CSRF": csrf}
        created = client.post("/api/v1/panel/tasks", json={
            "idempotency_key": "generic-host-0001", "head_question": "帮我梳理 NAS 方案",
            "workspace_name": "谋定项目", "interview_mode": "brainstorm",
        }, headers=h)
        assert created.status_code == 200, created.text
        tid = created.json()["task"]["task_id"]
        binding = db.query_one("SELECT * FROM host_bindings WHERE task_id=? AND status='ACTIVE'", (tid,))
        assert binding is not None
        from askme.application.host_binding_service import binding_view
        assert binding_view(binding)["host_kind"] == "claude_code"
        assert client.put(f"/api/v1/panel/tasks/{tid}/questioning-method", json={"method": "handoff"}, headers=h).status_code == 200
        assert client.post(f"/api/v1/panel/tasks/{tid}/opening", json={}, headers=h).status_code == 200

        # Pull protocol: the generic agent claims the pending OPENING work item.
        pulled = dispatch_tool(app.state, "askme_host_next_work_item", {
            "schema_version": "1.0", "host_kind": "claude_code", "session_key": res["session_key"],
        }, actor={"actor_type": "HOST_AGENT"})
        assert pulled["ok"] is True, pulled
        items = pulled["result"]["items"]
        assert len(items) == 1 and items[0]["kind"] == "OPENING" and items[0]["task_id"] == tid
        assert "[AskMe Work Item]" in items[0]["envelope"]
        again = dispatch_tool(app.state, "askme_host_next_work_item", {
            "schema_version": "1.0", "host_kind": "claude_code", "session_key": res["session_key"],
        }, actor={"actor_type": "HOST_AGENT"})
        assert again["result"]["items"] == []

        # Close mirrors /askme-exit: lease gone, binding revoked, panel writes locked again.
        closed = dispatch_tool(app.state, "askme_host_close_panel", {
            "schema_version": "1.0", "host_kind": "claude_code", "session_key": res["session_key"],
        }, actor={"actor_type": "HOST_AGENT"})
        assert closed["ok"] is True and closed["result"]["closed"] is True
        assert closed["result"]["panel_mode_active"] is False
        assert db.query_one("SELECT status FROM host_bindings WHERE id=?", (binding["id"],))["status"] == "REVOKED"
        locked = client.post("/api/v1/panel/tasks", json={
            "idempotency_key": "generic-host-0002", "head_question": "另一个任务",
            "workspace_name": "谋定项目", "interview_mode": "brainstorm",
        }, headers=h)
        assert locked.status_code == 423
    db.close()


def test_panel_info_context_toggle_and_promote_work(tmp_path):
    cfg, db = _setup(tmp_path)
    tasks, cands = TaskService(db, cfg), CandidateService(db, cfg)
    answers, analysis = AnswerService(db, cfg), AnalysisService(db, cfg)
    w, t = _create(cfg, db, mode="brainstorm")
    init = cands.commit_initial_candidates({
        "idempotency_key": "info-init", "expected_revision": 1, "workspace_id": w, "task_id": t,
        "candidates": _cands(t, 1, 1),
    })
    cset = init["candidate_set"]["candidate_set_id"]
    cid = init["candidate_set"]["candidates"][0]["candidate_id"]
    sel = cands.select_candidates({
        "idempotency_key": "info-sel", "expected_revision": 2, "workspace_id": w, "task_id": t,
        "candidate_set_id": cset, "candidate_ids": [cid],
    })
    qid = sel["active_question_id"]
    sub = answers.submit_answer({
        "idempotency_key": "info-ans", "expected_revision": 3, "workspace_id": w, "task_id": t,
        "question_id": qid, "exit_kind": "FREE", "raw_text": "我预算 3000，希望低维护。",
    })
    aid = sub["answer"]["answer_id"]
    rev = int(db.query_one("SELECT revision FROM tasks WHERE id=?", (t,))["revision"])
    delta = _delta(t, aid, rev, n=1, mode="brainstorm", tag="cap")
    delta["info_node_proposals"].append({
        "proposal_id": "cap-1", "kind": "CAPABILITY", "content": "用户能说明预算与维护约束",
        "source_refs": [f"answer:{aid}"], "sensitivity": "NORMAL", "task_activation_proposal": "ACTIVATE",
    })
    res = analysis.commit_analysis({
        "idempotency_key": "info-commit", "expected_revision": rev, "workspace_id": w, "task_id": t, "delta": delta,
    })
    cap = next(n for n in res["created"]["info_nodes"] if n["kind"] == "CAPABILITY")
    node_id = cap["info_node_id"]
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        h = {"X-AskMe-CSRF": csrf}
        off = client.post(f"/api/v1/panel/tasks/{t}/info-nodes/{node_id}/context-visibility",
                          json={"enabled": False}, headers=h)
        assert off.status_code == 200, off.text
        assert db.query_one("SELECT context_visible FROM task_info_references WHERE task_id=? AND info_node_id=?",
                            (t, node_id))["context_visible"] == 0
        on = client.post(f"/api/v1/panel/tasks/{t}/info-nodes/{node_id}/context-visibility",
                         json={"enabled": True}, headers=h)
        assert on.status_code == 200, on.text
        promoted = client.post(f"/api/v1/panel/tasks/{t}/info-nodes/{node_id}/promote", json={}, headers=h)
        assert promoted.status_code == 200, promoted.text
        assert promoted.json()["scope"] == "WORKSPACE_REUSABLE"
        assert db.query_one("SELECT scope FROM info_nodes WHERE id=?", (node_id,))["scope"] == "WORKSPACE_REUSABLE"
    db.close()


def test_panel_learning_strategy_catalog_and_set(tmp_path):
    cfg, db = _setup(tmp_path)
    w, t = _create(cfg, db, mode="deliberation")
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        h = {"X-AskMe-CSRF": csrf}
        cat = client.get("/api/v1/panel/learning-strategies")
        assert cat.status_code == 200
        data = cat.json()
        assert data["default_id"] == "adaptive" and len(data["strategies"]) == 16
        assert {s["id"] for s in data["strategies"]} >= {"prereq_backward", "feynman_teachback", "exam_drill"}
        put = client.put(f"/api/v1/panel/tasks/{t}/learning-strategy",
                         json={"strategy_id": "prereq_backward"}, headers=h)
        assert put.status_code == 200, put.text
        assert put.json()["learning_strategy"] == "prereq_backward"
        detail = client.get(f"/api/v1/panel/tasks/{t}").json()
        assert detail["learning_strategy"] == "prereq_backward"
        plan = client.get(f"/api/v1/panel/tasks/{t}/learning-plan")
        assert plan.status_code == 200, plan.text
        plan_data = plan.json()
        assert plan_data["strategy"]["id"] == "prereq_backward"
        assert plan_data["plan"]["mode"] == "prerequisite_tree"
        assert "summary" in plan_data["plan"] and "items" in plan_data["plan"]
        assert plan_data["plan"]["limit"] == 100 and plan_data["plan"]["offset"] == 0
        assert plan_data["plan"]["items_total"] == 0 and plan_data["plan"]["has_more"] is False
        plan2 = client.get(f"/api/v1/panel/tasks/{t}/learning-plan?limit=10&offset=5").json()["plan"]
        assert plan2["limit"] == 10 and plan2["offset"] == 5
        assert "scaffolding" in cat.json().get("modifier_ids", [])
        put_mod = client.put(f"/api/v1/panel/tasks/{t}/learning-strategy",
                             json={"strategy_id": "prereq_backward",
                                   "modifiers": ["scaffolding", "feynman_teachback"]}, headers=h)
        assert put_mod.status_code == 200, put_mod.text
        assert put_mod.json()["modifiers"] == ["scaffolding", "feynman_teachback"]
        detail_mod = client.get(f"/api/v1/panel/tasks/{t}").json()
        assert detail_mod["learning_strategy_modifiers"] == ["scaffolding", "feynman_teachback"]
        plan_mod = client.get(f"/api/v1/panel/tasks/{t}/learning-plan").json()
        assert plan_mod["strategy"]["modifiers"] == ["scaffolding", "feynman_teachback"]
        for bad_mods in (["adaptive"], ["prereq_backward"], ["scaffolding", "mastery", "socratic", "contrastive"]):
            bad_mod = client.put(f"/api/v1/panel/tasks/{t}/learning-strategy",
                                 json={"strategy_id": "prereq_backward", "modifiers": bad_mods}, headers=h)
            assert bad_mod.status_code == 400, bad_mod.text
        bad = client.put(f"/api/v1/panel/tasks/{t}/learning-strategy",
                         json={"strategy_id": "not-a-mode"}, headers=h)
        assert bad.status_code == 400
    db.close()


def test_ai_learning_strategy_recommendation_request_and_apply(tmp_path):
    cfg, db = _setup(tmp_path)
    w, t = _create(cfg, db, mode="deliberation")
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        h = {"X-AskMe-CSRF": csrf}
        req = client.post(f"/api/v1/panel/tasks/{t}/recommend-strategy", json={"apply": True}, headers=h)
        assert req.status_code == 200 and req.json()["status"] == "PENDING"
        pending = client.get(f"/api/v1/panel/tasks/{t}/recommend-strategy").json()
        assert pending["status"] == "PENDING"
        agent_h = {"Authorization": "Bearer " + app.state.auth.get_agent_token()}
        # unknown strategy is rejected and not applied
        bad = client.post(f"/internal/host/strategy-recommendations/{t}/complete",
                          json={"strategy_id": "not-a-mode", "reason": "x"}, headers=agent_h)
        assert bad.status_code == 400
        done = client.post(f"/internal/host/strategy-recommendations/{t}/complete",
                           json={"strategy_id": "prereq_backward", "reason": "论文公式前置依赖强"}, headers=agent_h)
        assert done.status_code == 200, done.text
        data = done.json()
        assert data["strategy_id"] == "prereq_backward" and data["applied"] is True
        assert data["reason"] == "论文公式前置依赖强"
        res = client.get(f"/api/v1/panel/tasks/{t}/recommend-strategy").json()
        assert res["status"] == "DONE" and res["strategy_id"] == "prereq_backward" and res["applied"] is True
        detail = client.get(f"/api/v1/panel/tasks/{t}").json()
        assert detail["learning_strategy"] == "prereq_backward"
    db.close()


def test_ai_learning_strategy_recommendation_failure_result(tmp_path):
    cfg, db = _setup(tmp_path)
    w, t = _create(cfg, db, mode="deliberation")
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
        csrf = client.get("/api/v1/session").json()["csrf_token"]
        h = {"X-AskMe-CSRF": csrf}
        assert client.post(f"/api/v1/panel/tasks/{t}/recommend-strategy", json={}, headers=h).status_code == 200
        agent_h = {"Authorization": "Bearer " + app.state.auth.get_agent_token()}
        fail = client.post(f"/internal/host/strategy-recommendations/{t}/complete",
                           json={"error": "LLM timeout"}, headers=agent_h)
        assert fail.status_code == 200 and fail.json()["status"] == "FAILED"
        res = client.get(f"/api/v1/panel/tasks/{t}/recommend-strategy").json()
        assert res["status"] == "FAILED" and "LLM timeout" in res["error"]
        detail = client.get(f"/api/v1/panel/tasks/{t}").json()
        assert detail["learning_strategy"] == "adaptive"
    db.close()


def test_learning_plan_cache_key_covers_strategy_modifiers_and_revisions(tmp_path, monkeypatch):
    from askme.adapters.http import routes_learning
    from askme.application.learning_strategies import composition

    cfg, db = _setup(tmp_path)
    _w, t = _create(cfg, db, mode="deliberation")
    calls = {"n": 0}

    class _StubEngine:
        def plan(self, uow, task_id):
            calls["n"] += 1
            return {"mode": "stub", "items": [], "summary": {"chips": []}, "call": calls["n"]}

    monkeypatch.setattr(composition, "get_task_engine", lambda uow, task_id: _StubEngine())
    routes_learning._PLAN_CACHE.clear()
    uow = UnitOfWork(db)
    try:
        first = routes_learning._cached_learning_plan(db, uow, t, "adaptive")
        assert calls["n"] == 1 and first["call"] == 1
        again = routes_learning._cached_learning_plan(db, uow, t, "adaptive")
        assert calls["n"] == 1 and again["call"] == 1  # identical state -> cache hit
        routes_learning._cached_learning_plan(db, uow, t, "mastery")
        assert calls["n"] == 2  # primary strategy id changed
        with uow.transaction():
            uow.execute(
                "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?) "
                "ON CONFLICT(task_id, key) DO UPDATE SET value_json=excluded.value_json, "
                "updated_at=excluded.updated_at",
                (t, composition.MODIFIERS_KEY, json.dumps(["scaffolding"]), "2026-12-22T00:00:00Z"),
            )
        routes_learning._cached_learning_plan(db, uow, t, "mastery")
        assert calls["n"] == 3  # modifiers changed
        with uow.transaction():
            uow.execute("UPDATE tasks SET revision = revision + 1 WHERE id=?", (t,))
        routes_learning._cached_learning_plan(db, uow, t, "mastery")
        assert calls["n"] == 4  # task revision changed
        with uow.transaction():
            uow.execute("UPDATE tasks SET graph_revision = COALESCE(graph_revision, 0) + 1 WHERE id=?", (t,))
        routes_learning._cached_learning_plan(db, uow, t, "mastery")
        assert calls["n"] == 5  # graph_revision changed
    finally:
        routes_learning._PLAN_CACHE.clear()
        db.close()


def test_agent_status_endpoints_work_with_sqlite_binding_rows(tmp_path):
    cfg, db = _setup(tmp_path)
    _w, t = _create(cfg, db)
    bindings = HostBindingService(db, cfg)
    bindings.create_auto_connect_offer(
        profile_name="demo", profile_home_hash="b" * 64, session_key="agent:demo:local:dm:status",
        session_id="session-status", surface="local", host_kind="gateway", ttl_seconds=900,
    )
    launch = create_panel_launch(db, cfg)
    ticket = launch["launch_url"].split("#launch=", 1)[1]
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18745") as client:
        r = client.post("/api/v1/auth/launch", json={"ticket": ticket})
        assert r.status_code == 200, r.text
        csrf = r.json()["csrf_token"]
        auto = client.post(f"/api/v1/panel/tasks/{t}/host-binding/auto",
                           headers={"X-AskMe-CSRF": csrf}, json={})
        assert auto.status_code == 200 and auto.json()["connected"] is True
        binding = db.query_one("SELECT * FROM host_bindings WHERE task_id=? AND status='ACTIVE'", (t,))
        assert binding is not None
        # Panel read used to raise AttributeError on sqlite3.Row (.get) -> 500.
        st = client.get(f"/api/v1/panel/tasks/{t}/agent-status")
        assert st.status_code == 200, st.text
        assert st.json()["session_id"] == "session-status"
        assert st.json()["surface"] == "local"
        # Host report also used sqlite3.Row.get and always 500'd before the fix.
        agent_h = {"Authorization": "Bearer " + app.state.auth.get_agent_token()}
        rep = client.post("/internal/host/agent-status", headers=agent_h, json={
            "binding_id": binding["id"], "session_id": "session-status",
            "model": "test-model", "thinking": "high", "platform": "local",
        })
        assert rep.status_code == 200 and rep.json()["ok"] is True, rep.text
        st2 = client.get(f"/api/v1/panel/tasks/{t}/agent-status")
        assert st2.status_code == 200
        body = st2.json()
        assert body["model"] == "test-model" and body["thinking"] == "high"
        assert body["host_kind"] == "gateway" and body["surface"] == "local"
    db.close()
