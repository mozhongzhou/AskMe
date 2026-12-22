# AGENTS.md — 给 LLM / Agent 的入口

如果你是第一次进入这个仓库的 LLM / 自动化 Agent，先读：

1. **`docs/getting-started/deployment.md`** — 从零部署 AskMe 服务 + Hermes 插件 + 可选 Claude Code/Codex/MCP 接入的完整步骤与验收清单（中文版：`docs/getting-started/deployment.zh-CN.md`）。
2. `README.md`、`docs/README.md` — 项目概览与文档总索引。
3. `CONTRIBUTING.md` — 修改原则与发布前检查。

关键约束（任何时候都不要违反）：

- 不要提交、复制或打印 `.env`、`auth.json`、数据库、`~/.askme`、token 或本机绝对路径。
- 不要修改无关的 Hermes 配置（`plugins.isolation`、其他 plugin/MCP/模型/认证设置）；不要升级 Hermes。
- 不要改动用户自用数据目录或重启其 gateway/daemon/系统服务；运行或测试服务时使用临时 `ASKME_HOME` 与空闲端口，结束后停止并清理。
- 改完代码必须跑：`uv run pytest -o addopts="" -q`、`uv run python scripts/privacy_scan.py`（默认扫描工作区全部非忽略文件，即 tracked ∪ 未跟踪非 ignored；仅扫已跟踪文件用 `--tracked`）、`uv run python scripts/check_i18n.py` 与 `uv run python scripts/docs_check.py`。
- 改字段/事件/MCP 工具/Context Packet 时，同步 `schemas/`、迁移与测试（契约优先）。
- 改 `skills/askme/` 后运行 `uv run python scripts/sync_integrations.py` 同步 Claude Code / Codex 副本。
- 内部记录（日志、阶段报告、证据、截图）只放 `docs/internal/`（gitignored；not tracked / 不随仓库分发），公开文档不得引用。
- 发布类动作（push / 建公开仓库 / 删除）需用户明确授权。