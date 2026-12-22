"""P2-02A WP-2A-4: Unified Interaction integration tests.

Uses the real AskMe daemon, real Panel HTTP API, and the MCP SDK stdio Host simulator.
The Host simulator is NOT a real Hermes/LLM test; it validates the MCP protocol and shared
persistence across surfaces.
"""

from __future__ import annotations

import asyncio
import http.cookiejar
import json
import os
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from askme.application.lifecycle import ensure_daemon, health, stop_daemon
from askme.config import PROJECT_ROOT, load_config

RAW_PANEL = "我主要管理读书笔记和项目复盘，也想把技术资料关联起来。"
RAW_HOST = "我预算三千元，希望系统尽量低维护。"
PANEL_VERBATIM = "读书笔记和项目复盘"
HOST_VERBATIM = "预算三千元"


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _activate_test_panel_mode(cfg) -> None:
    """These scenario tests simulate an active /askme host session."""
    token = (cfg.runtime_dir / "agent.token").read_text(encoding="utf-8").strip()
    req = urllib.request.Request(
        f"http://127.0.0.1:{cfg.port}/internal/panel-mode/activate",
        data=json.dumps({"label": "e2e", "ttl_seconds": 3600}).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
    )
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200


@asynccontextmanager
async def _daemon_home(tmp_path: Path):
    home = tmp_path / "home"
    home.mkdir()
    port = _free_port()
    (home / "config.toml").write_text(f"[server]\nport = {port}\n", encoding="utf-8")
    cfg = load_config(env={"ASKME_HOME": str(home)})
    old_keep = os.environ.get("ASKME_DISABLE_PANEL_AUTOSHUTDOWN")
    os.environ["ASKME_DISABLE_PANEL_AUTOSHUTDOWN"] = "1"
    try:
        ensure_daemon(cfg)
    finally:
        if old_keep is None:
            os.environ.pop("ASKME_DISABLE_PANEL_AUTOSHUTDOWN", None)
        else:
            os.environ["ASKME_DISABLE_PANEL_AUTOSHUTDOWN"] = old_keep
    try:
        yield home, cfg
    finally:
        stop_daemon(cfg)
        assert health(cfg) is None


def _mcp_params(home: Path) -> StdioServerParameters:
    env = dict(os.environ)
    env["ASKME_HOME"] = str(home)
    env["PYTHONUTF8"] = "1"
    return StdioServerParameters(
        command=sys.executable, args=["-m", "askme.cli", "mcp-stdio"],
        env=env, cwd=str(PROJECT_ROOT),
    )


@asynccontextmanager
async def _host(home: Path):
    async with stdio_client(_mcp_params(home)) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


def _envelope(result):
    return json.loads(result.content[0].text)


async def _mcp(session: ClientSession, tool: str, args: dict, *, expect_ok: bool = True):
    result = await session.call_tool(tool, args)
    env = _envelope(result)
    if expect_ok:
        assert result.is_error is False and env.get("ok") is True, env
    else:
        assert result.is_error is True and env.get("ok") is False, env
    return env


