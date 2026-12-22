# AskMe

**与宿主无关的深度访谈引擎，带独立网页工作台——把问题问得更准，把过程留下来，让知识图谱长出来。**

[English](README.md) | 简体中文

AskMe 是本地优先的深度访谈引擎：它本身不调用 LLM，而是把“问什么、为什么问、答了什么、得出了什么”做成可校验的领域状态，交给任意宿主 Agent（Hermes、Claude Code、Codex、IDE Agent 或你自己的 Agent）通过 MCP 或 Host Bridge 完成分析与追问。最终得到一张可探索、可追溯、可导出的问答图谱。

> AskMe 服务端只做确定性工作：持久化、状态机、Schema 校验、Context Packet 组装、图谱投影、结果版本化与权限边界。推理与生成由宿主 Agent 完成。

## 功能特性

- **显式 key 的中英双语工作台 UI**：源码英文 + `data-i18n*` 属性 + 显式 `t()` 调用，配合 `en.json` / `zh-CN.json` 词典，不在运行期扫描、改写 DOM 文本。语言检测顺序：`?lang=` > `localStorage["askme.lang"]` > `navigator.language` > `en`；中文 locale 映射为 `zh-CN`，其余映射为 `en`。UI 语言与内容语言解耦：用户原文与宿主 Agent 生成内容不会被机器翻译。
- **独立网页工作台**：`http://127.0.0.1:18741/` 自动建立本地会话并直接进入最近任务；不依赖某宿主的嵌入式面板。图谱采用以核心问题为中心的径向树布局，支持悬停聚光、缩放/平移、间距滑块与左右侧栏收起。
- **两种任务模式**：谋定型产出执行交接包；教练型围绕用户提供的学习材料（粘贴文本、上传 `.pdf`、填写本地 `.pdf`/`.txt`/`.md` 路径或链接）产出学习诊断报告。
- **两段式开题**：新建任务后只有核心问题。先在核心问题设置默认追问方式，再点「开始追问」；服务端只排队一个 `OPENING` 工作项，由协作 Agent 根据 Context Packet 生成首批问题，服务端自动激活并完成工作项。
- **自适应追问方式**：每个任务模式一个内置方法（`handoff` / `coach`）加 `custom` 自定义说明（≤2000 字符）；旧方法键自动映射到当前模式的内置方法。
- **图谱访谈**：核心问题 → 首批问题 → 信息节点 → 延伸问题。信息节点带有来源、核验状态、敏感级别与版本历史；待分析回答显示为「思考 · 协作 Agent」节点并呈现真实工作项状态。
- **多分支并行**：默认启用多分支；每个分支最多一个 `ACTIVE` 问题，不同分支可同时推进；前一题分析未完成时也可以先回答下一题，分析分别提交。
- **16 种学习策略 + 可组合增强**：每个策略包含元数据、给宿主 Agent 的指令与确定性引擎（先修倒推、掌握阈值、支架层级、间隔复习调度、错因归类等）。主策略之外最多叠加 3 个增强策略；Hermes 插件可按需请求 AI 推荐学习策略。
- **结构化回写**：回答先保存、分析后提交。宿主提交通过 Schema 与领域校验的 `AnalysisDelta`；每个实质回答必须且只能提交一个 `DERIVED_SUMMARY` 信息节点（单句、≤120 字、不换行）。`SKIP` 不建节点；`UNSURE` 生成 1 个 `UNKNOWN` 知识缺口节点；`DONT_UNDERSTAND` 记录解释而不建缺口节点。
- **不可变结果与导出**：生成结果会等待未完成分析、固定快照，产出包含 10 个分区的版本化不可变结果；旧版本不会被覆盖。Markdown/JSON 导出默认不包含用户原话；包含原话需要显式确认挑战（或在面板内确认）。Markdown 标题支持 `lang` 参数，但不会翻译用户内容。
- **宿主无关接入**：33 个 MCP 工具契约、运行时暴露 20 个；薄 MCP stdio 桥；Host Bridge 提供工作项、outbox、绑定与面板租约。可选 Hermes 插件（`/askme`、`/askme-exit`）以及 Claude Code / Codex 集成包共用同一份 skill 源，并由自动检查保证副本一致。
- **本地优先与隐私**：默认只监听回环地址；SQLite 单文件 WAL；运行时 token 只保存在本机数据目录；不提交用户数据；内部开发记录位于本地忽略目录。

