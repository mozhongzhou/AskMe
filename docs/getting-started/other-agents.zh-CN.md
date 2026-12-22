# 接入其他 Agent（Claude Code / Codex / 通用 MCP）

[English](other-agents.md) | 简体中文

AskMe 的核心协议是 **MCP 工具 + 独立 Web Panel**，不依赖 Hermes。Hermes 插件只是其中一个宿主适配器；任何支持 MCP 的 Agent 都可以通过通用 Host 协议接入。

## 1. 通用 Host 协议

| MCP 工具 | 作用 |
|---|---|
| `askme_host_open_panel` | 打开工作台：注册自动连接 offer、激活面板模式租约、创建一次性启动链接并可选打开系统浏览器；返回 `session_key`（后续原样传回）与 `host_kind`。 |
| `askme_host_next_work_item` | pull 模式领取待处理 Work Item：claim + delivered + started，返回 `items[]`（含 `work_item_id`、`kind`、`task_id`、`workspace_id`、`branch_id`、`envelope`）；无待处理项时返回空数组。 |
| `askme_host_close_panel` | 关闭面板模式：注销该 `session_key` 的租约并撤销该会话的 ACTIVE binding（对应 Hermes 的 `/askme-exit`）。 |

流程：

1. 用户说“打开 AskMe 工作台”（Claude Code 可用 `/askme:askme`）→ Agent 调 `askme_host_open_panel(host_kind="claude_code" | "codex" | "generic", open_browser=true)`，记住返回的 `session_key`。
2. 用户打开工作台 → 新建或选择任务 → 面板自动把任务绑定到这个 host 会话（无需输入连接码）。
3. 用户在面板作答或请求结果 → Agent 调 `askme_host_next_work_item(host_kind=..., session_key=...)` 领取 Work Item；每条按 `skills/askme/SKILL.md`：`askme_get_turn_context` → 用对应工具提交（`askme_commit_initial_candidates` / `askme_commit_analysis`，或 `askme_get_result_context` + `askme_commit_result`）。
4. 可多次调用 `next_work_item` 领取多条；服务端 claim 互斥，不会重复领取；遇到 `STALE_REVISION` / `STALE_BRANCH_REVISION` / `STALE_QUESTION_REVISION` 时重新读取 Context Packet 后重试。
5. 用户退出 → `askme_host_close_panel(host_kind=..., session_key=...)`。

## 2. 通用 MCP stdio 配置

```json
{
  "mcpServers": {
    "askme": {
      "command": "<ASKME_REPO>/.venv/Scripts/python.exe",
      "args": ["-m", "askme.cli", "mcp-stdio"],
      "cwd": "<ASKME_REPO>",
      "env": {"ASKME_HOME": "C:/Users/<you>/.askme", "PYTHONUTF8": "1"}
    }
  }
}
```

POSIX 使用 `<ASKME_REPO>/.venv/bin/python`。桥接暴露 20 个 AskMe 工具（目录共 33 个契约，只注册 `phase1_exposed` 的工具）。桥接从 `<ASKME_HOME>/runtime/agent.token` 读取本地 agent token；不要把 token 写进任何插件配置。

集成包里的启动脚本（如 `integrations/claude-code/askme/scripts/askme_mcp.py`）只用标准库：依次尝试 `ASKME_PYTHON` / `ASKME_REPO_DIR` / `ASKME_CLI`、`<ASKME_HOME>/runtime/install.json`（由 `askme serve` 写入）、仓库 `.venv`、`PATH` 上的 `askme`。

## 3. Claude Code

插件包位于 `integrations/claude-code/askme/`：

- `.claude-plugin/plugin.json` 与 `.mcp.json`：MCP server `askme`（工具名 `mcp__askme__askme_*`）。
- `skills/askme/SKILL.md`：协作 skill（与主仓同步，CI 校验副本一致）。
- `hooks/hooks.json` + `integrations/claude-code/askme/scripts/askme_context_hook.py`：`UserPromptSubmit` 提醒待处理 Work Item；`Stop` 在仍有 Work Item 时让 Claude 继续处理（带 `stop_hook_active` 防死循环）。
- `monitors/monitors.json` + `integrations/claude-code/askme/scripts/askme_monitor.py`：skill 触发后轮询 `/internal/host/pending-summary`，有新的待处理 Work Item 时通知 Claude。

```bash
claude --plugin-dir "<ASKME_REPO>/integrations/claude-code/askme"
claude plugin validate "<ASKME_REPO>/integrations/claude-code/askme"
```

使用：在 Claude Code 里输入 `/askme:askme` 或说“打开 AskMe 工作台”；之后 hook/monitor 会提醒 Claude 调用 `mcp__askme__askme_host_next_work_item` 领取处理。前提：`python` 在 `PATH`；若插件从缓存目录加载，先运行一次新版 `askme serve` 生成 `~/.askme/runtime/install.json`。

## 4. Codex

插件包位于 `integrations/codex/askme/`：

- `.codex-plugin/plugin.json` 与 `.mcp.json`（相对 `cwd: "."`，调用 `integrations/codex/askme/scripts/askme_mcp.py`）。
- `skills/askme/SKILL.md`（与主仓同步，CI 校验副本一致）。

若 Codex 不加载插件内 MCP，可手动注册：

```bash
codex mcp add askme -- python "<ASKME_REPO>/integrations/codex/askme/scripts/askme_mcp.py"
```

或在 `~/.codex/config.toml`：

```toml
[mcp_servers.askme]
command = "python"
args = ["<ASKME_REPO>/integrations/codex/askme/scripts/askme_mcp.py"]
```

使用：在 Codex 里说 `$askme` 或“打开 AskMe 工作台”，Codex 调 `mcp__askme__askme_host_open_panel(host_kind="codex", ...)`；面板回答后让 Codex 处理 AskMe，它会调 `askme_host_next_work_item` 领取并提交。Codex 没有 monitor/hook 自动提醒，需要手动或自行配置自动化触发。

## 5. 边界与注意事项

- **面板租约**：通用 host 打开面板时激活 12 小时租约；Hermes 使用 20 秒心跳租约。租约过期或 daemon 重启后重新调用 `askme_host_open_panel` 即可（可复用原 `session_key`）。
- **只读边界**：Hermes 由插件 `pre_tool_call` 强制拦截；Claude Code / Codex 由 AskMe skill 约定与宿主自身权限/钩子约束。处理 Work Item 时只调用 AskMe 工具与必要只读工具，不写文件、不跑终端。
- **绑定**：一个通用 host 会话（`session_key`）可绑定多个任务；Work Item 通过 claim 互斥领取；并发提交遇 revision 冲突按 `STALE_REVISION` 规则重读重试。
- **Skill 同步**：只改 `skills/askme/`，然后运行 `uv run python scripts/sync_integrations.py`；Claude Code / Codex 副本不一致时 CI 失败。
- **维护状态**：Claude Code 与 Codex 插件包均为维护中，与主仓 skill 保持一致。