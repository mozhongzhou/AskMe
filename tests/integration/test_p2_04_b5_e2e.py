"""P2-04 B5 A-4-style Host Bridge E2E using real HTTP routes + fake Hermes ctx."""

from __future__ import annotations

import importlib.util
import json

import pytest
from fastapi.testclient import TestClient

from askme.adapters.http.app import create_app
from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import run_migrations
from askme.application.analysis_service import AnalysisService
from askme.application.auth_service import AuthService
from askme.application.candidates_service import CandidateService
from askme.application.tasks_service import TaskService
from askme.config import PROJECT_ROOT, load_config

SESSION_KEY = "agent:demo:local:dm:local-e2eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee"


def _load_plugin():
    path = PROJECT_ROOT / "plugin" / "askme_host" / "__init__.py"
    spec = importlib.util.spec_from_file_location("askme_host_b5_e2e", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class State:
    def __init__(self, data_dir=None):
        self.data = {}
        self.data_dir = data_dir

    def get(self, k, d=None):
        return self.data.get(k, d)

    def set(self, k, v):
        self.data[k] = v


class FakeCtx:
    def __init__(self, tmp_path):
        self.profile_name = "demo"
        self._manager = type("Mgr", (), {"_cli_ref": None})()
        self.state = State(tmp_path / "profile" / "plugin-data" / "askme-host")
        self.commands = {}
        self.hooks = {}
        self.injected = []

    def _gateway_injection_allowed(self):
        return True

    def session_surface(self):
        return "local"

    def register_command(self, name, handler, **kwargs):
        self.commands[name] = handler

    def register_hook(self, name, handler):
        self.hooks[name] = handler

    def inject_message(self, message, *, role="user", session_key=""):
        self.injected.append({"message": message, "role": role, "session_key": session_key})
        return True

    def on_unload(self, cb):
        pass


def _initial_doc(task_id, revision):
    return {
        "schema_version": "1.1", "task_id": task_id, "based_on_task_revision": revision,
        "candidates": [{
            "candidate_id": "c1", "text": "预算是多少？", "angle_tag": "约束",
            "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
            "source_refs": [],
        }],
    }


def _delta(t, aid, rev, **extra):
    doc = {
        "schema_version": "1.1", "op_id": "op-e2e-0001", "task_id": t, "answer_id": aid,
        "based_on_task_revision": rev,
        "answer_feedback": {"summary": "用户给出预算"},
        "info_node_proposals": [{
            "proposal_id": "summary-1", "kind": "DERIVED_SUMMARY",
            "content": "用户说明了预算与维护偏好。",
            "source_refs": [f"answer:{aid}"], "sensitivity": "NORMAL",
            "task_activation_proposal": "ACTIVATE",
        }], "relations": [], "premise_checks": [],
        "conflict_proposals": [],
        "coverage_update": {"touched_areas": ["预算"], "open_questions": []},
        "candidate_set": {"generation_mode": "brainstorm", "candidates": [
            {"candidate_id": "cand1", "text": "数据量多大？", "angle_tag": "角度",
             "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
             "source_refs": [f"answer:{aid}"], "options": ["选项一", "选项二"], "recommended_order": 1},
            {"candidate_id": "cand2", "text": "接受命令行维护吗？", "angle_tag": "角度",
             "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
             "source_refs": [f"answer:{aid}"], "options": ["选项一", "选项二"], "recommended_order": 2},
        ]},
        "evidence_refs": [],
    }
    doc.update(extra)
    return doc


def test_a4_style_bridge_e2e_http_plugin_injection(tmp_path, monkeypatch):
    cfg = load_config(env={}, overrides={"storage.data_dir": str(tmp_path / "home"), "server.port": 18741})
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    run_migrations(db, PROJECT_ROOT / "migrations")
    tasks = TaskService(db, cfg)
    cands = CandidateService(db, cfg)
    analysis = AnalysisService(db, cfg)
    auth = AuthService(db, cfg.runtime_dir)
    token = auth.get_agent_token()
    created = tasks.create_task({
        "idempotency_key": "e2e-create", "expected_revision": 0,
        "head_question": "A-4 bridge NAS", "workspace_name": "家庭",
    })
    w, t = created["workspace_id"], created["task"]["task_id"]
    init = cands.commit_initial_candidates({
        "idempotency_key": "e2e-init", "expected_revision": 1, "workspace_id": w, "task_id": t,
        "candidates": _initial_doc(t, 1),
    })
    sel = cands.select_candidates({
        "idempotency_key": "e2e-sel", "expected_revision": 2, "workspace_id": w, "task_id": t,
        "candidate_set_id": init["candidate_set"]["candidate_set_id"],
        "candidate_ids": [init["candidate_set"]["candidates"][0]["candidate_id"]],
    })
    qid = sel["active_question_id"]
    app = create_app(cfg)
    monkeypatch.setenv("ASKME_HOME", str(cfg.data_dir))
    monkeypatch.setenv("ASKME_BASE_URL", "http://127.0.0.1:18741")
    monkeypatch.setenv("ASKME_DISABLE_POLLER", "1")
    monkeypatch.setenv("ASKME_PROFILE_HOME_HASH", "c" * 64)
    mod = _load_plugin()
    ctx = FakeCtx(tmp_path)
    mod.register(ctx)
    with TestClient(app, base_url="http://127.0.0.1:18741") as client:
        pair = client.post("/api/v1/auth/pair", json={"code": auth.create_pairing_code()["code"]})
        assert pair.status_code == 200, pair.text
        csrf = pair.json()["csrf_token"]

        def adapter(method, url, *, payload=None, token_arg=None, token="", timeout=8.0):
            path = url.replace("http://127.0.0.1:18741", "")
            headers = {"Authorization": f"Bearer {token}"} if token else {}
            r = client.request(method, path, json=payload, headers=headers)
            if r.status_code >= 400:
                code = None
                try:
                    err = r.json().get("error", {})
                    code = err.get("code") if isinstance(err, dict) else None
                except Exception:
                    pass
                raise mod.PluginHTTPError(r.text, status=r.status_code, code=code)
            return r.json()

        monkeypatch.setattr(mod, "_request_json", adapter)
        req = client.post(
            f"/api/v1/panel/tasks/{t}/host-binding/request", json={},
            headers={"X-AskMe-CSRF": csrf},
        )
        assert req.status_code == 200, req.text
        code = req.json()["code"]
        assert "askme-connect" not in ctx.commands
        out = mod._askme_connect(
            ctx, code, request_fn=adapter,
            session_key=SESSION_KEY, session_id="local-eeeeeeee",
        )
        assert "AskMe 已连接" in out and SESSION_KEY not in out and token not in out
        assert mod._state_get(ctx, "bindings")[0]["task_id"] == t
        st = client.get(f"/api/v1/panel/tasks/{t}/host-binding")
        assert st.json()["connected"] is True and SESSION_KEY not in st.text

        # scenario 1: Panel submits Answer -> outbox
        ans = client.post(
            f"/api/v1/panel/tasks/{t}/answers",
            json={
                "schema_version": "1.0", "idempotency_key": "e2e-ans-01", "expected_revision": 3,
                "question_id": qid, "exit_kind": "FREE",
                "raw_text": "E2E-RAW-SECRET 预算 3000 元",
            },
            headers={"X-AskMe-CSRF": csrf},
        )
        assert ans.status_code == 200, ans.text
        wi = db.query_one("SELECT * FROM work_items WHERE kind='ANALYSIS' AND task_id=?", (t,))
        assert wi["status"] == "OPEN"

        # scenario 2-3: plugin poll injects into exact session (AskMe panel mode active)
        act = client.post(
            "/internal/panel-mode/activate",
            json={"label": "demo", "session_id": "local-eeeeeeee", "ttl_seconds": 60},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert act.status_code == 200, act.text
        mod._lock_session(ctx, "local-eeeeeeee", act.json()["mode_id"])
        counts = mod.poll_once(ctx, request_fn=adapter)
        assert counts["delivered"] == 1 and counts["failed"] == 0
        assert len(ctx.injected) == 1
        inj = ctx.injected[0]
        assert inj["session_key"] == SESSION_KEY
        assert "[AskMe Work Item]" in inj["message"] and wi["id"] in inj["message"]
        assert "E2E-RAW-SECRET" not in inj["message"] and token not in inj["message"]
        rows = db.query("SELECT * FROM host_outbox WHERE work_item_id=?", (wi["id"],))
        assert rows[0]["status"] == "DELIVERED"
        wi2 = db.query_one("SELECT * FROM work_items WHERE id=?", (wi["id"],))
        assert wi2["status"] == "DELIVERED"

        # scenario 4: host reads Context via HTTP using agent token
        hs = {"Authorization": f"Bearer {token}"}
        # internal MCP context build route
        ctx_r = client.post(
            "/internal/mcp/tools/askme_get_turn_context",
            json={"schema_version": "1.0", "workspace_id": w, "task_id": t,
                  "purpose": "analysis", "work_item_id": wi["id"]},
            headers=hs,
        )
        assert ctx_r.status_code == 200, ctx_r.text
        packet = ctx_r.json().get("result", ctx_r.json())
        assert "E2E-RAW-SECRET" in json.dumps(packet, ensure_ascii=False)  # analysis context includes answer
        assert token not in ctx_r.text

        # scenario 5-6: Host commits Analysis -> Work Item/Outbox complete
        res = analysis.commit_analysis({
            "idempotency_key": "e2e-commit", "expected_revision": 4, "workspace_id": w, "task_id": t,
            "delta": _delta(t, wi2["answer_id"], 4,
                            based_on_branch_revision=wi2["base_branch_revision"],
                            based_on_question_revision=wi2["base_question_revision"]),
        })
        assert res["analysis"]["status"] == "ANALYSIS_COMMITTED"
        final_wi = db.query_one("SELECT * FROM work_items WHERE id=?", (wi["id"],))
        final_out = db.query_one("SELECT status FROM host_outbox WHERE work_item_id=?", (wi["id"],))
        assert final_wi["status"] == "COMPLETED" and final_out["status"] == "COMPLETED"
        # idempotent replay does not create another work item/outbox
        replay = analysis.commit_analysis({
            "idempotency_key": "e2e-commit", "expected_revision": 4, "workspace_id": w, "task_id": t,
            "delta": _delta(t, wi2["answer_id"], 4,
                            based_on_branch_revision=wi2["base_branch_revision"],
                            based_on_question_revision=wi2["base_question_revision"]),
        })
        assert replay["analysis"]["status"] == "ANALYSIS_COMMITTED"
        assert db.query_one("SELECT COUNT(*) AS c FROM work_items WHERE task_id=?", (t,))["c"] == 1

        # scenario 9: plugin restart with persisted binding does not duplicate completed work
        ctx2 = FakeCtx(tmp_path)
        ctx2.state.set("bindings", ctx.state.get("bindings"))
        counts2 = mod.poll_once(ctx2, request_fn=adapter)
        assert counts2["delivered"] == 0 and not ctx2.injected
        # scenario 10: revoke -> panel stale/disconnected, outbox access rejected
        rev = client.post(f"/api/v1/panel/tasks/{t}/host-binding/revoke", json={},
                          headers={"X-AskMe-CSRF": csrf})
        assert rev.status_code == 200 and rev.json()["host_binding"]["connected"] is False
        st2 = client.get(f"/api/v1/panel/tasks/{t}/host-binding")
        assert st2.json()["connected"] is False
    db.close()
