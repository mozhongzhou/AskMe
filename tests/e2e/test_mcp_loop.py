import json
import os
import socket
import sys

import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from askme.adapters.mcp.schemas import phase1_tools
from askme.application.lifecycle import stop_daemon
from askme.config import PROJECT_ROOT, load_config


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _envelope(result):
    text = result.content[0].text
    return json.loads(text)


def _initial_doc(task_id, rev):
    return {
        "schema_version": "1.1", "task_id": task_id, "based_on_task_revision": rev,
        "candidates": [{
            "candidate_id": "c1", "text": "预算是多少？", "angle_tag": "预算",
            "why_asked": {"purpose": "确定预算", "wanted_info": "数字", "helps_with": "筛方案"},
            "source_refs": [],
        }],
    }


@pytest.mark.asyncio
async def test_mcp_stdio_phase1_vertical_loop_and_recovery(tmp_path):
    home = tmp_path / "askme-home"
    home.mkdir()
    port = _free_port()
    (home / "config.toml").write_text(f"[server]\nport = {port}\n", encoding="utf-8")
    cfg = load_config(env={"ASKME_HOME": str(home)})
    env = dict(os.environ)
    env["ASKME_HOME"] = str(home)
    env["PYTHONUTF8"] = "1"
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "askme.cli", "mcp-stdio"], env=env, cwd=str(PROJECT_ROOT),
    )
    try:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                listed = await session.list_tools()
                names = sorted(t.name for t in listed.tools)
                assert names == sorted(phase1_tools().keys())
                assert len(names) == 20

                r = await session.call_tool("askme_list_workspaces", {"schema_version": "1.0"})
                env0 = _envelope(r)
                assert r.is_error is False and env0["ok"] is True and env0["result"]["workspaces"] == []

                # self-reported source field is rejected by input schema
                bad = await session.call_tool("askme_create_task", {
                    "schema_version": "1.0", "idempotency_key": "bad-0001", "expected_revision": 0,
                    "head_question": "Q", "source": "user",
                })
                env_bad = _envelope(bad)
                assert bad.is_error is True and env_bad["ok"] is False
                assert env_bad["error"]["code"] == "SCHEMA_VIOLATION"

                create_args = {
                    "schema_version": "1.0", "idempotency_key": "create-1", "expected_revision": 0,
                    "head_question": "我想配一台 NAS", "workspace_name": "家庭",
                }
                created = await session.call_tool("askme_create_task", create_args)
                envc = _envelope(created)
                assert created.is_error is False and envc["ok"] is True
                assert envc["new_revision"] == 1
                w = envc["workspace_id"]
                t = envc["task_id"]
                assert envc["result"]["turn"]["next_expected_action"] == "commit_initial_candidates"
                # replay
                replayed = await session.call_tool("askme_create_task", create_args)
                envr = _envelope(replayed)
                assert envr["replayed"] is True and envr["notice"]["code"] == "IDEMPOTENT_REPLAY"
                assert envr["result"] == envc["result"]

                init = await session.call_tool("askme_commit_initial_candidates", {
                    "schema_version": "1.0", "idempotency_key": "init-0001", "expected_revision": 1,
                    "workspace_id": w, "task_id": t, "candidates": _initial_doc(t, 1),
                })
                envi = _envelope(init)
                assert envi["ok"] is True, envi
                cset = envi["result"]["candidate_set"]["candidate_set_id"]
                cid = envi["result"]["candidate_set"]["candidates"][0]["candidate_id"]
                assert envi["new_revision"] == 2

                sel = await session.call_tool("askme_select_candidates", {
                    "schema_version": "1.0", "idempotency_key": "sel-0001", "expected_revision": 2,
                    "workspace_id": w, "task_id": t, "candidate_set_id": cset, "candidate_ids": [cid],
                })
                envs = _envelope(sel)
                assert envs["ok"] is True, envs
                assert envs["result"]["turn"]["state"] == "QUESTION_ACTIVE"
                qid = envs["result"]["active_question_id"]

                ctx = await session.call_tool("askme_get_turn_context", {
                    "schema_version": "1.0", "workspace_id": w, "task_id": t,
                })
                envctx = _envelope(ctx)
                assert envctx["ok"] is True, envctx
                assert envctx["new_revision"] is None
                assert envctx["result"]["turn"]["active_question"]["question_id"] == qid
                assert envctx["result"]["turn"]["next_expected_action"] == "submit_answer"

                sub = await session.call_tool("askme_submit_answer", {
                    "schema_version": "1.0", "idempotency_key": "ans-0001", "expected_revision": 3,
                    "workspace_id": w, "task_id": t, "question_id": qid,
                    "exit_kind": "FREE", "raw_text": "我预算 3000 元，想低维护。",
                })
                envsub = _envelope(sub)
                assert envsub["ok"] is True, envsub
                assert envsub["result"]["answer"]["origin_type"] == "HOST_REPORTED_USER_INPUT"
                assert envsub["result"]["turn"]["next_expected_action"] == "commit_analysis"
                aid = envsub["result"]["answer"]["answer_id"]

                delta = {
                    "schema_version": "1.1", "op_id": "op-mcp-0001", "task_id": t, "answer_id": aid,
                    "based_on_task_revision": 4,
                    "answer_feedback": {"summary": "用户给出预算与维护偏好"},
                    "info_node_proposals": [{
                        "proposal_id": "p1", "kind": "CONSTRAINT", "content": "预算 3000 元",
                        "source_refs": [f"answer:{aid}"], "sensitivity": "NORMAL",
                        "task_activation_proposal": "ACTIVATE",
                    }, {
                        "proposal_id": "summary-1", "kind": "DERIVED_SUMMARY",
                        "content": "用户说预算 3000 元且希望低维护。",
                        "source_refs": [f"answer:{aid}"], "sensitivity": "NORMAL",
                        "task_activation_proposal": "ACTIVATE",
                    }],
                    "relations": [], "premise_checks": [], "conflict_proposals": [],
                    "coverage_update": {"touched_areas": ["预算"], "open_questions": []},
                    "candidate_set": {"generation_mode": "brainstorm", "candidates": [
                        {"candidate_id": "n1", "text": "你打算存多少数据？", "angle_tag": "存储",
                         "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
                         "source_refs": [f"answer:{aid}"]},
                        {"candidate_id": "n2", "text": "能接受命令行维护吗？", "angle_tag": "维护",
                         "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
                         "source_refs": [f"answer:{aid}"]},
                    ]},
                    "evidence_refs": [],
                }
                commit = await session.call_tool("askme_commit_analysis", {
                    "schema_version": "1.0", "idempotency_key": "commit-0001", "expected_revision": 4,
                    "workspace_id": w, "task_id": t, "delta": delta,
                })
                envc2 = _envelope(commit)
                assert envc2["ok"] is True, envc2
                assert envc2["result"]["analysis"]["status"] == "ANALYSIS_COMMITTED"
                assert envc2["result"]["turn"]["next_expected_action"] == "select_candidates"
                assert envc2["new_revision"] == 5

                exp = await session.call_tool("askme_export_task", {
                    "schema_version": "1.0", "idempotency_key": "exp-0001", "expected_revision": 5,
                    "workspace_id": w, "task_id": t, "format": "markdown", "preset": "conclusion",
                })
                enve = _envelope(exp)
                assert enve["ok"] is True, enve
                assert enve["result"]["artifact"]["include_raw_quotes"] is False
                assert (home / "exports" / enve["result"]["artifact"]["file_name"]).exists()

                # unknown tool (planned Phase 2) is rejected
                unknown = await session.call_tool("askme_resolve_todo", {"schema_version": "1.0"})
                envu = _envelope(unknown)
                assert unknown.is_error is True and envu["error"]["code"] == "TOOL_NOT_AVAILABLE"

                # stale revision error envelope + isError
                stale = await session.call_tool("askme_pause_task", {
                    "schema_version": "1.0", "idempotency_key": "pause-0001", "expected_revision": 1,
                    "workspace_id": w, "task_id": t,
                })
                envst = _envelope(stale)
                assert stale.is_error is True and envst["ok"] is False
                assert envst["error"]["code"] == "STALE_REVISION" and envst["error"]["retryable"] is True

            # New Host session (bridge restart) recovers from daemon state
        async with stdio_client(params) as (read2, write2):
            async with ClientSession(read2, write2) as session2:
                await session2.initialize()
                got = await session2.call_tool("askme_get_task", {
                    "schema_version": "1.0", "workspace_id": w, "task_id": t,
                })
                envg = _envelope(got)
                assert envg["ok"] is True
                assert envg["result"]["task"]["revision"] == 5
                assert envg["result"]["turn"]["next_expected_action"] == "select_candidates"
                assert len(envg["result"]["task"]["coverage"]["touched_areas"]) == 1
    finally:
        stop_daemon(cfg)
