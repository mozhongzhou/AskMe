# Connect other Agents (Claude Code / Codex / generic MCP)

English | [简体中文](other-agents.zh-CN.md)

AskMe's core protocol is **MCP tools + an independent web Panel**. Hermes is one optional host adapter; any MCP-capable Agent can use AskMe through the generic Host protocol.

## 1. Generic Host protocol

| MCP tool | Purpose |
|---|---|
| `askme_host_open_panel` | Open the workbench: register an auto-connect offer, activate a panel-mode lease, create a one-time launch ticket, and optionally open the system browser. Returns `session_key` (keep and pass it back) and `host_kind`. |
| `askme_host_next_work_item` | Pull pending work items: claim + delivered + started. Returns `items[]` with `work_item_id`, `kind`, `task_id`, `workspace_id`, `branch_id`, and `envelope`. Returns an empty array when nothing is pending. |
| `askme_host_close_panel` | Close panel mode: revoke the lease for `session_key` and revoke ACTIVE bindings for that session (equivalent to Hermes `/askme-exit`). |

Flow:

1. The user says “open the AskMe workbench” (or `/askme:askme` in Claude Code). The Agent calls `askme_host_open_panel(host_kind="claude_code" | "codex" | "generic", open_browser=true)` and remembers `session_key`.
2. The user opens the workbench, creates or selects a task, and the panel binds the task to this host session automatically (no pairing code).
3. When the user answers or requests a result, the Agent calls `askme_host_next_work_item(host_kind=..., session_key=...)`. For each item, follow `skills/askme/SKILL.md`: read `askme_get_turn_context`, then submit via the appropriate tool (`askme_commit_initial_candidates`, `askme_commit_analysis`, or `askme_get_result_context` + `askme_commit_result`).
4. The Agent may call `next_work_item` repeatedly and work on multiple items; claims are mutually exclusive. On `STALE_REVISION`, `STALE_BRANCH_REVISION`, or `STALE_QUESTION_REVISION`, re-read the Context Packet and retry.
5. When the user finishes, call `askme_host_close_panel(host_kind=..., session_key=...)`.

## 2. Shared MCP stdio configuration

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

POSIX uses `<ASKME_REPO>/.venv/bin/python`. The bridge exposes 20 AskMe tools (the catalog contains 33 contracts; only `phase1_exposed` tools are registered). It reads the local agent token from `<ASKME_HOME>/runtime/agent.token`; never write tokens into plugin configuration.

The integration startup scripts (for example `integrations/claude-code/askme/scripts/askme_mcp.py`) are stdlib-only. They resolve the runtime from `ASKME_PYTHON` / `ASKME_REPO_DIR` / `ASKME_CLI`, else `<ASKME_HOME>/runtime/install.json` (written by `askme serve`), else the repository `.venv`, else `askme` on `PATH`.

## 3. Claude Code

The plugin package lives in `integrations/claude-code/askme/`:

- `.claude-plugin/plugin.json` and `.mcp.json`: MCP server `askme` (tools `mcp__askme__askme_*`).
- `skills/askme/SKILL.md`: collaboration skill (copy of the shared source, verified in CI).
- `hooks/hooks.json` + `integrations/claude-code/askme/scripts/askme_context_hook.py`: `UserPromptSubmit` reminds about pending work; `Stop` blocks completion while work items remain (guarded by `stop_hook_active`).
- `monitors/monitors.json` + `integrations/claude-code/askme/scripts/askme_monitor.py`: polls `/internal/host/pending-summary` after the skill is triggered and notifies Claude.

```bash
claude --plugin-dir "<ASKME_REPO>/integrations/claude-code/askme"
claude plugin validate "<ASKME_REPO>/integrations/claude-code/askme"
```

Usage: run `/askme:askme` or ask to open the AskMe workbench. Hooks and monitors remind Claude to call `mcp__askme__askme_host_next_work_item` and process items. Python must be on `PATH`; run `askme serve` once if the plugin is loaded from a cache directory so `install.json` exists.

## 4. Codex

The plugin package lives in `integrations/codex/askme/`:

- `.codex-plugin/plugin.json` and `.mcp.json` (relative `cwd: "."`, invoking `integrations/codex/askme/scripts/askme_mcp.py`).
- `skills/askme/SKILL.md` (copy of the shared source, verified in CI).

If your Codex build does not load plugin MCP servers, register it manually:

```bash
codex mcp add askme -- python "<ASKME_REPO>/integrations/codex/askme/scripts/askme_mcp.py"
```

Or in `~/.codex/config.toml`:

```toml
[mcp_servers.askme]
command = "python"
args = ["<ASKME_REPO>/integrations/codex/askme/scripts/askme_mcp.py"]
```

Usage: mention `$askme` or ask to open the AskMe workbench; Codex calls `mcp__askme__askme_host_open_panel(host_kind="codex", ...)`. After answering in the panel, ask Codex to process AskMe so it calls `askme_host_next_work_item`. Codex has no monitor/hook reminders, so trigger processing manually or with your own automation.

## 5. Boundaries and notes

- **Panel lease** — generic hosts activate a 12-hour lease when opening the panel; Hermes uses a 20-second heartbeat lease. After expiry or a daemon restart, call `askme_host_open_panel` again (the same `session_key` may be reused).
- **Read-only boundary** — Hermes enforces it with a `pre_tool_call` hook; for Claude Code and Codex, the AskMe skill and host permissions/hooks enforce it. While processing a work item, call AskMe tools and needed read-only tools only; do not write files or run terminal commands.
- **Bindings** — one generic host session (`session_key`) can bind multiple tasks; work items are claimed exclusively; conflicting revisions require re-reading and retrying.
- **Skill synchronization** — edit `skills/askme/` only, then run `uv run python scripts/sync_integrations.py`. CI fails if the Claude Code or Codex copies drift.
- **No deprecated copy** — Claude Code and Codex packages are maintained and kept in sync with the main skill.