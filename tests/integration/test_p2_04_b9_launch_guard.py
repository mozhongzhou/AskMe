"""P2-04 B9: Panel launch ticket lifecycle + Panel-first access without Shell."""
from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from fastapi.testclient import TestClient

from askme.adapters.http.app import create_app
from askme.adapters.mcp.dispatch import dispatch_tool
from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import run_migrations
from askme.application.launch_service import create_panel_launch
from askme.application.tasks_service import TaskService
from askme.config import PROJECT_ROOT, load_config


def _setup(tmp_path):
    cfg = load_config(env={}, overrides={"storage.data_dir": str(tmp_path / "home"), "server.port": 18741})
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    run_migrations(db, PROJECT_ROOT / "migrations")
    tasks = TaskService(db, cfg)
    created = tasks.create_task({
        "idempotency_key": "launch-create", "expected_revision": 0,
        "head_question": "启动工作台测试", "workspace_name": "测试",
    })
    return cfg, db, created["workspace_id"], created["task"]["task_id"]


def test_launch_ticket_is_one_time_hashed_and_exchanged_for_session(tmp_path):
    cfg, db, w, t = _setup(tmp_path)
    rev_before = db.query_one("SELECT revision FROM tasks WHERE id=?", (t,))["revision"]
    launch = create_panel_launch(db, cfg, workspace_id=w, task_id=t)
    url = launch["launch_url"]
    assert url.startswith("http://127.0.0.1:18741/#launch=")
    parts = urlsplit(url)
    frag = parse_qs(parts.fragment)
    ticket = frag["launch"][0]
    assert frag["task"][0] == t
    # ticket is only stored as hash; no task business state changes
    rows = db.query("SELECT * FROM panel_launch_tickets WHERE task_id=?", (t,))
    assert len(rows) == 1 and rows[0]["ticket_hash"] != ticket and len(rows[0]["ticket_hash"]) == 64
    assert rows[0]["used_at"] is None and rows[0]["used_by_panel_session_id"] is None
    assert db.query_one("SELECT revision FROM tasks WHERE id=?", (t,))["revision"] == rev_before

    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18741") as client:
        home = client.get("/")
        assert home.status_code == 200
        assert "Question Focus View" in home.text and "Generate final result" in home.text
        assert 'data-i18n="topbar.generateResult"' in home.text
        assert "CandidateSet" not in home.text
        # fragment ticket is exchanged via JSON POST (never query string)
        r = client.post("/api/v1/auth/launch", json={"ticket": ticket})
        assert r.status_code == 200, r.text
        assert r.json()["task_id"] == t
        assert r.headers.get("set-cookie")
        sess = client.get("/api/v1/session")
        assert sess.status_code == 200 and sess.json()["authenticated"] is True
        # one-time: second exchange fails
        r2 = client.post("/api/v1/auth/launch", json={"ticket": ticket})
        assert r2.status_code == 401 and r2.json()["error"]["code"] == "UNAUTHORIZED"
        row = db.query_one("SELECT * FROM panel_launch_tickets WHERE task_id=? ORDER BY created_at DESC LIMIT 1", (t,))
        assert row["used_at"] and row["used_by_panel_session_id"]
    db.close()


def test_launch_ticket_expired_and_invalid_rejected(tmp_path):
    cfg, db, w, t = _setup(tmp_path)
    launch = create_panel_launch(db, cfg, workspace_id=w, task_id=t)
    ticket = parse_qs(urlsplit(launch["launch_url"]).fragment)["launch"][0]
    db.execute("UPDATE panel_launch_tickets SET expires_at='2000-01-01T00:00:00.000Z' WHERE task_id=?", (t,))
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1:18741") as client:
        assert client.post("/api/v1/auth/launch", json={"ticket": ticket}).status_code == 401
        assert client.post("/api/v1/auth/launch", json={"ticket": "not-a-ticket"}).status_code == 401
        assert client.post("/api/v1/auth/launch", json={}).status_code == 400
    db.close()


def test_mcp_get_panel_launch_returns_fragment_url_without_revision_change(tmp_path):
    cfg, db, w, t = _setup(tmp_path)
    state = SimpleNamespace(db=db, config=cfg)
    env = dispatch_tool(state, "askme_get_panel_launch", {
        "schema_version": "1.0", "workspace_id": w, "task_id": t, "purpose": "OPEN_TASK",
    }, {"actor_type": "HOST_AGENT", "source_channel": "mcp"})
    assert env["ok"] is True
    res = env["result"]
    assert res["launch_url"].startswith("http://127.0.0.1:18741/#launch=")
    assert f"task={t}" in res["launch_url"]
    assert "expires_at" in res and res["ttl_seconds"] <= 600
    assert env["new_revision"] is None
    db.close()
