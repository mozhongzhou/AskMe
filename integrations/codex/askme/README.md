# AskMe Codex 插件

把 AskMe 谋定而后动工作台接入 Codex（插件格式：`.codex-plugin/plugin.json` + `.mcp.json` + `skills/askme/SKILL.md`）。

## 配置

如 Codex 插件加载器支持插件内 `.mcp.json`（相对 `cwd: "."` 指向插件根）则无需额外配置；否则手动注册 MCP：

```powershell
codex mcp add askme -- python "<ASKME_REPO>/integrations/codex/askme/scripts/askme_mcp.py"
```

或 `~/.codex/config.toml`：

```toml
[mcp_servers.askme]
command = "python"
args = ["<ASKME_REPO>/integrations/codex/askme/scripts/askme_mcp.py"]
```

## 使用

在 Codex 里说“打开 AskMe 工作台”或 `$askme`：调用 `mcp__askme__askme_host_open_panel(host_kind="codex", ...)` 打开面板；回答后说“处理 AskMe”，调用 `mcp__askme__askme_host_next_work_item` 领取并提交；结束时 `askme_host_close_panel`。

依赖：`python` 在 PATH（启动脚本只用 stdlib）；AskMe daemon 可由 `askme serve` 启动或首次 MCP 调用自动启动。