class _PanelClient:
    def __init__(self, home: Path, port: int):
        self.home = Path(home)
        self.base = f"http://127.0.0.1:{port}"
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )
        code = self._pairing_code(home)
        status, paired = self.request("POST", "/api/v1/auth/pair", {"code": code}, csrf=False)
        assert status == 200, paired
        self.csrf = paired["csrf_token"]

    @staticmethod
    def _pairing_code(home: Path) -> str:
        env = dict(os.environ)
        env["ASKME_HOME"] = str(home)
        proc = subprocess.run(
            [sys.executable, "-m", "askme.cli", "--home", str(home), "pair", "--ttl", "300"],
            cwd=str(PROJECT_ROOT), env=env, capture_output=True, text=True, check=True,
        )
        return json.loads(proc.stdout)["pairing_code"]

    def _panel_mode_call(self, method: str, path: str, payload: dict):
        token = (self.home / "runtime" / "agent.token").read_text(encoding="utf-8").strip()
        req = urllib.request.Request(
            self.base + path, data=json.dumps(payload).encode("utf-8"), method=method,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        )
        with urllib.request.urlopen(req) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def request(self, method: str, path: str, body=None, *, csrf: bool = True):
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method=method)
        if body is not None:
            req.add_header("Content-Type", "application/json")
        if csrf and self.csrf:
            req.add_header("X-AskMe-CSRF", self.csrf)
        panel_write = method.upper() not in ("GET", "HEAD") and path.startswith("/api/v1/panel/")
        lease_id = None
        if panel_write:
            lease_id = self._panel_mode_call("POST", "/internal/panel-mode/activate", {"ttl_seconds": 60})["mode_id"]
        try:
            try:
                with self.opener.open(req) as resp:
                    status = resp.status
                    raw = resp.read()
            except urllib.error.HTTPError as exc:
                status = exc.code
                raw = exc.read()
        finally:
            if lease_id:
                self._panel_mode_call("POST", "/internal/panel-mode/deactivate", {"mode_id": lease_id, "keep_alive": True})
        parsed = {}
        if raw:
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except Exception:
                parsed = {}
        return status, parsed

    def refresh_csrf(self):
        status, data = self.request("GET", "/api/v1/session", csrf=False)
        assert status == 200, data
        self.csrf = data["csrf_token"]

    def graph(self, task_id: str) -> dict:
        status, data = self.request("GET", f"/api/v1/panel/tasks/{task_id}/graph", csrf=False)
        assert status == 200, data
        return data

    def detail(self, task_id: str) -> dict:
        status, data = self.request("GET", f"/api/v1/panel/tasks/{task_id}", csrf=False)
        assert status == 200, data
        return data

    def context(self, task_id: str) -> dict:
        status, data = self.request("GET", f"/api/v1/panel/tasks/{task_id}/context", csrf=False)
        assert status == 200, data
        return data

    def answer(self, task_id: str, body: dict):
        return self.request("POST", f"/api/v1/panel/tasks/{task_id}/answers", body)

    def select(self, task_id: str, body: dict):
        return self.request("POST", f"/api/v1/panel/tasks/{task_id}/select", body)


async def _create_active_task(host: ClientSession, tag: str, *, options=None):
    created = await _mcp(host, "askme_create_task", {
        "schema_version": "1.0", "idempotency_key": f"e2e-create-{tag}-001",
        "expected_revision": 0, "head_question": f"统一交互测试任务 {tag}",
        "workspace_name": "统一交互集成测试", "opening_mode": "opening_set",
    })
    w, t, rev = created["workspace_id"], created["task_id"], created["new_revision"]
    candidates = [
        {
            "candidate_id": "c1", "text": "这个系统主要管理什么？", "angle_tag": "范围",
            "why_asked": {"purpose": "确定范围", "wanted_info": "管理对象", "helps_with": "决定后续问题"},
            **({"options": list(options)} if options else {}), "source_refs": [],
        },
        {
            "candidate_id": "c2", "text": "你希望如何回顾这些内容？", "angle_tag": "使用场景",
            "why_asked": {"purpose": "了解回顾场景", "wanted_info": "回顾方式", "helps_with": "设计入口"},
            "source_refs": [],
        },
    ]
    init = await _mcp(host, "askme_commit_initial_candidates", {
        "schema_version": "1.0", "idempotency_key": f"e2e-init-{tag}-001",
        "expected_revision": rev, "workspace_id": w, "task_id": t,
        "candidates": {
            "schema_version": "1.1", "task_id": t, "based_on_task_revision": rev,
            "candidates": candidates,
        },
    })
    cset = init["result"]["candidate_set"]["candidate_set_id"]
    cid = init["result"]["candidate_set"]["candidates"][0]["candidate_id"]
    sel = await _mcp(host, "askme_select_candidates", {
        "schema_version": "1.0", "idempotency_key": f"e2e-select-{tag}-001",
        "expected_revision": init["new_revision"], "workspace_id": w, "task_id": t,
        "candidate_set_id": cset, "candidate_ids": [cid],
    })
    return {
        "w": w, "t": t, "qid": sel["result"]["active_question_id"],
        "rev": sel["new_revision"], "cset": cset, "cid": cid,
    }


