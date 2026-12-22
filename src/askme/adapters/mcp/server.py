"""MCP stdio bridge server: registers the 20 AskMe tools."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from typing import Any

from ... import __version__
from ...application.auth_service import AuthService
from ...application.lifecycle import ensure_daemon
from ...config import Config
from ...errors import AskMeError
from . import envelopes
from .bridge_client import post_tool
from .schemas import bundled_input_schema, phase1_tools


def _logger(cfg: Config) -> logging.Logger:
    logger = logging.getLogger("askme.mcp")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not logger.handlers:
        try:
            cfg.logs_dir.mkdir(parents=True, exist_ok=True)
            handler: logging.Handler = logging.FileHandler(cfg.logs_dir / "mcp-stdio.log", encoding="utf-8")
        except Exception:
            handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    return logger


def build_server(cfg: Config):
    from mcp.server.lowlevel import Server
    import mcp.types as types

    exposed = phase1_tools()
    tools = [
        types.Tool(
            name=name,
            description=(spec.get("description") or name)[:800],
            input_schema=bundled_input_schema(name),
        )
        for name, spec in exposed.items()
    ]
    by_name = {t.name: t for t in tools}

    async def on_list_tools(ctx: Any, params: Any):
        return types.ListToolsResult(tools=[by_name[name] for name in exposed.keys()])

    async def on_call_tool(ctx: Any, params: Any):
        name = params.name
        arguments = params.arguments if params.arguments is not None else {}
        rid = envelopes.request_id()
        if name not in exposed:
            env = envelopes.error_envelope(
                f"tool not registered in AskMe: {name}", request_id=rid, code="TOOL_NOT_AVAILABLE"
            )
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=json.dumps(env, ensure_ascii=False))],
                is_error=True,
            )
        if not isinstance(arguments, dict):
            env = envelopes.error_envelope(
                "arguments must be an object", request_id=rid, code="SCHEMA_VIOLATION"
            )
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=json.dumps(env, ensure_ascii=False))],
                is_error=True,
            )
        try:
            token = AuthService(None, cfg.runtime_dir).get_agent_token()
            env = await asyncio.to_thread(post_tool, cfg, token, name, arguments)
        except AskMeError as exc:
            env = envelopes.error_envelope(exc, request_id=rid)
        except Exception as exc:  # noqa: BLE001
            env = envelopes.error_envelope(
                f"bridge error: {exc}", request_id=rid, code="BRIDGE_ERROR"
            )
        text = json.dumps(env, ensure_ascii=False, separators=(",", ":"))
        return types.CallToolResult(
            content=[types.TextContent(type="text", text=text)],
            is_error=not bool(env.get("ok")),
        )

    return Server(
        "askme",
        version=__version__,
        title="AskMe",
        instructions=(
            f"AskMe 访谈引擎 MCP 服务（{__version__}，{len(tools)} 个工具）。"
            "每回合先用 askme_get_turn_context 获取 task_revision 与 next_expected_action，"
            "所有写工具必须带 expected_revision 与 idempotency_key；"
            "普通回答来源由 Server 标为 HOST_REPORTED_USER_INPUT。"
            "非 Hermes 宿主（Claude Code / Codex / 任意 MCP Agent）：先用 askme_host_open_panel 打开面板并保存 session_key，"
            "再用 askme_host_next_work_item 领取 Work Item，处理完用 askme_host_close_panel 关闭。"
            "数学公式按 KaTeX 本地约定书写（$...$ / $$...$$；lim/∑/∏ 等用 \\limits；积分不用 \\limits；详见 askme skill §5.1）。"
        ),
        on_list_tools=on_list_tools,
        on_call_tool=on_call_tool,
    )


def run_mcp_stdio(cfg: Config) -> int:
    logger = _logger(cfg)
    # Keep stdout strictly for MCP protocol; logs go to file/stderr only.
    try:
        ensure_daemon(cfg)
    except Exception as exc:  # noqa: BLE001
        logger.warning("daemon autostart failed: %s", type(exc).__name__)
    from mcp.server.stdio import stdio_server

    async def main() -> None:
        server = build_server(cfg)
        async with stdio_server() as (read_stream, write_stream):
            await server.run(read_stream, write_stream, server.create_initialization_options())

    try:
        asyncio.run(main())
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001
        logger.exception("mcp stdio server failed: %s", type(exc).__name__)
        return 1
