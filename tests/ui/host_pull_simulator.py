#!/usr/bin/env python3
"""Deterministic MCP SDK Host simulator for Panel→Host→Panel tests/demo.

This is a protocol simulator (NOT a real Hermes or LLM test). It pulls the
specified task via MCP stdio, verifies pending_analysis + revision, submits a
deterministic AnalysisDelta, and prints a sanitized summary (never raw answer).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parents[2]


def _delta(task_id: str, answer_id: str, rev: int, op_id: str, verbatim: str) -> dict:
    return {
        "schema_version": "1.1", "op_id": op_id, "task_id": task_id,
        "answer_id": answer_id, "based_on_task_revision": rev,
        "answer_feedback": {
            "summary": "已读取 Panel 保存的回答并完成确定性分析，下一轮从关联方式、使用场景与隐私边界继续。",
            "heard_points": ["已确认用户的知识管理对象", "用户希望把相关内容关联起来"],
            "next_step_summary": "请选择下一轮候选问题继续访谈。",
        },
        "info_node_proposals": [
            {
                "proposal_id": "p_verbatim", "kind": "CONSTRAINT", "content": verbatim,
                "source_refs": [f"answer:{answer_id}"], "sensitivity": "NORMAL",
                "verification": "UNVERIFIED", "task_activation_proposal": "ACTIVATE",
                "applicable_scope": "统一交互演示", "volatility": "STABLE",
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
            "open_questions": ["关联方式尚未明确", "隐私边界尚未明确"],
        },
        "candidate_set": {"generation_mode": "brainstorm", "candidates": [
            {
                "candidate_id": "n1", "text": "这些知识之间，你最希望系统自动建立哪类关联？",
                "angle_tag": "关联方式",
                "why_asked": {"purpose": "把关联目标转成可实现规则", "wanted_info": "最看重的关联类型",
                              "helps_with": "决定关系建模与检索设计"},
                "options": ["选项一", "选项二"], "source_refs": [f"answer:{answer_id}"], "recommended_order": 0,
            },
            {
                "candidate_id": "n2", "text": "回顾知识时，你通常带着什么具体任务？",
                "angle_tag": "使用场景",
                "why_asked": {"purpose": "了解真实回顾场景", "wanted_info": "典型任务与触发时机",
                              "helps_with": "设计入口与提醒"},
                "options": ["选项一", "选项二"], "source_refs": [f"answer:{answer_id}"], "recommended_order": 1,
            },
            {
                "candidate_id": "n3", "text": "哪些资料涉及隐私，不能进入自动整理流程？",
                "angle_tag": "隐私边界",
                "why_asked": {"purpose": "识别自动整理的隐私边界", "wanted_info": "敏感资料类型与可见范围",
                              "helps_with": "确定过滤规则"},
                "options": ["选项一", "选项二"], "source_refs": [f"answer:{answer_id}"], "recommended_order": 2,
            },
        ]},
        "evidence_refs": [],
    }


async def _run(args) -> int:
    env = dict(os.environ)
    env["ASKME_HOME"] = args.home
    env["PYTHONUTF8"] = "1"
    params = StdioServerParameters(
        command=args.python, args=["-m", "askme.cli", "mcp-stdio"],
        env=env, cwd=str(ROOT),
    )
    try:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                async def call(tool: str, payload: dict, *, expect_ok: bool = True) -> dict:
                    res = await session.call_tool(tool, payload)
                    env_obj = json.loads(res.content[0].text)
                    if expect_ok:
                        if res.is_error or env_obj.get("ok") is not True:
                            raise RuntimeError(f"{tool} failed: {env_obj.get('error')}")
                    elif not res.is_error or env_obj.get("ok") is not False:
                        raise RuntimeError(f"{tool} unexpectedly succeeded")
                    return env_obj

                got = await call("askme_get_task", {
                    "schema_version": "1.0", "workspace_id": args.workspace_id, "task_id": args.task_id,
                })
                if got["new_revision"] is not None:
                    raise RuntimeError("askme_get_task unexpectedly returned new_revision")
                ctx = await call("askme_get_turn_context", {
                    "schema_version": "1.0", "workspace_id": args.workspace_id, "task_id": args.task_id,
                })
                task_rev = ctx["result"]["task_revision"]
                pending = ctx["result"]["turn"].get("pending_analysis")
                if not pending:
                    raise RuntimeError("no pending_analysis for specified task")
                if args.expected_revision is not None and task_rev != args.expected_revision:
                    raise RuntimeError(f"revision mismatch: expected {args.expected_revision}, got {task_rev}")
                answer_id = pending["answer_id"]
                analysis_id = pending["analysis_id"]

                commit = await call("askme_commit_analysis", {
                    "schema_version": "1.0", "idempotency_key": args.idempotency_key,
                    "expected_revision": task_rev, "workspace_id": args.workspace_id,
                    "task_id": args.task_id,
                    "delta": _delta(args.task_id, answer_id, task_rev, args.op_id, args.verbatim),
                })
                # Re-read final state (Skill: verify final state after write).
                final = await call("askme_get_task", {
                    "schema_version": "1.0", "workspace_id": args.workspace_id, "task_id": args.task_id,
                })
                print(json.dumps({
                    "ok": True,
                    "simulator": "MCP SDK deterministic Host simulator (not a real LLM)",
                    "task_id": args.task_id,
                    "workspace_id": args.workspace_id,
                    "analysis_id": analysis_id,
                    "answer_id": answer_id,
                    "committed_revision": commit["new_revision"],
                    "analysis_status": commit["result"]["analysis"]["status"],
                    "candidate_set_id": commit["result"]["candidate_set"]["candidate_set_id"],
                    "candidate_count": len(commit["result"]["candidate_set"]["candidates"]),
                    "info_nodes_created": len(commit["result"]["created"]["info_nodes"]),
                    "final_turn": final["result"]["turn"]["state"],
                    "final_revision": final["result"]["task"]["revision"],
                }, ensure_ascii=False))
                return 0
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", required=True)
    parser.add_argument("--workspace-id", required=True)
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--expected-revision", type=int, default=None)
    parser.add_argument("--idempotency-key", default="host-sim-commit-0001")
    parser.add_argument("--op-id", default="host-sim-op-0001")
    parser.add_argument("--verbatim", required=True)
    parser.add_argument("--python", default=sys.executable)
    return asyncio.run(_run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