def _delta(task: dict, answer_id: str, rev: int, tag: str, *, verbatim: str) -> dict:
    return {
        "schema_version": "1.1", "op_id": f"op-unified-{tag}",
        "task_id": task["t"], "answer_id": answer_id, "based_on_task_revision": rev,
        "answer_feedback": {
            "summary": "用户说明了主要知识类型与关联目标，分析继续推进。",
            "heard_points": ["用户已有明确的知识管理对象", "用户希望建立关联"],
            "next_step_summary": "继续确认关联方式与使用场景。",
        },
        "info_node_proposals": [
            {
                "proposal_id": "p_verbatim", "kind": "CONSTRAINT", "content": verbatim,
                "source_refs": [f"answer:{answer_id}"], "sensitivity": "NORMAL",
                "verification": "UNVERIFIED", "task_activation_proposal": "ACTIVATE",
                "applicable_scope": "统一交互测试", "volatility": "STABLE",
            },
            {
                "proposal_id": "p_infer", "kind": "BELIEF",
                "content": "用户希望不同类型的知识可以相互关联。",
                "source_refs": [f"answer:{answer_id}"], "sensitivity": "NORMAL",
                "verification": "UNVERIFIED", "task_activation_proposal": "ACTIVATE",
            },
            {
                "proposal_id": "summary-1", "kind": "DERIVED_SUMMARY",
                "content": "用户记录多类知识并希望系统帮助关联回顾。",
                "source_refs": [f"answer:{answer_id}"], "sensitivity": "NORMAL",
                "task_activation_proposal": "ACTIVATE",
            },
        ],
        "relations": [], "premise_checks": [], "conflict_proposals": [],
        "coverage_update": {
            "touched_areas": ["知识类型", "关联目标"],
            "open_questions": ["关联方式尚未明确"],
        },
        "candidate_set": {"generation_mode": "brainstorm", "candidates": [
            {
                "candidate_id": f"n1_{tag}", "text": "你最希望自动建立哪类关联？",
                "angle_tag": "关联方式",
                "why_asked": {"purpose": "明确关联规则", "wanted_info": "关联类型",
                              "helps_with": "决定后续建模"},
                "options": ["选项一", "选项二"], "source_refs": [f"answer:{answer_id}"], "recommended_order": 0,
            },
            {
                "candidate_id": f"n2_{tag}", "text": "回顾知识时你通常带着什么任务？",
                "angle_tag": "使用场景",
                "why_asked": {"purpose": "了解真实场景", "wanted_info": "任务与触发时机",
                              "helps_with": "设计入口"},
                "options": ["选项一", "选项二"], "source_refs": [f"answer:{answer_id}"], "recommended_order": 1,
            },
            {
                "candidate_id": f"n3_{tag}", "text": "哪些内容涉及隐私，不能自动整理？",
                "angle_tag": "隐私边界",
                "why_asked": {"purpose": "识别隐私边界", "wanted_info": "敏感资料类型",
                              "helps_with": "确定过滤规则"},
                "options": ["选项一", "选项二"], "source_refs": [f"answer:{answer_id}"], "recommended_order": 2,
            },
        ]},
        "evidence_refs": [],
    }


def _node_counts(graph: dict) -> dict:
    counts: dict[str, int] = {}
    for n in graph["nodes"]:
        counts[n["type"]] = counts.get(n["type"], 0) + 1
    return counts