## 快速开始

要求：Python ≥ 3.12、[uv](https://docs.astral.sh/uv/)。

```bash
git clone https://github.com/mozhongzhou/AskMe AskMe
cd AskMe
uv sync --extra dev

# 初始化本地数据目录（默认 ~/.askme）与数据库
uv run askme init

# 启动本地工作台服务（前台）
uv run askme serve
```

打开 <http://127.0.0.1:18741/> 即可新建任务。数据默认保存在 `~/.askme`（可用 `--home` 或 `ASKME_HOME` 覆盖）。

### 通过 wheel 安装

```bash
uv build                       # dist/askme-0.3.0rc1-py3-none-any.whl（内置 schemas/migrations/policies）
uv pip install dist/askme-0.3.0rc1-py3-none-any.whl
askme init
askme serve
```

wheel 已包含全部运行时依赖（含 FastAPI 与 uvicorn），无需额外 extra 即可运行 `askme serve` 与 MCP 自动拉起 daemon。在全新机器上没有虚拟环境时，请先用 `uv venv`（或 `python -m venv .venv`）创建虚拟环境再安装。wheel 不含 `skills/`、`plugin/` 与 `integrations/`；需要 Hermes 插件或 Claude Code / Codex 插件包时请从源码仓库复制。

安装后的 wheel 也可以直接作为 MCP stdio server（`askme mcp-stdio`）接入 Hermes、Claude Code、Codex 或任意支持 MCP 的 Agent。

常用命令：

```bash
uv run askme --version
uv run askme status          # 查看 daemon 状态
uv run askme stop            # 停止 daemon
uv run askme pair            # 为另一个浏览器生成一次性配对码
uv run askme auth revoke     # 撤销所有面板会话
uv run askme doctor          # 校验投影/事件/检查点一致性
uv run askme context show --help
uv run askme export --help
uv run askme mcp-stdio       # MCP stdio 桥（20 个对外工具）
```

## 接入宿主 Agent

- **MCP stdio（任意 MCP 客户端）**：把 `askme mcp-stdio` 配置为 MCP server，见 [docs/getting-started/other-agents.zh-CN.md](docs/getting-started/other-agents.zh-CN.md)。
- **Host Bridge + Work Item**：面板创建 `OPENING` / `ANALYSIS` / `RESULT` 工作项并写入 outbox；宿主绑定任务、领取工作项、读取 Context Packet 并提交结构化结果。契约见 `schemas/`。
- **Hermes（可选）**：`plugin/askme_host/` + `skills/askme/` 提供精确 `/askme`、`/askme-exit` 命令、20 秒心跳的面板模式租约、Work Item 注入与工具边界。使用 AskMe 不要求安装 Hermes。见 [docs/getting-started/hermes-plugin.zh-CN.md](docs/getting-started/hermes-plugin.zh-CN.md)。
- **Claude Code / Codex（可选）**：插件包位于 `integrations/claude-code/askme/` 与 `integrations/codex/askme/`，内含 MCP 配置与 `skills/askme/SKILL.md` 副本；CI 校验副本与主仓一致。

共享 skill 定义协作流程：打开面板 → 针对 Work Item 读取 Context Packet → 遵守其中的 `questioning_method_instruction` 与 `learning_strategy.instruction` → 按 `output_language` / `language_directive` 使用用户主导语言输出（指令本身是中文也不能改变输出语言）。

## 核心概念

| 概念 | 含义 |
|---|---|
| Task | 围绕核心问题的一次访谈任务，支持谋定型与教练型 |
| QuestionNode | 问题节点（`QUEUED` / `ACTIVE` / `ANSWERED` / `CLOSED`），各自带有 `questioning_method` |
| Answer | 用户原话，先保存；不自动等同于分析结论 |
| AnalysisDelta | 宿主提交的结构化分析增量，经 Schema 与领域规则校验后落库 |
| InfoNode | 从分析中得到的信息节点，支持来源、作用域、敏感度、核验状态与版本 |
| CandidateSet | 后续问题候选集，选择后成为问题节点 |
| Context Packet | 交给宿主 Agent 的受预算与敏感度约束的上下文材料包 |
| Work Item | 交给宿主的 `OPENING` / `ANALYSIS` / `RESULT` 请求 |
| Result Request / Artifact | 不可变、版本化的最终成果（执行交接包或学习诊断报告） |

### 任务模式与追问方式

- **谋定型（handoff）**：默认方法 `handoff`，产出执行交接包。
- **教练型（coach）**：默认方法 `coach`，需要学习材料，产出学习诊断报告。
- **自定义（custom）**：用户写一段追问说明（≤2000 字符），保存在任务设置中；只决定“怎么追问”，不能覆盖输出 Schema、来源规则与安全约束。
- 旧方法键（`opinion`、`concept`、`decision`、`design`、`exploration`、`general` 等）会映射到当前模式的内置方法。详见 [docs/user-guide/questioning-methods.zh-CN.md](docs/user-guide/questioning-methods.zh-CN.md)。

### 并发语义

- **支持**：多分支各自拥有 `ACTIVE` 问题；前一题分析未完成时可先回答下一题；不同回答/问题/分支的分析独立提交。
- **不支持**：同一道题在分析 PENDING 时重复提交；两个写请求携带相同 `expected_revision`（一个成功，另一个返回 `STALE_REVISION`）。多分支任务在关闭多分支开关后变为 `LEGACY_READ_ONLY`，需显式对账恢复。

## 数据与隐私

- 默认只监听 `127.0.0.1`，本地会话入口只接受回环来源；不要将端口暴露到公网。
- 数据目录（默认 `~/.askme`）包含 SQLite 数据库、导出、备份、日志与运行时 token；**不要提交或分享**。
- 导出 Markdown/JSON 默认不含用户原话；显式开启 `include_raw_quotes` 并通过确认后才包含。
- 发布前运行隐私扫描：

```bash
uv run python scripts/privacy_scan.py
```

## 开发者指南

```bash
uv sync --extra dev
uv run pytest -o addopts="" -q
uv run python scripts/privacy_scan.py
uv run python scripts/check_i18n.py
uv run python scripts/docs_check.py
for f in src/askme/web/i18n/runtime.js src/askme/web/workbench-graph-core.js \
         src/askme/web/workbench-results.js src/askme/web/workbench-learning.js \
         src/askme/web/workbench-math.js src/askme/web/workbench.js; do
  node --check "$f"
done
```

- 文档总索引：[docs/README.md](docs/README.md)
- 贡献规则与检查项：[CONTRIBUTING.md](CONTRIBUTING.md)
- 安全策略：[SECURITY.md](SECURITY.md)
- 变更日志：[CHANGELOG.md](CHANGELOG.md)
- 第三方声明：[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
- Agent 入口：[AGENTS.md](AGENTS.md)

### 目录结构

```text
src/askme/          核心服务、应用层、HTTP/MCP 适配器、Web 工作台
plugin/askme_host/  可选 Hermes Host Bridge 插件
skills/askme/       共享协作 skill（唯一源）
integrations/       可选 Claude Code / Codex 插件包
schemas/            JSON Schema 与机器可读 MCP 工具目录
migrations/         SQLite 迁移
policies/           策略包 manifest 与说明
examples/           Schema 示例与夹具
tests/              契约、集成、单元、E2E 与 UI 冒烟脚本
docs/               当前文档（从 docs/README.md 开始）
scripts/            隐私、i18n、文档与 KaTeX 检查脚本
```

## 项目状态

- 当前版本：**0.3.0-rc.1**（预发布；0.y.z 阶段公共 API 仍可能变化）。
- 历史变更见 [CHANGELOG.md](CHANGELOG.md)；历史条目按当时版本记录，当前行为以代码与当前文档为准。

## 许可证

[PolyForm Noncommercial License 1.0.0](LICENSE) — source-available，仅限非商业用途；版权归 mozhongzhou 所有。本许可**不是** OSI 认可的开源许可证。第三方组件（KaTeX、KaTeX-Agent-Skill 等）保留各自的许可，见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。