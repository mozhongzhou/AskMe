"""Panel interactions are allowed only while an AskMe host session holds a lease."""

from fastapi.testclient import TestClient
import pytest

from askme.adapters.http.app import create_app
from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import run_migrations
from askme.config import PROJECT_ROOT, load_config


def _setup(tmp_path):
    cfg = load_config(env={}, overrides={
        "storage.data_dir": str(tmp_path / "home"), "server.port": 18746,
    })
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    run_migrations(db, PROJECT_ROOT / "migrations")
    return cfg, db


@pytest.mark.enforce_panel_mode
def test_panel_writes_require_active_askme_session_lease(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    try:
        with TestClient(app, base_url="http://127.0.0.1:18746") as client:
            assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
            csrf = client.get("/api/v1/session").json()["csrf_token"]
            h = {"X-AskMe-CSRF": csrf}
            token = app.state.auth.get_agent_token()
            ah = {"Authorization": f"Bearer {token}"}

            # No /askme session: panel is readable but every write is locked.
            assert client.get("/api/v1/panel/mode").json()["active"] is False
            body = {
                "idempotency_key": "gate-create-0001", "head_question": "面板门禁测试",
                "workspace_name": "测试", "interview_mode": "brainstorm",
            }
            locked = client.post("/api/v1/panel/tasks", json=body, headers=h)
            assert locked.status_code == 423
            assert locked.json()["error"]["code"] == "ASKME_SESSION_INACTIVE"

            # /askme activates a lease with TTL; writes now pass.
            act = client.post(
                "/internal/panel-mode/activate",
                json={"label": "demo", "ttl_seconds": 60}, headers=ah,
            )
            assert act.status_code == 200, act.text
            mode_id = act.json()["mode_id"]
            st = client.get("/api/v1/panel/mode").json()
            assert st["active"] is True and st["active_sessions"] == 1
            created = client.post("/api/v1/panel/tasks", json=body, headers=h)
            assert created.status_code == 200, created.text
            task_id = created.json()["task"]["task_id"]

            # heartbeat keeps the same lease alive; deactivate locks writes again.
            hb = client.post(
                "/internal/panel-mode/heartbeat",
                json={"mode_ids": [mode_id], "ttl_seconds": 60}, headers=ah,
            )
            assert hb.status_code == 200 and hb.json()["active"] is True
            off = client.post(
                "/internal/panel-mode/deactivate",
                json={"mode_id": mode_id}, headers=ah,
            )
            assert off.status_code == 200 and off.json()["active"] is False
            again = client.post(f"/api/v1/panel/tasks/{task_id}/answers", json={
                "schema_version": "1.0", "idempotency_key": "gate-ans-0001",
                "expected_revision": 1, "question_id": "q_none", "exit_kind": "SKIP",
            }, headers=h)
            assert again.status_code == 423
            assert again.json()["error"]["code"] == "ASKME_SESSION_INACTIVE"
            assert client.get("/api/v1/panel/mode").json()["active"] is False
    finally:
        db.close()


@pytest.mark.enforce_panel_mode
def test_panel_mode_lease_expires_without_heartbeat(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    try:
        reg = app.state.panel_mode
        with TestClient(app, base_url="http://127.0.0.1:18746") as client:
            assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
            token = app.state.auth.get_agent_token()
            act = client.post(
                "/internal/panel-mode/activate",
                json={"ttl_seconds": 1}, headers={"Authorization": f"Bearer {token}"},
            )
            assert act.status_code == 200
            assert reg.is_active() is True
            # Simulate elapsed time past expiry.
            mode_id = act.json()["mode_id"]
            reg._modes[mode_id]["expires_at"] = 0.0
            assert reg.is_active() is False
            assert client.get("/api/v1/panel/mode").json()["active"] is False
    finally:
        db.close()


@pytest.mark.enforce_panel_mode
def test_heartbeat_does_not_resurrect_deactivated_lease(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    try:
        with TestClient(app, base_url="http://127.0.0.1:18746") as client:
            assert client.post("/api/v1/auth/local-session", json={}).status_code == 200
            token = app.state.auth.get_agent_token()
            h = {"Authorization": f"Bearer {token}"}
            act = client.post("/internal/panel-mode/activate", json={"ttl_seconds": 60, "session_id": "s1"}, headers=h)
            mid = act.json()["mode_id"]
            off = client.post("/internal/panel-mode/deactivate", json={"mode_id": mid}, headers=h)
            assert off.json()["active"] is False
            stale = client.post("/internal/panel-mode/heartbeat", json={"mode_ids": [mid]}, headers=h)
            assert stale.status_code == 200
            assert stale.json()["valid_mode_ids"] == []
            assert client.get("/api/v1/panel/mode").json()["active"] is False
    finally:
        db.close()


@pytest.mark.enforce_panel_mode
def test_mcp_tools_are_read_only_while_panel_mode_lease_is_active(tmp_path):
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    try:
        with TestClient(app, base_url="http://127.0.0.1:18746") as client:
            token = app.state.auth.get_agent_token()
            ah = {"Authorization": f"Bearer {token}"}
            act = client.post("/internal/panel-mode/activate", json={"ttl_seconds": 60}, headers=ah)
            mid = act.json()["mode_id"]
            blocked = client.post("/internal/mcp/tools/askme_submit_answer", json={}, headers=ah)
            assert blocked.status_code == 200
            env = blocked.json()
            assert env["ok"] is False and env["error"]["code"] == "PANEL_MODE_READ_ONLY"
            for tool in ("askme_select_candidates", "askme_create_task", "askme_pause_task", "askme_export_task"):
                e = client.post(f"/internal/mcp/tools/{tool}", json={}, headers=ah).json()
                assert e["ok"] is False and e["error"]["code"] == "PANEL_MODE_READ_ONLY", tool
            # allowed workflow commit proceeds past the panel gate (fails schema later)
            commit = client.post("/internal/mcp/tools/askme_commit_initial_candidates", json={}, headers=ah).json()
            assert commit["error"]["code"] != "PANEL_MODE_READ_ONLY"
            client.post("/internal/panel-mode/deactivate", json={"mode_id": mid}, headers=ah)
            after = client.post("/internal/mcp/tools/askme_submit_answer", json={}, headers=ah).json()
            assert after["error"]["code"] != "PANEL_MODE_READ_ONLY"
    finally:
        db.close()


@pytest.mark.enforce_panel_mode
def test_last_panel_deactivate_requests_graceful_shutdown(tmp_path):
    import time
    cfg, db = _setup(tmp_path)
    app = create_app(cfg)
    calls = []
    app.state.request_shutdown = lambda: calls.append("shutdown")
    try:
        with TestClient(app, base_url="http://127.0.0.1:18746") as client:
            token = app.state.auth.get_agent_token()
            h = {"Authorization": f"Bearer {token}"}
            act = client.post("/internal/panel-mode/activate", json={"ttl_seconds": 60}, headers=h)
            assert act.status_code == 200
            mid = act.json()["mode_id"]
            off = client.post("/internal/panel-mode/deactivate", json={"mode_id": mid}, headers=h)
            assert off.status_code == 200 and off.json()["active"] is False
            deadline = time.time() + 1.5
            while time.time() < deadline and not calls:
                time.sleep(0.05)
            assert calls == ["shutdown"]
            # explicit internal shutdown also asks the server to exit (fresh state)
            calls.clear()
            app.state.panel_shutdown_requested = False
            sd = client.post("/internal/shutdown", json={}, headers=h)
            assert sd.status_code == 200 and sd.json()["shutting_down"] is True
            deadline = time.time() + 1.5
            while time.time() < deadline and not calls:
                time.sleep(0.05)
            assert calls == ["shutdown"]
    finally:
        db.close()