@pytest.mark.asyncio
async def test_sc01_sc02_sc03_sc06_sc09_sc11_panel_to_host_panel(tmp_path):
    async with _daemon_home(tmp_path) as (home, cfg):
        # Setup via Host, then close Host session (Host offline).
        async with _host(home) as setup_host:
            task = await _create_active_task(setup_host, "main")
        panel = _PanelClient(home, cfg.port)

        # SC-01 Panel direct answer; SC-11 PANEL_USER + privacy.
        answer_body = {
            "schema_version": "1.0", "idempotency_key": "panel-unified-main-0001",
            "expected_revision": task["rev"], "question_id": task["qid"],
            "exit_kind": "FREE", "raw_text": RAW_PANEL,
        }
        status, env = panel.answer(task["t"], answer_body)
        assert status == 200 and env["ok"] is True, env
        assert env["replayed"] is False and env["new_revision"] == task["rev"] + 1
        assert env["result"]["answer"]["origin_type"] == "PANEL_USER"
        assert env["result"]["analysis"]["status"] == "ANALYSIS_PENDING"
        assert RAW_PANEL not in json.dumps(env, ensure_ascii=False)
        answer_id = env["result"]["answer"]["answer_id"]
        analysis_id = env["result"]["analysis"]["analysis_id"]

        # SC-02 Panel waiting with Host offline; no fake analysis.
        detail = panel.detail(task["t"])
        assert detail["turn"]["state"] == "ANALYSIS_PENDING"
        assert detail["task"]["pending_analysis"]["analysis_id"] == analysis_id
        assert detail["task"]["pending_analysis"]["status"] == "ANALYSIS_PENDING"
        graph = panel.graph(task["t"])
        counts = _node_counts(graph)
        assert counts.get("Answer") == 1 and counts.get("Analysis") == 1
        assert counts.get("InfoNode", 0) == 0 and counts.get("CandidateSet") == 1
        assert RAW_PANEL not in json.dumps(graph, ensure_ascii=False)
        assert RAW_PANEL not in json.dumps(detail, ensure_ascii=False)
        assert RAW_PANEL not in json.dumps(panel.context(task["t"]), ensure_ascii=False)
        await asyncio.sleep(0.3)
        assert panel.graph(task["t"])["task"]["revision"] == task["rev"] + 1

        # SC-06 Panel duplicate idempotency: one Answer, one Analysis, one revision bump.
        status2, replay = panel.answer(task["t"], answer_body)
        assert status2 == 200 and replay["replayed"] is True
        assert replay["result"] == env["result"]
        assert panel.graph(task["t"])["task"]["revision"] == task["rev"] + 1
        assert _node_counts(panel.graph(task["t"])).get("Answer") == 1

        # SC-09/SC-03 Host comes online later, pulls specified task, analyzes pending answer.
        async with _host(home) as host:
            got = await _mcp(host, "askme_get_task", {
                "schema_version": "1.0", "workspace_id": task["w"], "task_id": task["t"],
            })
            assert got["result"]["task"]["task_id"] == task["t"]
            assert got["result"]["turn"]["state"] == "ANALYSIS_PENDING"
            ctx = await _mcp(host, "askme_get_turn_context", {
                "schema_version": "1.0", "workspace_id": task["w"], "task_id": task["t"],
            })
            pending = ctx["result"]["turn"]["pending_analysis"]
            assert pending["analysis_id"] == analysis_id and pending["answer_id"] == answer_id
            assert pending["origin_type"] == "PANEL_USER"
            assert pending["raw_text"] == RAW_PANEL  # Host context is allowed; Panel views are not.
            assert ctx["result"]["task_revision"] == task["rev"] + 1

            commit_args = {
                "schema_version": "1.0", "idempotency_key": "host-unified-commit-0001",
                "expected_revision": task["rev"] + 1, "workspace_id": task["w"],
                "task_id": task["t"],
                "delta": _delta(task, answer_id, task["rev"] + 1, "main", verbatim=PANEL_VERBATIM),
            }
            committed = await _mcp(host, "askme_commit_analysis", commit_args)
            assert committed["new_revision"] == task["rev"] + 2
            assert committed["result"]["analysis"]["status"] == "ANALYSIS_COMMITTED"
            assert committed["result"]["turn"]["state"] == "READY_FOR_SELECTION"
            created_nodes = committed["result"]["created"]["info_nodes"]
            by_form = {n["content_form"]: n for n in created_nodes}
            assert by_form["VERBATIM_QUOTE"]["origin_type"] == "PANEL_USER"
            assert by_form["VERBATIM_QUOTE"]["activation_state"] == "ACTIVE"
            assert by_form["INFERENCE"]["origin_type"] == "AGENT_INFERENCE"
            assert by_form["INFERENCE"]["activation_state"] == "PENDING_CONFIRMATION"
            # Duplicate MCP commit with same key is replay, no extra nodes/revision.
            replay_commit = await _mcp(host, "askme_commit_analysis", commit_args)
            assert replay_commit["replayed"] is True
            assert replay_commit["result"] == committed["result"]

        # SC-03 Panel sees same task's new graph via HTTP after Host commit.
        detail2 = panel.detail(task["t"])
        assert detail2["task"]["task_id"] == task["t"]
        assert detail2["task"]["revision"] == task["rev"] + 2
        assert detail2["turn"]["state"] == "READY_FOR_SELECTION"
        graph2 = panel.graph(task["t"])
        counts2 = _node_counts(graph2)
        assert counts2.get("Answer") == 1 and counts2.get("Analysis") == 1
        assert counts2.get("InfoNode") == 3
        assert counts2.get("CandidateSet") == 2
        assert counts2.get("QuestionCandidate") == 2 + 3  # initial 2 + next round 3
        assert RAW_PANEL not in json.dumps(graph2, ensure_ascii=False)
        assert RAW_PANEL not in json.dumps(panel.context(task["t"]), ensure_ascii=False)


