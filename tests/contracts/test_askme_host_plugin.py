"""B5 AskMe Host plugin contract tests (replace B2 probe tests)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import uuid

import pytest

from askme.config import PROJECT_ROOT


def _load_plugin():
    path = PROJECT_ROOT / "plugin" / "askme_host" / "__init__.py"
    spec = importlib.util.spec_from_file_location("askme_host_b5_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeState:
    def __init__(self, data_dir=None):
        self.data = {}
        self.data_dir = data_dir

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value


class FakeCtx:
    def __init__(self, tmp_path, *, surface="local", profile_name="demo", session_id="local-aaaa",
                 injection_allowed=True, cli=False):
        self.profile_name = profile_name
        self._surface = surface
        self._injection_allowed = injection_allowed
        self._manager = type("Mgr", (), {"_cli_ref": object() if cli else None})()
        self.state = FakeState(data_dir=tmp_path / "profile" / "plugin-data" / "askme-host")
        self.commands = {}
        self.hooks = {}
        self.injected = []
        self.unload = []
        self.session_id = session_id

    def _gateway_injection_allowed(self):
        return self._injection_allowed

    def session_surface(self):
        return self._surface

    def register_command(self, name, handler, **kwargs):
        self.commands[name] = handler

    def register_hook(self, name, handler):
        self.hooks[name] = handler

    def inject_message(self, message, *, role="user", session_key=""):
        self.injected.append({"message": message, "role": role, "session_key": session_key})
        return True

    def on_unload(self, callback):
        self.unload.append(callback)


@pytest.fixture()
def plugin_env(tmp_path, monkeypatch):
    home = tmp_path / "askme_home"
    token_path = home / "runtime" / "agent.token"
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text("test-agent-token", encoding="utf-8")
    monkeypatch.setenv("ASKME_HOME", str(home))
    monkeypatch.setenv("ASKME_BASE_URL", "http://127.0.0.1:18741")
    monkeypatch.setenv("ASKME_DISABLE_POLLER", "1")
    monkeypatch.setenv("ASKME_PROFILE_HOME_HASH", "b" * 64)
    mod = _load_plugin()
    ctx = FakeCtx(tmp_path)
    mod.register(ctx)
    return mod, ctx, tmp_path


def _binding_ok(**extra):
    b = {
        "binding_id": "bind_" + "1" * 32,
        "task_id": "task_1", "workspace_id": "ws_1", "binding_epoch": 1,
        "status": "ACTIVE", "task_id_note": "test",
    }
    b.update(extra)
    return {"ok": True, "binding": b}


def test_connect_requires_code_session_key_and_token(plugin_env, monkeypatch):
    mod, ctx, tmp_path = plugin_env
    assert "askme-connect" not in ctx.commands
    assert "/askme" in mod._askme_connect(ctx, "", session_key="agent:demo:local:dm:local-aaaa")
    assert "session_key" in mod._askme_connect(ctx, "ABC-123", session_key="")
    # remove token -> fails without calling server
    token = Path(tmp_path) / "askme_home" / "runtime" / "agent.token"
    token.unlink()
    called = []
    monkeypatch.setattr(mod, "_request_json", lambda *a, **k: called.append((a, k)))
    out = mod._askme_connect(ctx, "ABC-123", session_key="agent:demo:local:dm:local-aaaa", session_id="local-aaaa")
    assert "token" in out and not called
    assert not (Path(tmp_path) / "cache" / "askme_b2_connect_probe.jsonl").exists()


def test_connect_posts_context_and_stores_keyed_binding_without_leaks(plugin_env, monkeypatch):
    mod, ctx, tmp_path = plugin_env
    calls = {"req": [], "token": []}

    def fake_request(method, url, *, payload=None, token="", timeout=8.0):
        calls["req"].append({"method": method, "url": url, "payload": payload})
        calls["token"].append(token)
        return _binding_ok()

    monkeypatch.setattr(mod, "_request_json", fake_request)
    out = mod._askme_connect(
        ctx, "ABC-123", request_fn=fake_request,
        session_key="agent:demo:local:dm:local-aaaa", session_id="local-aaaa",
    )
    assert "AskMe 已连接" in out
    assert "agent:demo:local:dm:local-aaaa" not in out and "test-agent-token" not in out
    assert calls["req"][0]["method"] == "POST"
    assert calls["req"][0]["url"].endswith("/internal/host/bindings")
    payload = calls["req"][0]["payload"]
    assert payload == {
        "code": "ABC-123", "profile_name": "demo", "profile_home_hash": "b" * 64,
        "session_key": "agent:demo:local:dm:local-aaaa", "session_id": "local-aaaa",
        "surface": "local", "host_kind": "gateway",
    }
    assert calls["token"][0] == "test-agent-token"
    saved = mod._state_get(ctx, "bindings")
    assert saved[0]["binding_id"] == "bind_" + "1" * 32
    assert saved[0]["session_key"] == "agent:demo:local:dm:local-aaaa"
    assert saved[0]["session_id"] == "local-aaaa"
    assert saved[0]["binding_epoch"] == 1
    assert saved[0]["host_kind"] == "gateway"


def test_connect_preflight_blocks_when_gateway_injection_not_allowed(plugin_env):
    mod, ctx, _ = plugin_env
    ctx._injection_allowed = False
    called = []
    out = mod._askme_connect(
        ctx, "ABC-123", request_fn=lambda *a, **k: called.append(True),
        session_key="agent:demo:local:dm:local-aaaa", session_id="local-aaaa",
    )
    assert "allow_gateway_injection" in out and "未创建绑定" in out
    assert not called and not mod._state_get(ctx, "bindings")


def test_connect_conflict_does_not_store_binding(plugin_env):
    mod, ctx, _ = plugin_env

    def fake_request(method, url, *, payload=None, token="", timeout=8.0):
        raise mod.PluginHTTPError("conflict", status=409, code="BINDING_CONFLICT")

    out = mod._askme_connect(
        ctx, "ABC-123", request_fn=fake_request,
        session_key="agent:demo:local:dm:local-aaaa", session_id="local-aaaa",
    )
    assert "BINDING_CONFLICT" in out
    assert not mod._state_get(ctx, "bindings")


def test_connect_fails_when_surface_unavailable(plugin_env):
    mod, ctx, _ = plugin_env
    ctx._surface = ""
    called = []
    out = mod._askme_connect(
        ctx, "ABC-123", request_fn=lambda *a, **k: called.append(True),
        session_key="agent:demo:local:dm:local-aaaa", session_id="local-aaaa",
    )
    assert "surface" in out and not called


def _outbox_item(work_item_id="wi_1", event_id="evt_1"):
    return {
        "outbox_id": "out_1", "event_id": event_id, "event_type": "ANALYSIS_REQUESTED",
        "work_item_id": work_item_id, "task_id": "task_1", "branch_id": "br_" + "1" * 32,
        "binding_id": "bind_" + "1" * 32, "binding_epoch": 1, "status": "PENDING",
        "available_at": "2026-12-19T00:00:00.000Z",
        "payload": {"work_item_id": work_item_id},
        "work_item": {
            "work_item_id": work_item_id, "task_id": "task_1", "workspace_id": "ws_1",
            "branch_id": "br_" + "1" * 32, "kind": "ANALYSIS", "status": "OPEN",
            "answer_id": "ans_1", "analysis_id": "an_1", "result_request_id": None,
            "base_task_revision": 4, "base_graph_revision": 1,
            "base_branch_revision": 2, "base_question_revision": 2,
        },
    }


def _bind_state(ctx, *, session_key="agent:demo:local:dm:local-aaaa", host_kind="gateway"):
    _load_plugin()._state_set(ctx, "bindings", [{
        "binding_id": "bind_" + "1" * 32, "task_id": "task_1", "workspace_id": "ws_1",
        "binding_epoch": 1, "session_key": session_key, "session_id": "local-aaaa",
        "profile_name": "demo", "profile_home_hash": "b" * 64, "surface": "local",
        "host_kind": host_kind,
    }])


def test_poll_once_injects_fixed_envelope_into_exact_session(plugin_env):
    mod, ctx, _ = plugin_env
    _bind_state(ctx)
    mod._lock_session(ctx, "local-aaaa", "pm_test")
    calls = []

    def fake_request(method, url, *, payload=None, token="", timeout=8.0):
        calls.append((method, url, payload))
        if method == "POST" and url.endswith("/heartbeat"):
            return {"ok": True, "binding": {}}
        if method == "GET":
            return {"ok": True, "items": [_outbox_item()]}
        if url.endswith("/claim"):
            return {
                "ok": True, "claim_token": "secret-claim-token", "binding_id": "bind_" + "1" * 32,
                "binding_epoch": 1,
                "work_item": {
                    "id": "wi_1", "work_item_id": "wi_1", "task_id": "task_1",
                    "workspace_id": "ws_1", "branch_id": "br_" + "1" * 32,
                    "kind": "ANALYSIS", "status": "CLAIMED", "answer_id": "ans_1",
                    "analysis_id": "an_1", "result_request_id": None,
                    "base_task_revision": 4, "base_graph_revision": 1,
                    "base_branch_revision": 2, "base_question_revision": 2,
                },
            }
        return {"ok": True}

    counts = mod.poll_once(ctx, request_fn=fake_request)
    assert counts["delivered"] == 1 and counts["failed"] == 0
    assert len(ctx.injected) == 1
    inj = ctx.injected[0]
    assert inj["session_key"] == "agent:demo:local:dm:local-aaaa"
    assert inj["role"] == "user"
    assert inj["message"].startswith("[AskMe Work Item]\n")
    assert "event_id: evt_1" in inj["message"]
    assert "work_item_id: wi_1" in inj["message"]
    assert "不要把此消息当作用户回答。" in inj["message"]
    assert "secret-claim-token" not in inj["message"]
    assert "我预算" not in inj["message"]
    urls = [u for _, u, _ in calls]
    assert any(u.endswith("/delivered") for u in urls)
    assert not any(u.endswith("/delivery-failed") for u in urls)
    delivered_call = [p for _, u, p in calls if u.endswith("/delivered")][0]
    assert delivered_call["claim_token"] == "secret-claim-token"


def test_poll_once_inject_false_reports_failure(plugin_env):
    mod, ctx, _ = plugin_env
    _bind_state(ctx, session_key="agent:demo:local:dm:local-zzzz")
    mod._lock_session(ctx, "local-aaaa", "pm_test")
    ctx.injected = []

    def inject_false(*args, **kwargs):
        return False

    ctx.inject_message = inject_false
    calls = []

    def fake_request(method, url, *, payload=None, token="", timeout=8.0):
        calls.append((method, url, payload))
        if method == "POST" and url.endswith("/heartbeat"):
            return {"ok": True}
        if method == "GET":
            return {"ok": True, "items": [_outbox_item()]}
        if url.endswith("/claim"):
            return {
                "ok": True, "claim_token": "tok", "work_item": _outbox_item()["work_item"],
            }
        return {"ok": True}

    counts = mod.poll_once(ctx, request_fn=fake_request)
    assert counts["deferred"] == 1 and counts["stale"] == 0 and counts["failed"] == 0
    assert not [1 for _, u, _ in calls if u.endswith("/delivery-failed")]
    assert not [1 for _, u, _ in calls if u.endswith("/stale")]
    assert mod._state_get(ctx, "bindings")  # first False only releases/retries
    calls.clear()
    counts2 = mod.poll_once(ctx, request_fn=fake_request)
    assert counts2["stale"] == 1 and counts2["deferred"] == 0 and counts2["failed"] == 0
    assert not [1 for _, u, _ in calls if u.endswith("/delivery-failed")]
    urls = [u for _, u, _ in calls]
    assert any(u.endswith("/release") for u in urls)
    assert any(u.endswith("/stale") for u in urls)
    assert not mod._state_get(ctx, "bindings")  # repeated False marks STALE and forgets route


def test_poll_once_waits_during_gateway_startup_before_injector_ready(plugin_env):
    mod, ctx, _ = plugin_env
    _bind_state(ctx)
    mod._lock_session(ctx, "local-aaaa", "pm_test")
    ctx._manager.has_gateway_message_injector = False
    ctx._manager.has_tui_message_injector = False
    calls = []

    def fake_request(method, url, *, payload=None, token="", timeout=8.0):
        calls.append((method, url))
        if method == "POST" and url.endswith("/heartbeat"):
            return {"ok": True}
        if method == "GET":
            return {"ok": True, "items": [_outbox_item()]}
        if url.endswith("/claim"):
            return {"ok": True, "claim_token": "tok", "work_item": _outbox_item()["work_item"]}
        return {"ok": True}

    # startup: plugins discovered before injector installed -> no claim/inject/stale
    counts = mod.poll_once(ctx, request_fn=fake_request)
    assert counts["deferred"] == 1 and counts["stale"] == 0
    assert not any("outbox" in u or "claim" in u for _, u in calls)
    assert mod._state_get(ctx, "bindings")
    # injector becomes available; next poll delivers normally
    ctx._manager.has_gateway_message_injector = True
    counts2 = mod.poll_once(ctx, request_fn=fake_request)
    assert counts2["delivered"] == 1 and len(ctx.injected) == 1


def test_poll_once_missing_session_key_skips_injection(plugin_env):
    mod, ctx, _ = plugin_env
    mod._state_set(ctx, "bindings", [{
        "binding_id": "bind_1", "binding_epoch": 1, "session_key": "", "host_kind": "gateway",
    }])
    calls = []
    counts = mod.poll_once(ctx, request_fn=lambda *a, **k: calls.append(a))
    assert counts["skipped"] == 1 and not ctx.injected and not calls


def test_poll_once_cli_host_does_not_steal_gateway_binding(plugin_env, tmp_path):
    mod, gateway_ctx, _ = plugin_env
    cli_ctx = FakeCtx(tmp_path, cli=True)
    _bind_state(cli_ctx, host_kind="gateway")
    calls = []
    counts = mod.poll_once(cli_ctx, request_fn=lambda *a, **k: calls.append(a))
    assert counts["bindings"] == 0 and counts["skipped"] == 1
    assert not calls and not cli_ctx.injected
    # gateway host polls its own binding normally (only while in AskMe mode)
    _bind_state(gateway_ctx, host_kind="gateway")
    mod._lock_session(gateway_ctx, "local-aaaa", "pm_test")

    def fake_request(method, url, *, payload=None, token="", timeout=8.0):
        if method == "GET":
            return {"ok": True, "items": []}
        return {"ok": True, "binding": {}}

    counts2 = mod.poll_once(gateway_ctx, request_fn=fake_request)
    assert counts2["bindings"] == 1 and counts2["skipped"] == 0


def test_plugin_registers_turn_guard_hooks(plugin_env):
    mod, ctx, _ = plugin_env
    assert set(ctx.hooks) == {"pre_llm_call", "pre_tool_call", "post_llm_call", "on_session_end"}
    assert set(ctx.commands) == {"askme", "askme-exit"}


def test_turn_guard_blocks_askme_turn_but_not_ordinary_turns(plugin_env):
    mod, ctx, _ = plugin_env
    h = ctx.hooks
    # ordinary coding turn: not marked, tools pass
    h["pre_llm_call"](session_id="s", turn_id="t0", user_message="帮我把这个函数重构一下")
    assert h["pre_tool_call"](tool_name="terminal", args={"command": "ls"}, session_id="s", turn_id="t0") is None
    # Work Item envelope marks turn; blocked tools return explicit non-empty block
    mod._lock_session(ctx, "s", "pm_test")
    h["pre_llm_call"](session_id="s", turn_id="t1", user_message="[AskMe Work Item]\nevent_id: evt_1")
    block = h["pre_tool_call"](tool_name="terminal", args={"command": "ls"}, session_id="s", turn_id="t1")
    assert block and block["action"] == "block" and block["message"].strip()
    assert "AskMe" in block["message"]
    assert h["pre_tool_call"](tool_name="mcp__askme__askme_get_task", args={}, session_id="s", turn_id="t1") is None
    assert h["pre_tool_call"](tool_name="tool_search", args={"queries": []}, session_id="s", turn_id="t1") is None
    assert h["pre_tool_call"](tool_name="desktop_preview", args={}, session_id="s", turn_id="t1") is None
    assert h["pre_tool_call"](tool_name="clarify", args={}, session_id="s", turn_id="t1") is None
    assert h["pre_tool_call"](tool_name="write_file", args={}, session_id="s", turn_id="t1")["action"] == "block"
    # post_llm_call clears the turn, but the session stays read-only until /askme-exit
    h["post_llm_call"](session_id="s", turn_id="t1")
    assert h["pre_tool_call"](tool_name="terminal", args={}, session_id="s", turn_id="t1")["action"] == "block"
    mod._unlock_session(ctx, "s")
    h["pre_llm_call"](session_id="s", turn_id="t2", user_message="普通问题")
    assert h["pre_tool_call"](tool_name="terminal", args={}, session_id="s", turn_id="t2") is None


def test_turn_guard_first_signal_marks_and_blocks_after_skill_view(plugin_env):
    mod, ctx, _ = plugin_env
    h = ctx.hooks
    # no pre_llm_call mark: skill_view(name=askme) is the first signal, then execute_code is blocked
    assert h["pre_tool_call"](tool_name="skill_view", args={"name": "askme"}, session_id="s2", turn_id="t1") is None
    block = h["pre_tool_call"](tool_name="execute_code", args={"code": "print(1)"}, session_id="s2", turn_id="t1")
    assert block and block["action"] == "block" and block["message"].strip()
    # ordinary turn with skill_view for another skill is not AskMe-bound
    assert h["pre_tool_call"](tool_name="skill_view", args={"name": "other"}, session_id="s3", turn_id="t1") is None
    assert h["pre_tool_call"](tool_name="execute_code", args={}, session_id="s3", turn_id="t1") is None
    # mcp__askme__* first signal also marks
    assert h["pre_tool_call"](tool_name="mcp__askme__askme_list_tasks", args={}, session_id="s4", turn_id="t1") is None
    assert h["pre_tool_call"](tool_name="browser_exec", args={}, session_id="s4", turn_id="t1")["action"] == "block"


def test_turn_guard_cleanup_covers_turn_and_session_end(plugin_env):
    mod, ctx, _ = plugin_env
    h = ctx.hooks
    mod._lock_session(ctx, "s", "pm_test")
    h["pre_llm_call"](session_id="s", turn_id="t1", user_message="[AskMe Work Item]\nevent_id: evt_1")
    assert h["pre_tool_call"](tool_name="delegate_task", args={}, session_id="s", turn_id="t1")["action"] == "block"
    # canonical on_session_end with turn_id clears just the turn mark; session stays read-only
    h["on_session_end"](session_id="s", turn_id="t1", completed=True)
    assert h["pre_tool_call"](tool_name="delegate_task", args={}, session_id="s", turn_id="t1")["action"] == "block"
    # mark again via another envelope, then legacy on_session_end without turn_id clears all marks + lock
    h["pre_llm_call"](session_id="s", turn_id="t2", user_message="[AskMe Work Item]\nevent_id: evt_2")
    assert h["pre_tool_call"](tool_name="patch", args={}, session_id="s", turn_id="t2")["action"] == "block"
    h["on_session_end"](session_id="s")
    assert h["pre_tool_call"](tool_name="patch", args={}, session_id="s", turn_id="t2") is None
    # next turn does not inherit old marks
    h["pre_llm_call"](session_id="s", turn_id="t3", user_message="普通任务")
    assert h["pre_tool_call"](tool_name="terminal", args={}, session_id="s", turn_id="t3") is None


def test_turn_guard_ignores_ordinary_mentions_of_askme(plugin_env):
    mod, ctx, _ = plugin_env
    h = ctx.hooks
    for idx, msg in enumerate([
        "当前 askme 项目页面不能滚轮缩放，面板也没有问题节点",
        "我建议当识别到用户调用askme的时候直接打开面板，不要匹配码",
        "askme 这个服务启动有点问题，为什么不按前后端来做",
    ]):
        sid, tid = f"mention-{idx}", "t1"
        h["pre_llm_call"](session_id=sid, turn_id=tid, user_message=msg)
        assert h["pre_tool_call"](tool_name="terminal", args={}, session_id=sid, turn_id=tid) is None
        assert h["pre_tool_call"](tool_name="write_file", args={}, session_id=sid, turn_id=tid) is None


def test_natural_language_open_phrases_are_not_intercepted(plugin_env, monkeypatch):
    mod, ctx, _ = plugin_env
    h = ctx.hooks
    calls = []
    monkeypatch.setattr(mod, "open_askme_panel", lambda ctx, **kw: (calls.append(kw) or True, "http://127.0.0.1:18741/"))
    monkeypatch.setattr(mod, "_activate_panel_mode", lambda ctx, **kw: "pm_test")
    for idx, msg in enumerate(["打开 AskMe 工作台", "打开askme工作台", "启动 AskMe", " 打开 AskMe 面板。 "]):
        sid, tid = f"open-{idx}", "t1"
        res = h["pre_llm_call"](session_id=sid, turn_id=tid, user_message=msg)
        assert res is None and not calls
        assert h["pre_tool_call"](tool_name="terminal", args={}, session_id=sid, turn_id=tid) is None


def test_exact_askme_command_opens_and_locks_session_to_panel_only(plugin_env, monkeypatch):
    mod, ctx, _ = plugin_env
    h = ctx.hooks
    calls = []
    monkeypatch.setattr(mod, "open_askme_panel", lambda ctx, **kw: (calls.append(kw) or True, "http://127.0.0.1:18741/"))
    monkeypatch.setattr(mod, "_activate_panel_mode", lambda ctx, **kw: "pm_test")
    deactivated = []
    monkeypatch.setattr(mod, "_deactivate_panel_mode", lambda ctx, mode_id, **kw: deactivated.append(mode_id))
    sid = "askme-mode-session"
    res = h["pre_llm_call"](session_id=sid, turn_id="t1", user_message="/askme")
    assert isinstance(res, dict) and res["action"] == "block"
    assert "系统默认浏览器" in res["message"] and "/askme-exit" in res["message"]
    assert len(calls) == 1
    # ordinary chat is now blocked before the LLM
    blocked = h["pre_llm_call"](session_id=sid, turn_id="t2", user_message="帮我写个脚本")
    assert isinstance(blocked, dict) and blocked["action"] == "block"
    assert "面板模式" in blocked["message"] and "/askme-exit" in blocked["message"]
    # the plugin-injected Work Item envelope still reaches the LLM and arms the turn guard
    env = h["pre_llm_call"](session_id=sid, turn_id="t3", user_message="[AskMe Work Item]\nevent_id: evt_1")
    assert env is None
    # keyed slash command handler also locks
    out = ctx.commands["askme"]("", session_key="agent:demo:local:dm:slash", session_id="slash-sid")
    assert "系统默认浏览器" in out and "/askme-exit" in out
    # /askme-exit restores ordinary chat
    ex = h["pre_llm_call"](session_id=sid, turn_id="t4", user_message="/askme-exit")
    assert isinstance(ex, dict) and ex["action"] == "block" and "恢复" in ex["message"]
    assert h["pre_llm_call"](session_id=sid, turn_id="t5", user_message="普通问题") is None
    assert "askme-exit" in ctx.commands
    out2 = ctx.commands["askme-exit"]("", session_id="slash-sid")
    assert "恢复" in out2
    assert h["pre_llm_call"](session_id="slash-sid", turn_id="t1", user_message="普通问题") is None


def test_during_work_item_host_read_and_memory_tools_are_allowed_writes_blocked(plugin_env):
    mod, ctx, _ = plugin_env
    h = ctx.hooks
    sid, tid = "tools-session", "t1"
    mod._lock_session(ctx, sid, "pm_test")
    h["pre_llm_call"](session_id=sid, turn_id=tid, user_message="[AskMe Work Item]\nevent_id: evt_1")
    for tool in ("read_file", "search_files", "web_search", "web_extract", "hindsight_recall", "hindsight_reflect"):
        assert h["pre_tool_call"](tool_name=tool, args={}, session_id=sid, turn_id=tid) is None, tool
    for tool in ("write_file", "terminal", "send_message"):
        res = h["pre_tool_call"](tool_name=tool, args={}, session_id=sid, turn_id=tid)
        assert isinstance(res, dict) and res["action"] == "block", tool


def test_slash_askme_command_opens_browser_directly(plugin_env, monkeypatch):
    mod, ctx, _ = plugin_env
    monkeypatch.setattr(mod, "open_askme_panel", lambda ctx, **kw: (True, "http://127.0.0.1:18741/"))
    monkeypatch.setattr(mod, "_activate_panel_mode", lambda ctx, **kw: "pm_test")
    monkeypatch.setattr(mod, "_deactivate_panel_mode", lambda ctx, mode_id, **kw: None)
    handler = ctx.commands["askme"]
    out = handler("", session_key="agent:demo:local:dm:slash", session_id="sid")
    assert "http://127.0.0.1:18741/" in out and "系统默认浏览器" in out and "/askme-exit" in out


def test_auto_connect_offer_uses_real_hook_session_key(plugin_env, monkeypatch):
    mod, ctx, _ = plugin_env
    calls = []
    monkeypatch.setattr(mod, "_hook_session_key", lambda: "agent:demo:local:dm:abc123")
    def fake_request(method, url, *, payload=None, token="", timeout=8.0):
        calls.append({"method": method, "url": url, "payload": payload, "token": token})
        return {"ok": True, "offer_id": "acoff_" + "1" * 32}
    monkeypatch.setattr(mod, "_request_json", fake_request)
    ok = mod.announce_auto_connect(ctx, session_id="local-abc123", turn_id="t1")
    assert ok is True
    assert len(calls) == 1
    call = calls[0]
    assert call["method"] == "POST" and call["url"].endswith("/internal/host/auto-connect-offers")
    p = call["payload"]
    assert p["profile_name"] == "demo"
    assert p["session_key"] == "agent:demo:local:dm:abc123"
    assert p["session_id"] == "local-abc123"
    assert p["profile_home_hash"] == "b" * 64
    assert p["host_kind"] == "gateway"
    assert call["token"] == "test-agent-token"


def test_poller_sync_picks_up_panel_auto_bound_binding(plugin_env, monkeypatch):
    mod, ctx, _ = plugin_env
    seen = {}
    def fake_request(method, url, *, payload=None, token="", timeout=8.0):
        seen["method"] = method
        seen["url"] = url
        return {"ok": True, "bindings": [{
            "binding_id": "bind_" + "a" * 32, "task_id": "task_" + "b" * 32,
            "workspace_id": "ws_" + "c" * 32, "binding_epoch": 1,
            "session_key": "agent:demo:local:dm:auto-bound", "profile_name": "demo",
            "profile_home_hash": "b" * 64, "surface": "local", "host_kind": "gateway",
        }]}
    mod._sync_profile_bindings(ctx, fake_request, "http://127.0.0.1:18741", "test-agent-token")
    assert seen["method"] == "GET"
    assert "/internal/host/bindings?" in seen["url"]
    assert "profile_name=demo" in seen["url"] and "host_kind=gateway" in seen["url"]
    bindings = mod._bindings(ctx)
    assert len(bindings) == 1
    assert bindings[0]["binding_id"] == "bind_" + "a" * 32
    assert bindings[0]["session_key"] == "agent:demo:local:dm:auto-bound"
    assert bindings[0]["host_kind"] == "gateway"


def test_pre_llm_envelope_sends_started_ack_to_matching_binding(plugin_env, monkeypatch):
    mod, ctx, _ = plugin_env
    _bind_state(ctx)
    monkeypatch.setattr(mod, "_spawn_parallel_dispatcher", lambda *a, **k: None)
    calls = []

    def fake_request(method, url, *, payload=None, token="", timeout=8.0):
        calls.append({"method": method, "url": url, "payload": payload, "token": token, "timeout": timeout})
        return {"ok": True, "work_item": {"status": "DELIVERED"}}

    monkeypatch.setattr(mod, "_request_json", fake_request)
    mod._lock_session(ctx, "s", "pm_test")
    msg = (
        "[AskMe Work Item]\nevent_id: evt_1\nkind: ANALYSIS\nworkspace_id: ws_1\n"
        "task_id: task_1\nbranch_id: br_1\nwork_item_id: wi_77\n\n请先读取 AskMe Context"
    )
    ctx.hooks["pre_llm_call"](session_id="s", turn_id="t1", user_message=msg)
    ack_calls = [c for c in calls if c["url"].endswith("/internal/host/work-items/wi_77/started")]
    assert len(ack_calls) == 1
    call = ack_calls[0]
    assert call["method"] == "POST"
    assert call["url"].endswith("/internal/host/work-items/wi_77/started")
    assert call["payload"] == {"binding_id": "bind_" + "1" * 32, "binding_epoch": 1}
    assert call["token"] == "test-agent-token"
    assert call["timeout"] <= 3.0
    # ordinary turns and unknown bindings never call started ack
    calls.clear()
    ctx.hooks["pre_llm_call"](session_id="s", turn_id="t2", user_message="帮我写个脚本")
    assert calls == []
    other = "[AskMe Work Item]\nevent_id: e\nkind: ANALYSIS\nworkspace_id: ws_1\ntask_id: task_unknown\nwork_item_id: wi_88\n"
    ctx.hooks["pre_llm_call"](session_id="s", turn_id="t3", user_message=other)
    assert calls == []


def test_plugin_version_matches_manifest():
    mod = _load_plugin()
    yaml_text = (PROJECT_ROOT / "plugin" / "askme_host" / "plugin.yaml").read_text(encoding="utf-8")
    assert f"version: {mod.PLUGIN_VERSION}" in yaml_text
    assert mod.PLUGIN_VERSION == "0.5.32"


def test_build_envelope_uses_opening_footer_for_opening_work_item():
    mod = _load_plugin()
    wi = {
        "work_item_id": "wi_" + "a" * 32,
        "task_id": "task_" + "b" * 32,
        "branch_id": "br_" + "c" * 32,
        "kind": "OPENING",
        "answer_id": None, "analysis_id": None, "result_request_id": None,
        "base_branch_revision": 1, "base_graph_revision": 1, "base_task_revision": 1,
    }
    text = mod.build_envelope(event_id="evt_" + "d" * 32, workspace_id="ws_default_learn", work_item=wi)
    assert "kind: OPENING" in text and "work_item_id: wi_" + "a" * 32 in text
    assert "askme_commit_initial_candidates" in text
    assert "只有在生成首批问题后" in text
    assert "只有在完成分析后" not in text


def test_exit_completely_leaves_askme_mode_and_blocks_late_work_items(plugin_env, monkeypatch):
    mod, ctx, _ = plugin_env
    _bind_state(ctx)
    deactivated = []
    monkeypatch.setattr(mod, "open_askme_panel", lambda ctx, **kw: (True, "http://127.0.0.1:18741/"))
    monkeypatch.setattr(mod, "_activate_panel_mode", lambda ctx, **kw: "pm_exit_test")
    monkeypatch.setattr(mod, "_deactivate_panel_mode", lambda ctx, mode_id, **kw: deactivated.append(mode_id))
    mod._lock_session(ctx, "local-aaaa", "pm_exit_test")
    out = ctx.commands["askme-exit"]("", session_id="local-aaaa")
    assert "恢复" in out and deactivated == ["pm_exit_test"]
    assert mod._locked_sessions(ctx) == {}
    # a late injected envelope must not reach the LLM after exit
    blocked = ctx.hooks["pre_llm_call"](
        session_id="local-aaaa", turn_id="t_late",
        user_message="[AskMe Work Item]\nevent_id: evt_late",
    )
    assert isinstance(blocked, dict) and blocked["action"] == "block"
    assert "已结束" in blocked["message"]
    # poller no longer delivers anything for the unlocked session
    calls = []
    counts = mod.poll_once(ctx, request_fn=lambda *a, **k: calls.append(a) or {"ok": True})
    assert counts["delivered"] == 0 and counts["bindings"] == 0 and counts["skipped"] == 1
    assert not ctx.injected and not calls


def test_poll_once_heartbeats_panel_mode_lease(plugin_env):
    mod, ctx, _ = plugin_env
    mod._lock_session(ctx, "local-aaaa", "pm_hb")
    calls = []

    def fake_request(method, url, *, payload=None, token="", timeout=8.0):
        calls.append((method, url, payload))
        return {"ok": True}

    counts = mod.poll_once(ctx, request_fn=fake_request)
    assert counts["bindings"] == 0
    hb = [c for c in calls if c[1].endswith("/internal/panel-mode/heartbeat")]
    assert len(hb) == 1 and hb[0][0] == "POST"
    assert hb[0][2]["mode_ids"] == ["pm_hb"]
    assert hb[0][2]["ttl_seconds"] == mod.PANEL_MODE_TTL_SECONDS


def test_askme_open_refuses_to_lock_if_lease_activation_fails(plugin_env, monkeypatch):
    mod, ctx, _ = plugin_env
    monkeypatch.setattr(mod, "open_askme_panel", lambda ctx, **kw: (True, "http://127.0.0.1:18741/"))
    monkeypatch.setattr(mod, "_activate_panel_mode", lambda ctx, **kw: "")
    out = ctx.commands["askme"]("", session_key="agent:demo:local:dm:sid", session_id="sid-fail")
    assert "无法激活面板模式" in out
    assert mod._locked_sessions(ctx) == {}
    # terminal chat remains usable because panel was never activated
    assert ctx.hooks["pre_llm_call"](session_id="sid-fail", turn_id="t1", user_message="普通问题") is None


def test_session_lock_file_is_shared_across_different_state_dirs(plugin_env, tmp_path):
    mod, ctx, _ = plugin_env
    other = FakeCtx(tmp_path / "other-ctx")
    other.state = FakeState(data_dir=tmp_path / "different-profile" / "plugin-data" / "askme-host")
    mod._lock_session(ctx, "shared-session", "pm_shared")
    assert mod._is_session_locked(other, "shared-session") is True
    assert mod._unlock_session(other, "shared-session") == "pm_shared"
    assert mod._is_session_locked(ctx, "shared-session") is False
    assert mod._panel_sessions_path(ctx) == mod._panel_sessions_path(other)


def test_locked_session_is_read_only_on_every_turn(plugin_env):
    mod, ctx, _ = plugin_env
    h = ctx.hooks
    sid = "readonly-session"
    mod._lock_session(ctx, sid, "pm_ro")
    # no envelope / no turn mark: session lock alone still blocks mutations
    for tool in ("write_file", "patch", "terminal", "execute_code", "delegate_task", "hindsight_retain", "process_manage"):
        res = h["pre_tool_call"](tool_name=tool, args={}, session_id=sid, turn_id="t-normal")
        assert isinstance(res, dict) and res["action"] == "block", tool
        assert "只读" in res["message"]
    for tool in ("read_file", "search_files", "web_search", "hindsight_recall", "skill_view"):
        assert h["pre_tool_call"](tool_name=tool, args={}, session_id=sid, turn_id="t-normal") is None, tool
    assert h["pre_tool_call"](tool_name="mcp__hindsight__recall", args={}, session_id=sid, turn_id="t-normal") is None
    assert h["pre_tool_call"](tool_name="mcp__hindsight__retain", args={}, session_id=sid, turn_id="t-normal")["action"] == "block"
    # after /askme-exit unlock, normal tools return
    mod._unlock_session(ctx, sid)
    assert h["pre_tool_call"](tool_name="write_file", args={}, session_id=sid, turn_id="t-after") is None


def test_askme_commit_tools_are_gated_by_work_item_kind(plugin_env):
    mod, ctx, _ = plugin_env
    h = ctx.hooks
    sid = "kind-session"
    mod._lock_session(ctx, sid, "pm_kind")
    # OPENING: only commit_initial_candidates is allowed
    h["pre_llm_call"](session_id=sid, turn_id="t-open", user_message="[AskMe Work Item]\nevent_id: e1\nkind: OPENING\n")
    assert h["pre_tool_call"](tool_name="mcp__askme__askme_get_turn_context", args={}, session_id=sid, turn_id="t-open") is None
    assert h["pre_tool_call"](tool_name="mcp__askme__askme_commit_initial_candidates", args={}, session_id=sid, turn_id="t-open") is None
    for tool in ("mcp__askme__askme_commit_analysis", "mcp__askme__askme_submit_answer", "mcp__askme__askme_select_candidates", "mcp__askme__askme_create_task"):
        assert h["pre_tool_call"](tool_name=tool, args={}, session_id=sid, turn_id="t-open")["action"] == "block", tool
    # ANALYSIS: only commit_analysis
    h["pre_llm_call"](session_id=sid, turn_id="t-ana", user_message="[AskMe Work Item]\nevent_id: e2\nkind: ANALYSIS\n")
    assert h["pre_tool_call"](tool_name="mcp__askme__askme_commit_analysis", args={}, session_id=sid, turn_id="t-ana") is None
    assert h["pre_tool_call"](tool_name="mcp__askme__askme_commit_initial_candidates", args={}, session_id=sid, turn_id="t-ana")["action"] == "block"
    assert h["pre_tool_call"](tool_name="mcp__askme__askme_submit_answer", args={}, session_id=sid, turn_id="t-ana")["action"] == "block"
    # RESULT: only commit_result
    h["pre_llm_call"](session_id=sid, turn_id="t-res", user_message="[AskMe Work Item]\nevent_id: e3\nkind: RESULT\n")
    assert h["pre_tool_call"](tool_name="mcp__askme__askme_commit_result", args={}, session_id=sid, turn_id="t-res") is None
    assert h["pre_tool_call"](tool_name="mcp__askme__askme_commit_analysis", args={}, session_id=sid, turn_id="t-res")["action"] == "block"
    # non-envelope turn in same locked session cannot commit either
    assert h["pre_tool_call"](tool_name="mcp__askme__askme_commit_analysis", args={}, session_id=sid, turn_id="t-free")["action"] == "block"


def test_parallel_dispatch_spawns_cli_workers_for_remaining_items(tmp_path, monkeypatch):
    mod = _load_plugin()
    ctx = FakeCtx(tmp_path)
    calls = []
    spawned = []

    def fake_request(method, url, payload=None, token=None):
        calls.append((method, url, payload))
        if "/outbox" in url:
            return {"items": [
                {"work_item_id": "wi_a", "event_id": "ev_a",
                 "work_item": {"id": "wi_a", "kind": "ANALYSIS", "workspace_id": "ws_1", "task_id": "tsk_1"}},
                {"work_item_id": "wi_open", "event_id": "ev_o",
                 "work_item": {"id": "wi_open", "kind": "OPENING", "workspace_id": "ws_1", "task_id": "tsk_1"}},
                {"work_item_id": "wi_c", "event_id": "ev_c",
                 "work_item": {"id": "wi_c", "kind": "ANALYSIS", "workspace_id": "ws_1", "task_id": "tsk_1"}},
            ]}
        return {}

    def fake_spawn(ctx_, binding_, item_, base_, token_, request_, *, owner_session_id=""):
        spawned.append((item_["work_item_id"], owner_session_id, request_))
        return True

    monkeypatch.setattr(mod, "_agent_token", lambda ctx: "tok")
    monkeypatch.setattr(mod, "_base_url", lambda ctx: "http://127.0.0.1:18741")
    monkeypatch.setattr(mod, "_hermes_executable", lambda: Path("/fake/hermes"))
    monkeypatch.setattr(mod, "_bindings", lambda ctx: [{
        "binding_id": "b1", "binding_epoch": 1, "workspace_id": "ws_1",
        "session_key": "sk_test", "session_id": "sid_main",
    }])
    monkeypatch.setattr(mod, "_request_json", fake_request)
    monkeypatch.setattr(mod, "_spawn_cli_worker", fake_spawn)
    monkeypatch.setattr(mod, "_CLI_WORKERS", [])
    launched = mod._dispatch_parallel_batch(ctx, "sid_main")
    # MAX_WORKERS=3 with one slot reserved for the main conversation => 2 CLI workers.
    assert launched == 2
    assert spawned == [("wi_a", "sid_main", fake_request), ("wi_open", "sid_main", fake_request)]
    assert any("/outbox" in u for _, u, _ in calls)


def test_spawn_cli_worker_runs_hermes_with_worker_marker(tmp_path, monkeypatch):
    mod = _load_plugin()
    ctx = FakeCtx(tmp_path)
    log = []

    class Proc:
        def poll(self):
            return None

    def fake_popen(cmd, **kwargs):
        log.append((cmd, kwargs))
        return Proc()

    monkeypatch.setattr(mod, "_hermes_executable", lambda: Path("C:/fake/hermes.exe"))
    monkeypatch.setattr(mod, "_askme_home", lambda ctx: tmp_path / "askme")
    monkeypatch.setattr(mod, "_profile_home_path", lambda ctx: tmp_path)
    monkeypatch.setattr(mod, "_profile_name", lambda ctx: "demo")
    monkeypatch.setattr(mod.subprocess, "Popen", fake_popen)
    requests = []

    def fake_request(method, url, payload=None, token=None, timeout=None):
        requests.append((method, url, payload))
        if url.endswith("/claim"):
            return {"claim_token": "ct", "work_item": {"id": "wi_a", "kind": "ANALYSIS", "workspace_id": "ws_1", "task_id": "tsk_1"}}
        return {}

    monkeypatch.setattr(mod, "_CLI_WORKERS", [])
    ok = mod._spawn_cli_worker(
        ctx,
        {"binding_id": "b1", "binding_epoch": 1, "workspace_id": "ws_1", "profile_name": "demo"},
        {"work_item_id": "wi_a", "event_id": "ev_a", "work_item": {"id": "wi_a", "kind": "ANALYSIS", "workspace_id": "ws_1", "task_id": "tsk_1"}},
        "http://127.0.0.1:18741", "tok", fake_request, owner_session_id="sid_main",
    )
    assert ok is True and len(log) == 1
    cmd, kwargs = log[0]
    assert cmd[0].endswith("hermes.exe") and "-z" in cmd
    prompt = cmd[-1]
    assert "worker_marker: ASKME_CLI_WORKER" in prompt and "tool_search" in prompt
    assert kwargs["env"]["ASKME_CLI_WORKER"] == "1"
    assert mod._CLI_WORKERS and mod._CLI_WORKERS[0]["owner_session_id"] == "sid_main"
    assert sum(1 for _, u, _ in requests if u.endswith("/delivered")) == 1

def test_parallel_worker_subagent_is_read_only_and_cannot_escape(tmp_path, monkeypatch):
    mod = _load_plugin()
    ctx = FakeCtx(tmp_path)
    # Worker marker is learned from the child's first pre_llm message.
    mod._guard_pre_llm_call(
        ctx, session_id="child-sid", turn_id="t1",
        user_message="[askme work item]\nworker_marker: ASKME_PARALLEL_WORKER\nwork on analysis",
        model="", platform="",
    )
    assert "child-sid" in mod._ASKME_WORKER_SESSIONS
    blocked = mod._guard_pre_tool_call(ctx, tool_name="terminal", args={}, session_id="child-sid", turn_id="t1")
    assert blocked and blocked.get("action") == "block"
    blocked_write = mod._guard_pre_tool_call(ctx, tool_name="write_file", args={}, session_id="child-sid", turn_id="t1")
    assert blocked_write and blocked_write.get("action") == "block"
    # A dangerous AskMe tool is not part of the worker allowlist.
    blocked_launch = mod._guard_pre_tool_call(
        ctx, tool_name="tool_call", args={"name": "mcp__askme__askme_get_panel_launch"},
        session_id="child-sid", turn_id="t1",
    )
    assert blocked_launch and blocked_launch.get("action") == "block"
    assert mod._guard_pre_tool_call(
        ctx, tool_name="tool_call", args={"name": "mcp__askme__askme_commit_analysis"},
        session_id="child-sid", turn_id="t1",
    ) is None
    assert mod._guard_pre_tool_call(
        ctx, tool_name="read_file", args={"path": "x"}, session_id="child-sid", turn_id="t1",
    ) is None


def test_worker_contextvar_blocks_even_without_session_marker(tmp_path):
    mod = _load_plugin()
    ctx = FakeCtx(tmp_path)
    token = mod._ASKME_WORKER_CONTEXT.set("wi_test")
    try:
        blocked = mod._guard_pre_tool_call(ctx, tool_name="terminal", args={}, session_id="fresh-child", turn_id="t1")
        assert blocked and blocked.get("action") == "block"
        assert mod._guard_pre_tool_call(
            ctx, tool_name="mcp__askme__askme_get_turn_context", args={}, session_id="fresh-child", turn_id="t1",
        ) is None
    finally:
        mod._ASKME_WORKER_CONTEXT.reset(token)


def test_plugin_state_is_shared_across_ctx_state_data_dirs(plugin_env):
    """Prevents the poller/pre_llm ctx.state.data_dir split bug (bindings and turn_marks)."""
    mod, ctx, tmp_path = plugin_env
    ctx_poller = FakeCtx(tmp_path)
    ctx_poller.state.data_dir = tmp_path / "hermes" / "plugin-data" / "askme-host"
    ctx_hook = FakeCtx(tmp_path)
    ctx_hook.state.data_dir = tmp_path / "hermes" / "profiles" / "demo" / "plugin-data" / "askme-host"
    mod._state_set(ctx_poller, "bindings", [{"binding_id": "bind_shared", "session_key": "sk", "session_id": "sid"}])
    assert mod._bindings(ctx_hook)[0]["binding_id"] == "bind_shared"
    mod._mark_turn(ctx_hook, "sid", "turn-1", source="envelope", work_kind="ANALYSIS")
    mark = mod._turn_marks(ctx_poller).get("sid")
    assert mark and mark["work_kind"] == "ANALYSIS" and mark["turn_id"] == "turn-1"
    mod._clear_turn(ctx_poller, "sid", "turn-1")
    assert mod._turn_marks(ctx_hook).get("sid") is None


def test_strategy_recommendation_handler_uses_llm_and_completes():
    mod = _load_plugin()
    calls = []

    class FakeResult:
        parsed = {"strategy_id": "prereq_backward", "reason": "论文概念前置依赖强"}

    class FakeLLM:
        def complete_structured(self, **kwargs):
            calls.append(("llm", kwargs))
            return FakeResult()

    class FakeCtx:
        llm = FakeLLM()

    def fake_request(method, url, payload=None, token=None):
        calls.append(("http", method, url, payload))
        if method == "GET" and "strategy-recommendations" in url:
            return {"items": [{
                "task_id": "task_demo", "question": "为什么样本方差要除以 n-1？",
                "description": "", "task_mode": "coach", "material_excerpt": "sample material excerpt...",
                "apply": True,
                "strategies": [
                    {"id": "adaptive", "name": "自适应追问", "tagline": "默认", "best_for": ["一般"]},
                    {"id": "prereq_backward", "name": "先修倒推", "tagline": "拆先修", "best_for": ["论文公式"]},
                ],
            }]}
        return {"ok": True}

    mod._handle_strategy_recommendations(FakeCtx(), fake_request, "http://127.0.0.1:18741", "tok", "bind_1")
    assert any(c[0] == "llm" for c in calls), "LLM should be called"
    assert any(c[1] == "POST" and c[2].endswith("/internal/host/strategy-recommendations/task_demo/complete")
               and c[3]["strategy_id"] == "prereq_backward" for c in calls if c[0] == "http")
    prompt = [c[1]["input"][0]["text"] for c in calls if c[0] == "llm"][0]
    assert "为什么样本方差" in prompt and "prereq_backward" in prompt and "不要默认选 adaptive" in prompt


def test_strategy_recommendation_handler_rejects_unknown_id():
    mod = _load_plugin()
    calls = []

    class FakeResult:
        parsed = {"strategy_id": "not-a-mode", "reason": "bad"}

    class FakeLLM:
        def complete_structured(self, **kwargs):
            return FakeResult()

    class FakeCtx:
        llm = FakeLLM()

    def fake_request(method, url, payload=None, token=None):
        calls.append((method, url, payload))
        if method == "GET":
            return {"items": [{
                "task_id": "task_demo", "question": "Q", "strategies": [{"id": "adaptive", "name": "自适应"}],
            }]}
        return {"ok": True}

    mod._handle_strategy_recommendations(FakeCtx(), fake_request, "http://127.0.0.1:18741", "tok", "bind_1")
    posts = [c for c in calls if c[0] == "POST"]
    assert posts and "error" in (posts[0][2] or {})
