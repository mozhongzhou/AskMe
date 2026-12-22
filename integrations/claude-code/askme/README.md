# AskMe Claude Code 插件

把 AskMe 谋定而后动工作台接入 Claude Code（MCP Host 通用协议）。

## 使用

```powershell
claude --plugin-dir "<ASKME_REPO>/integrations/claude-code/askme"
```

在 Claude Code 里输入 `/askme:askme` 或说“打开 AskMe 工作台”。插件会：

- 提供 `askme` MCP server（`python scripts/askme_mcp.py` → `askme.cli mcp-stdio`）
- 提供 `askme` skill（打开面板、领取 Work Item、提交分析）
- `monitors/monitors.json`：skill 触发后监控待处理 Work Item 并通知 Claude
- `hooks/hooks.json`：`UserPromptSubmit` 注入提醒；`Stop` 在还有待处理 Work Item 时让 Claude 继续处理

依赖：`python` 在 PATH（脚本只用 stdlib）；AskMe daemon 可由 `askme serve` 启动或首次 MCP 调用自动启动。工具名：`mcp__askme__askme_host_open_panel` / `mcp__askme__askme_host_next_work_item` / `mcp__askme__askme_host_close_panel`。