@pytest.mark.asyncio
async def test_sc04_sc05_sc10_sc11_host_to_panel_discussion_and_nonfree(tmp_path):
    async with _daemon_home(tmp_path) as (home, cfg):
        async with _host(home) as host:
            task_a = await _create_active_task(host, "hostA", options=["低预算", "高预算"])
            task_b = await _create_active_task(host, "hostB")
            panel = _PanelClient(home, cfg.port)
            panel_b_before = panel.graph(task_b["t"])

            # SC-05 discussion only: Host reads context but does not submit an Answer.
            ctx = await _mcp(host, "askme_get_turn_context", {
                "schema_version": "1.0", "workspace_id": task_a["w"], "task_id": task_a["t"],
            })
            assert ctx["result"]["turn"]["state"] == "QUESTION_ACTIVE"
            assert panel.detail(task_a["t"])["task"]["revision"] == task_a["rev"]
            assert _node_counts(panel.graph(task_a["t"])).get("Answer", 0) == 0

            # SC-04 Host formally submits Answer -> Panel sees same task/revision; origin HOST_REPORTED_USER_INPUT.
            sub = await _mcp(host, "askme_submit_answer", {
                "schema_version": "1.0", "idempotency_key": "host-answer-a-0001",
                "expected_revision": task_a["rev"], "workspace_id": task_a["w"],
                "task_id": task_a["t"], "question_id": task_a["qid"],
                "exit_kind": "FREE", "raw_text": RAW_HOST,
            })
            assert sub["new_revision"] == task_a["rev"] + 1
            assert sub["result"]["answer"]["origin_type"] == "HOST_REPORTED_USER_INPUT"
            answer_a = sub["result"]["answer"]["answer_id"]
            assert panel.detail(task_a["t"])["task"]["revision"] == task_a["rev"] + 1
            assert panel.detail(task_a["t"])["turn"]["state"] == "ANALYSIS_PENDING"
            graph_a = panel.graph(task_a["t"])
            assert _node_counts(graph_a).get("Answer") == 1
            assert RAW_HOST not in json.dumps(graph_a, ensure_ascii=False)
            assert RAW_HOST not in json.dumps(panel.detail(task_a["t"]), ensure_ascii=False)

            # SC-10 Task B isolated from Task A Host operation.
            panel_b_mid = panel.graph(task_b["t"])
            assert panel_b_mid["task"]["revision"] == task_b["rev"]
            assert panel_b_mid["nodes"] == panel_b_before["nodes"]

            # Host analyses Task A -> Panel sees Analysis/InfoNode/CandidateSet; provenance preserved.
            committed = await _mcp(host, "askme_commit_analysis", {
                "schema_version": "1.0", "idempotency_key": "host-commit-a-0001",
                "expected_revision": task_a["rev"] + 1, "workspace_id": task_a["w"],
                "task_id": task_a["t"],
                "delta": _delta(task_a, answer_a, task_a["rev"] + 1, "hostA", verbatim=HOST_VERBATIM),
            })
            graph_a2 = panel.graph(task_a["t"])
            assert graph_a2["task"]["revision"] == task_a["rev"] + 2
            counts_a = _node_counts(graph_a2)
            assert counts_a.get("InfoNode") == 3 and counts_a.get("CandidateSet") == 2
            by_form = {n["content_form"]: n for n in committed["result"]["created"]["info_nodes"]}
            assert by_form["VERBATIM_QUOTE"]["origin_type"] == "HOST_REPORTED_USER_INPUT"
            assert RAW_HOST not in json.dumps(graph_a2, ensure_ascii=False)

            # SC-10 still isolated after Task A analysis.
            panel_b_after = panel.graph(task_b["t"])
            assert panel_b_after["task"]["revision"] == task_b["rev"]
            assert panel_b_after["nodes"] == panel_b_before["nodes"]

            # MCP non-FREE omitted raw_text regression: CHOICE and SKIP normalize to "".
            task_choice = await _create_active_task(host, "choice", options=["低预算", "高预算"])
            choice = await _mcp(host, "askme_submit_answer", {
                "schema_version": "1.0", "idempotency_key": "host-choice-0001",
                "expected_revision": task_choice["rev"], "workspace_id": task_choice["w"],
                "task_id": task_choice["t"], "question_id": task_choice["qid"],
                "exit_kind": "CHOICE", "selected_option_index": 1,
            })
            assert choice["result"]["answer"]["exit_kind"] == "CHOICE"
            assert choice["result"]["answer"]["origin_type"] == "HOST_REPORTED_USER_INPUT"
            ctx_choice = await _mcp(host, "askme_get_turn_context", {
                "schema_version": "1.0", "workspace_id": task_choice["w"], "task_id": task_choice["t"],
            })
            assert ctx_choice["result"]["turn"]["pending_analysis"]["raw_text"] == "高预算"

            task_skip = await _create_active_task(host, "skip")
            skip = await _mcp(host, "askme_submit_answer", {
                "schema_version": "1.0", "idempotency_key": "host-skip-0001",
                "expected_revision": task_skip["rev"], "workspace_id": task_skip["w"],
                "task_id": task_skip["t"], "question_id": task_skip["qid"],
                "exit_kind": "SKIP",
            })
            assert skip["result"]["answer"]["exit_kind"] == "SKIP"
            ctx_skip = await _mcp(host, "askme_get_turn_context", {
                "schema_version": "1.0", "workspace_id": task_skip["w"], "task_id": task_skip["t"],
            })
            assert ctx_skip["result"]["turn"]["pending_analysis"]["raw_text"] == ""


