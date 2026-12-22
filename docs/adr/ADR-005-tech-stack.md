# ADR-005: 技术栈与仓库布局（绿地项目）

- 状态：Accepted
- 日期：2026-12-18
- 负责人：Coding Agent（Phase 0）
- 关联 SPEC 条款：§2.2、§16.1
- 关联 TODO：B1、B5

## 背景与问题

仓库只有文档，没有既有代码或技术栈约束。需要选一套在 Windows 11 本机长期可维护、与 MCP Python 生态一致、能支撑模块化单体与本地 Web 的技术栈，并定下目录边界，避免首期就引入不必要的构建/部署复杂度。

## 决策驱动因素

- 已有环境：系统 Python 3.14.9、uv 0.11.32、本机 MCP 服务均为 Python；Hermes MCP 子进程用 venv python；`mcp 2.3` 已验证可用。
- 产品要求：本地优先、单进程易部署、离线可用、无外部服务。
- 质量要求：Schema 契约测试、领域单元测试、SQLite 迁移可验证。
- 团队约束：单人/单机维护，重归类与可读性；前端不应需要 Node 构建链。

## 候选方案

### 方案 A：Python 3.12+ 模块化单体 + 静态 Web（采用）

- Python 3.12+（本机 3.14.9），`uv` 管环境，`hatchling` 构建，`src/askme` 布局。
- 领域层纯 Python dataclass/Enum/函数；`jsonschema` 做外部契约校验；SQLite 用标准库 `sqlite3` + 手写 SQL 迁移（不用 ORM）。
- HTTP：FastAPI/Starlette + uvicorn；Web UI 为首期手写静态 HTML/CSS/JS（无打包器）。
- 测试：pytest；MCP SDK 2.3 自带客户端做进程内 E2E。

收益：与现有 MCP 工具链一致；依赖少；migration 与 SQL 可控；测试快；单进程部署。
代价：没有 ORM 自动迁移与类型化查询；需要自己写仓储映射。
风险：Python 3.14 兼容性（已验证核心依赖可装可测）。

### 方案 B：TypeScript / Node

收益：前后端同语言；Web 生态强。
代价：现有 MCP Python 经验与工具链断裂；需 Node 构建；SQLite 仍需原生依赖或 WASM；首期收益低。**不采用。**

### 方案 C：Go / Rust

收益：单二进制部署。
代价：JSON Schema 校验、快速迭代与 Web UI 开发成本高；与现有 MCP Python 生态脱节。**不采用。**

## 决定

采用 **方案 A**，锁定依赖边界：

| 层 | 选择 | 说明 |
|---|---|---|
| 运行时 | Python ≥3.12 | 本机 3.14.9；类型标注 + `from __future__ import annotations` |
| 包管理 | uv + `pyproject.toml` | 锁定 `mcp>=2.3,<3`、`jsonschema>=4.23,<5` |
| HTTP/Web | FastAPI + uvicorn（`server` extra） | 同源静态 UI；无 CORS |
| 存储 | 标准库 `sqlite3` + SQL 迁移 | 无 ORM；仓储手写显式 SQL |
| 契约校验 | `jsonschema` Draft 2020-12 | `schemas/` 为唯一来源 |
| 测试 | pytest / pytest-asyncio | 契约、单元、集成、E2E |
| Web 前端 | 静态 HTML/CSS/JS | 无构建链；CSP 严格 |
| 日志 | 标准库 `logging` + 结构化 JSON 行 | 敏感字段过滤；不记录正文与令牌 |

### 目录布局（Phase 1 建立）

```text
<REPO>\
  docs/                  # 基线包、旧文档、Phase 0 产物、ADR
  schemas/               # 版本化 JSON Schema 契约
  migrations/            # SQLite 迁移 SQL
  examples/              # 契约样例
  tests/
    contracts/           # Schema/契约测试（Phase 0 已有）
    unit/                # 领域与状态机
    integration/         # 应用服务 + SQLite
    e2e/                 # MCP 模拟器 + 真实 Host 脚本
  src/askme/
    domain/              # 实体、枚举、状态机、错误、不变量、参考文献
    application/         # 用例服务：任务/回答/分析/候选/信息节点/待办/导出/恢复
    ports/               # Repository/EventStore/Clock/IdGenerator/Authorization 协议
    adapters/
      persistence/sqlite/
      mcp/
      http/
      tools/
      export/
    policy/              # 策略包加载与校验（声明式）
    cli.py               # askme pair / serve / mcp-stdio / doctor ...
  policies/general-balanced/
  skills/askme/SKILL.md
```

依赖方向：`adapters → application → domain` 与 `application → ports`；`domain` 不导入 `adapters`、`mcp`、`fastapi`、`sqlite3`。`server` 与 `mcp-stdio` 都只通过应用服务访问状态。

## 影响

- 代码模块：全部 Phase 1 骨架。
- 数据模型：`migrations/0001_init.sql` 作为初始 schema；无 ORM 自动生成。
- API/协议：内部 Python API 不对外；对外只有 MCP 工具与 HTTP `/api/v1`。
- 用户体验：安装 = 克隆/目录 + `uv sync`；无额外服务。
- 安全/隐私：依赖少，审计面小；Web 静态资源同源部署。
- 迁移/兼容：技术栈变更不影响 `schemas/` 契约；若未来换语言，契约与数据模型可复用。

## 测试与验收

- `uv sync --extra dev --extra server` 成功（已实测）；
- `uv run pytest tests/contracts` 全部通过（已实测，见 Phase 0 报告）；
- 依赖版本写入 `uv.lock`，Phase 1 报告列出关键版本。

## 后续行动

- Phase 1：创建 `src/askme` 包骨架、CLI 入口、迁移运行器。
- 后续：如用户要求，可评估打包为单文件（非首期）。

## Errata

- The repository layout now keeps current documentation under `docs/` (getting-started, user-guide, architecture, contracts, contributing, adr); historical material lives in a gitignored local directory and is not distributed.
- Python 3.12+ remains required (`pyproject.toml`); the local Python version mentioned in the decision is historical context.
- The frontend remains zero-build and now uses explicit key-based i18n dictionaries (`src/askme/web/i18n/`).
