# 数据与隐私

[English](data-and-privacy.md) | 简体中文

AskMe 本地优先。除非你或宿主 Agent 显式发送，否则数据不会离开本机；内部开发记录不进入公开仓库。

## 数据位置

数据目录默认 `~/.askme`，可用 `--home`、`ASKME_HOME` 或 `[storage] data_dir` 覆盖：

| 路径 | 内容 |
|---|---|
| `data/askme.db` | SQLite 数据库（WAL）：工作区、任务、问题、回答、分析、信息节点、工作项、结果、事件、会话 |
| `runtime/agent.token`、`runtime/cli.token` | 宿主 MCP/CLI 访问用的运行时 token |
| `runtime/install.json` | `askme serve` 写入的运行时定位信息，供集成启动脚本使用 |
| `exports/` | 任务导出文件（Markdown/JSON） |
| `backups/` | 迁移前 SQLite 备份 |
| `logs/` | 本地日志（如启用） |
| `attachments/` | 附件预留目录 |
| `config.toml` | 可选配置（见 `config.example.toml`） |

不要提交、打包或分享数据目录；运行时 token 不应出现在日志、报告、截图或插件配置中。

## 网络与认证边界

- 服务只监听回环地址（`127.0.0.1`、`localhost`、`::1`），并拒绝非回环 `Host` 头。
- 面板写请求需要会话 cookie 与 CSRF 头；带 `Origin` 时进行来源校验。
- 本地工作台自动创建本地会话；其他浏览器通过一次性配对码（`askme pair`）或宿主工具签发的一次性启动票据进入。
- 面板会话 token 只存 SHA-256 哈希。`askme auth revoke` 撤销所有面板会话。轮换运行时 token 需停止 daemon，删除 `runtime/` 下的 token 文件，再运行 `askme init` 重新生成。
- 默认 Content Security Policy 限制脚本仅同源（`script-src 'self'`），不允许内联脚本。

## Context Packet 边界

- Context Packet 有字符预算（`context.char_budget`，默认 12000），超限记录在 `budgets.truncations`。
- `HIGHLY_SENSITIVE` 信息节点不会进入 Context Packet。
- 回答原文只在分析必需处出现（`pending_analysis.raw_text` 及预算内最近回答摘要），并由 `data_handling.contains_raw_user_text` 标示。
- 学习策略指令与引擎状态各有预算（`context.learning_strategy_instruction_budget`、`context.learning_context_state_budget`），超限时确定性截断并记录。
- 相同状态下的 Context Packet 组装是确定性的，只有 ID 与时间戳不同。

## 来源与核验

服务端推导来源，而不是信任模型自报：

- 面板回答为 `PANEL_USER`；宿主经 MCP 转交的回答为 `HOST_REPORTED_USER_INPUT`。
- 信息节点内容是引用回答的原文子串时为 `VERBATIM_QUOTE`；推测类（belief/value/assumption/prediction）为 `AGENT_INFERENCE` / `INFERENCE`；其他分析结果为 `STRUCTURED_SUMMARY`。
- 信念/价值/假设节点不会被自动激活；敏感度、核验状态、时效性与作用域随版本保存。
- 高影响操作（例如导出含原话）需要面板确认挑战；服务端不信任宿主自报的确认。

## 结果与导出

- 结果产物不可变且带版本；旧版本以 `SUPERSEDED` 保留。
- 任务导出默认不含用户原话；启用 `include_raw_quotes` 需要显式确认挑战（或面板确认）。
- Markdown/JSON 导出与结果 Markdown 只本地化标题与固定文案，用户与 Agent 内容原样保留。

## 删除与备份

- 工作台删除任务为软删除：任务隐藏（`deleted_at`、状态 `ARCHIVED`），未完成工作项取消，宿主绑定撤销；导出文件与数据库行不会自动清除。
- 应用迁移前自动创建 SQLite 备份；`backup.keep_last` 控制保留数量。
- `askme doctor` 只校验投影/事件/检查点一致性，不修改数据。
- 本地数据目录完全由用户负责：停止 daemon 后删除 `~/.askme` 会清除全部本地 AskMe 数据（含 token 与导出）。

## 发布检查

发布前运行 `uv run python scripts/privacy_scan.py`。默认扫描工作区全部非忽略文件（已跟踪文件加上未被 `.gitignore` 排除的未跟踪文件）中的禁用凭据/数据文件、内部产物、本机路径与本地私有词（配置在未跟踪的 `.privacy-words.local`，绝不能提交）；`--tracked` 可仅扫描 git 索引中的文件。内部记录已被 gitignore，发布前检查 `git status --ignored`，切勿强制添加。