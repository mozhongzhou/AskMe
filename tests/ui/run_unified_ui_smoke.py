#!/usr/bin/env python3
"""Run the Unified Interaction UI smoke against a fresh temporary AskMe Home.

Seeds synthetic tasks through the real MCP stdio tools, starts a temporary daemon,
runs tests/ui/unified_interaction_smoke.mjs with local Edge headless, then cleans
up the daemon and temporary home. This is a protocol/UI test environment, not a
real Hermes/LLM test.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from askme.application.lifecycle import ensure_daemon, health, stop_daemon  # noqa: E402
from askme.config import load_config  # noqa: E402


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _mcp_params(home: Path, python: str) -> StdioServerParameters:
    env = dict(os.environ)
    env["ASKME_HOME"] = str(home)
    env["PYTHONUTF8"] = "1"
    return StdioServerParameters(
        command=python, args=["-m", "askme.cli", "mcp-stdio"], env=env, cwd=str(ROOT),
    )


async def _seed(home: Path, python: str) -> dict:
    async with stdio_client(_mcp_params(home, python)) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            async def call(tool: str, args: dict):
                res = await session.call_tool(tool, args)
                env = json.loads(res.content[0].text)
                if res.is_error or env.get("ok") is not True:
                    raise RuntimeError(f"{tool} failed: {env.get('error')}")
                return env

            async def make_task(tag: str, title: str, options: list[str],
                                candidate1_text: str | None = None,
                                candidate2_text: str | None = None) -> dict:
                created = await call("askme_create_task", {
                    "schema_version": "1.0", "idempotency_key": f"ui-seed-create-{tag}",
                    "expected_revision": 0, "head_question": title,
                    "workspace_name": "UI 统一交互测试", "opening_mode": "opening_set",
                })
                w, t, rev = created["workspace_id"], created["task_id"], created["new_revision"]
                doc = {
                    "schema_version": "1.1", "task_id": t, "based_on_task_revision": rev,
                    "candidates": [
                        {
                            "candidate_id": "c1",
                            "text": candidate1_text or f"{title}：当前问题是什么？",
                            "angle_tag": "范围",
                            "why_asked": {"purpose": "确定范围", "wanted_info": "回答内容",
                                          "helps_with": "继续后续访谈"},
                            "options": options, "source_refs": [],
                        },
                        {
                            "candidate_id": "c2",
                            "text": candidate2_text or f"{title}：另一个角度？",
                            "angle_tag": "其他角度",
                            "why_asked": {"purpose": "保留其他分支", "wanted_info": "其他信息",
                                          "helps_with": "对照选择"},
                            "source_refs": [],
                        },
                    ],
                }
                init = await call("askme_commit_initial_candidates", {
                    "schema_version": "1.0", "idempotency_key": f"ui-seed-init-{tag}",
                    "expected_revision": rev, "workspace_id": w, "task_id": t, "candidates": doc,
                })
                sel = await call("askme_select_candidates", {
                    "schema_version": "1.0", "idempotency_key": f"ui-seed-select-{tag}",
                    "expected_revision": init["new_revision"], "workspace_id": w, "task_id": t,
                    "candidate_set_id": init["result"]["candidate_set"]["candidate_set_id"],
                    "candidate_ids": [init["result"]["candidate_set"]["candidates"][0]["candidate_id"]],
                })
                return {"task_id": t, "workspace_id": w, "question_id": sel["result"]["active_question_id"],
                        "revision": sel["new_revision"]}

            return {
                "main": await make_task(
                    "main", "设计一个个人 AI 知识管理系统",
                    ["读书笔记与项目复盘", "技术资料"],
                    candidate1_text="系统主要管理哪些类型的知识？",
                    candidate2_text="这些知识之间最希望建立哪类关联？",
                ),
                "choice": await make_task("choice", "UI CHOICE 任务", ["低预算", "高预算"]),
                "skip": await make_task("skip", "UI SKIP 任务", []),
            }


def _pairing_code(home: Path, python: str) -> str:
    env = dict(os.environ)
    env["ASKME_HOME"] = str(home)
    proc = subprocess.run(
        [python, "-m", "askme.cli", "--home", str(home), "pair", "--ttl", "600"],
        cwd=str(ROOT), env=env, capture_output=True, text=True, check=True,
    )
    return json.loads(proc.stdout)["pairing_code"]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", default=None)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--node", default="node")
    parser.add_argument("--raw-answer", default="我主要管理读书笔记和项目复盘，也想把技术资料关联起来。")
    parser.add_argument("--verbatim", default="读书笔记和项目复盘")
    parser.add_argument("--keep-temp", action="store_true")
    args = parser.parse_args()

    home = Path(tempfile.mkdtemp(prefix="askme-ui-unified-home-"))
    port = _free_port()
    (home / "config.toml").write_text(f"[server]\nport = {port}\n", encoding="utf-8")
    cfg = load_config(env={"ASKME_HOME": str(home)})
    ensure_daemon(cfg)
    try:
        seeded = asyncio.run(_seed(home, args.python))
        code = _pairing_code(home, args.python)
        cmd = [
            args.node, str(ROOT / "tests" / "ui" / "unified_interaction_smoke.mjs"),
            "--url", f"http://127.0.0.1:{port}/",
            "--pair", code,
            "--home", str(home),
            "--main-task-id", seeded["main"]["task_id"],
            "--choice-task-id", seeded["choice"]["task_id"],
            "--skip-task-id", seeded["skip"]["task_id"],
            "--python", args.python,
            "--helper", str(ROOT / "tests" / "ui" / "host_pull_simulator.py"),
            "--raw-answer", args.raw_answer,
            "--verbatim", args.verbatim,
        ]
        if args.screenshots:
            cmd.extend(["--screenshots", args.screenshots])
        proc = subprocess.run(cmd, cwd=str(ROOT))
        return proc.returncode
    finally:
        stop_daemon(cfg)
        assert health(cfg) is None
        if not args.keep_temp:
            shutil.rmtree(home, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