def test_sc05_skill_protocol_documents_unified_interaction():
    text = (PROJECT_ROOT / "skills" / "askme" / "SKILL.md").read_text(encoding="utf-8")
    required = [
        "One Task, One Graph, Multiple Interaction Surfaces",
        "当前 Task 优先",
        "禁止普通对话中的 Host 自发处理其他 Task 的 pending analysis",
        "不得把 Host 中每一条自然语言消息自动转成 Answer",
        "请把这作为我对当前问题的正式回答",
        "Panel 直接回答",
        "PANEL_USER",
        "HOST_REPORTED_USER_INPUT",
        "STALE_REVISION",
        "不要为继续讨论而创建新的 Task / 影子任务",
        "不新增 Lease/Claim/调度器",
    ]
    for needle in required:
        assert needle in text, f"missing Skill rule: {needle}"


@pytest.mark.asyncio
async def test_sc07_concurrency_and_sc08_error_recovery(tmp_path):
    async with _daemon_home(tmp_path) as (home, cfg):
        async with _host(home) as host_a:
            task_race = await _create_active_task(host_a, "race")
            task_recover = await _create_active_task(host_a, "recover")
            panel = _PanelClient(home, cfg.port)

            # Panel answer on race task.
            status, env = panel.answer(task_race["t"], {
                "schema_version": "1.0", "idempotency_key": "panel-race-0001",
                "expected_revision": task_race["rev"], "question_id": task_race["qid"],
                "exit_kind": "FREE", "raw_text": RAW_PANEL,
            })
            assert status == 200 and env["ok"] is True
            answer_race = env["result"]["answer"]["answer_id"]
            rev_race = task_race["rev"] + 1

            # SC-07 two Hosts process the same analysis concurrently; exactly one commits.
            async with _host(home) as host_b:
                ctx_a = await _mcp(host_a, "askme_get_turn_context", {
                    "schema_version": "1.0", "workspace_id": task_race["w"], "task_id": task_race["t"],
                })
                ctx_b = await _mcp(host_b, "askme_get_turn_context", {
                    "schema_version": "1.0", "workspace_id": task_race["w"], "task_id": task_race["t"],
                })
                assert ctx_a["result"]["task_revision"] == rev_race
                assert ctx_b["result"]["task_revision"] == rev_race
                assert ctx_a["result"]["turn"]["pending_analysis"]["analysis_id"] == ctx_b["result"]["turn"]["pending_analysis"]["analysis_id"]

                args_a = {
                    "schema_version": "1.0", "idempotency_key": "race-commit-a-0001",
                    "expected_revision": rev_race, "workspace_id": task_race["w"],
                    "task_id": task_race["t"],
                    "delta": _delta(task_race, answer_race, rev_race, "raceA", verbatim=PANEL_VERBATIM),
                }
                args_b = {
                    "schema_version": "1.0", "idempotency_key": "race-commit-b-0001",
                    "expected_revision": rev_race, "workspace_id": task_race["w"],
                    "task_id": task_race["t"],
                    "delta": _delta(task_race, answer_race, rev_race, "raceB", verbatim=PANEL_VERBATIM),
                }
                res_a, res_b = await asyncio.gather(
                    host_a.call_tool("askme_commit_analysis", args_a),
                    host_b.call_tool("askme_commit_analysis", args_b),
                )
                env_a, env_b = _envelope(res_a), _envelope(res_b)
                winners = [e for e in (env_a, env_b) if e.get("ok") is True]
                losers = [e for e in (env_a, env_b) if e.get("ok") is False]
                assert len(winners) == 1 and len(losers) == 1, (env_a, env_b)
                assert winners[0]["result"]["analysis"]["status"] == "ANALYSIS_COMMITTED"
                assert losers[0]["error"]["code"] in (
                    "STALE_REVISION", "INVALID_STATE_TRANSITION", "ANALYSIS_DOMAIN_INVALID", "ANALYSIS_PENDING",
                ), losers[0]

            graph_race = panel.graph(task_race["t"])
            counts_race = _node_counts(graph_race)
            assert graph_race["task"]["revision"] == rev_race + 1
            assert counts_race.get("Analysis") == 1
            assert counts_race.get("InfoNode") == 3
            assert counts_race.get("CandidateSet") == 2
            assert counts_race.get("QuestionCandidate") == 2 + 3
            assert counts_race.get("Answer") == 1
            assert RAW_PANEL not in json.dumps(graph_race, ensure_ascii=False)

            # SC-08 error recovery on a second task: STALE -> INVALID -> corrected retry success.
            status, env_r = panel.answer(task_recover["t"], {
                "schema_version": "1.0", "idempotency_key": "panel-recover-0001",
                "expected_revision": task_recover["rev"], "question_id": task_recover["qid"],
                "exit_kind": "FREE", "raw_text": RAW_PANEL,
            })
            assert status == 200 and env_r["ok"] is True
            answer_recover = env_r["result"]["answer"]["answer_id"]
            rev_recover = task_recover["rev"] + 1

            # 1) stale expected revision
            stale = await _mcp(host_a, "askme_commit_analysis", {
                "schema_version": "1.0", "idempotency_key": "recover-stale-0001",
                "expected_revision": rev_recover - 1, "workspace_id": task_recover["w"],
                "task_id": task_recover["t"],
                "delta": _delta(task_recover, answer_recover, rev_recover - 1, "stale", verbatim=PANEL_VERBATIM),
            }, expect_ok=False)
            assert stale["error"]["code"] == "STALE_REVISION"
            d_stale = panel.detail(task_recover["t"])
            assert d_stale["turn"]["state"] == "ANALYSIS_STALE"
            assert d_stale["task"]["revision"] == rev_recover
            assert d_stale["task"]["pending_analysis"]["status"] == "ANALYSIS_FAILED"
            assert d_stale["task"]["pending_analysis"]["attempt_count"] == 1
            assert d_stale["task"]["pending_analysis"]["last_error"]["code"] == "STALE_REVISION"

            # 2) domain/reference-invalid delta after stale failure (revision unchanged, pending retained)
            # Use a schema-valid but unresolvable source_ref so the Service (not MCP input schema) rejects it.
            bad_delta = _delta(task_recover, answer_recover, rev_recover, "invalid", verbatim=PANEL_VERBATIM)
            for prop in bad_delta["info_node_proposals"]:
                prop["source_refs"] = ["answer:ans_" + "0" * 32]
            invalid = await _mcp(host_a, "askme_commit_analysis", {
                "schema_version": "1.0", "idempotency_key": "recover-invalid-0001",
                "expected_revision": rev_recover, "workspace_id": task_recover["w"],
                "task_id": task_recover["t"], "delta": bad_delta,
            }, expect_ok=False)
            assert invalid["error"]["code"] in (
                "REFERENCE_RESOLUTION_FAILED", "ANALYSIS_DOMAIN_INVALID", "ANALYSIS_SCHEMA_INVALID",
            ), invalid
            d_invalid = panel.detail(task_recover["t"])
            assert d_invalid["turn"]["state"] == "ANALYSIS_INVALID"
            assert d_invalid["task"]["revision"] == rev_recover
            assert d_invalid["task"]["pending_analysis"]["attempt_count"] == 2

            # 3) corrected retry succeeds with one effective result and attempt_count bumped.
            good = await _mcp(host_a, "askme_commit_analysis", {
                "schema_version": "1.0", "idempotency_key": "recover-valid-0001",
                "expected_revision": rev_recover, "workspace_id": task_recover["w"],
                "task_id": task_recover["t"],
                "delta": _delta(task_recover, answer_recover, rev_recover, "good", verbatim=PANEL_VERBATIM),
            })
            assert good["result"]["analysis"]["status"] == "ANALYSIS_COMMITTED"
            assert good["result"]["analysis"]["attempt_count"] == 3
            graph_recover = panel.graph(task_recover["t"])
            counts_recover = _node_counts(graph_recover)
            assert graph_recover["task"]["revision"] == rev_recover + 1
            assert counts_recover.get("InfoNode") == 3
            assert counts_recover.get("CandidateSet") == 2
            assert counts_recover.get("Analysis") == 1


@pytest.mark.asyncio
async def test_sc12_refresh_and_daemon_restart_recovery(tmp_path):
    async with _daemon_home(tmp_path) as (home, cfg):
        async with _host(home) as setup_host:
            task = await _create_active_task(setup_host, "restart")
        panel = _PanelClient(home, cfg.port)

        status, env = panel.answer(task["t"], {
            "schema_version": "1.0", "idempotency_key": "panel-restart-0001",
            "expected_revision": task["rev"], "question_id": task["qid"],
            "exit_kind": "FREE", "raw_text": RAW_PANEL,
        })
        assert status == 200 and env["ok"] is True
        answer_id = env["result"]["answer"]["answer_id"]
        analysis_id = env["result"]["analysis"]["analysis_id"]
        graph_before = panel.graph(task["t"])
        detail_before = panel.detail(task["t"])
        assert detail_before["task"]["revision"] == task["rev"] + 1
        assert detail_before["turn"]["state"] == "ANALYSIS_PENDING"
        node_ids_before = sorted(n["id"] for n in graph_before["nodes"])
        edge_ids_before = sorted(e["id"] for e in graph_before["edges"])

        # Stop and restart the AskMe daemon; Panel session/pending state must persist.
        assert stop_daemon(cfg) is True
        assert health(cfg) is None
        ensure_daemon(cfg)
        assert health(cfg) is not None

        # Same Panel cookie session; GET endpoints do not need CSRF.
        detail_after = panel.detail(task["t"])
        assert detail_after["task"]["task_id"] == task["t"]
        assert detail_after["task"]["revision"] == task["rev"] + 1
        assert detail_after["turn"]["state"] == "ANALYSIS_PENDING"
        assert detail_after["task"]["pending_analysis"]["analysis_id"] == analysis_id
        assert detail_after["task"]["pending_analysis"]["answer_id"] == answer_id
        graph_after = panel.graph(task["t"])
        assert sorted(n["id"] for n in graph_after["nodes"]) == node_ids_before
        assert sorted(e["id"] for e in graph_after["edges"]) == edge_ids_before
        assert RAW_PANEL not in json.dumps(graph_after, ensure_ascii=False)

        # Refresh CSRF through session endpoint (also validates session survived restart).
        panel.refresh_csrf()

        # Host reconnects after restart, pulls same pending analysis, commits.
        async with _host(home) as host:
            ctx = await _mcp(host, "askme_get_turn_context", {
                "schema_version": "1.0", "workspace_id": task["w"], "task_id": task["t"],
            })
            pending = ctx["result"]["turn"]["pending_analysis"]
            assert pending["analysis_id"] == analysis_id and pending["answer_id"] == answer_id
            assert pending["origin_type"] == "PANEL_USER"
            assert pending["raw_text"] == RAW_PANEL
            committed = await _mcp(host, "askme_commit_analysis", {
                "schema_version": "1.0", "idempotency_key": "restart-commit-0001",
                "expected_revision": task["rev"] + 1, "workspace_id": task["w"],
                "task_id": task["t"],
                "delta": _delta(task, answer_id, task["rev"] + 1, "restart", verbatim=PANEL_VERBATIM),
            })
            assert committed["new_revision"] == task["rev"] + 2

        # Panel refreshes and selects next-round candidate via Panel API.
        detail_ready = panel.detail(task["t"])
        assert detail_ready["turn"]["state"] == "READY_FOR_SELECTION"
        cset = detail_ready["candidate_set"]
        assert cset and cset["candidate_set_id"]
        candidate = next(c for c in cset["candidates"] if c["status"] == "PROPOSED")
        status, selected = panel.select(task["t"], {
            "candidate_set_id": cset["candidate_set_id"],
            "candidate_ids": [candidate["candidate_id"]],
            "expected_revision": detail_ready["task"]["revision"],
        })
        assert status == 200, selected
        detail_final = panel.detail(task["t"])
        assert detail_final["task"]["task_id"] == task["t"]
        assert detail_final["task"]["revision"] == task["rev"] + 3
        assert detail_final["turn"]["state"] == "QUESTION_ACTIVE"
        graph_final = panel.graph(task["t"])
        counts_final = _node_counts(graph_final)
        assert counts_final.get("Answer") == 1
        assert counts_final.get("Analysis") == 1
        assert counts_final.get("InfoNode") == 3
        assert counts_final.get("CandidateSet") == 2
        assert counts_final.get("QuestionCandidate") == 2 + 3
        assert counts_final.get("Question") == 2  # answered first + new active
        assert RAW_PANEL not in json.dumps(graph_final, ensure_ascii=False)
