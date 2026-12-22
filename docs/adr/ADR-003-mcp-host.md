# ADR-003: MCP SDK、传输与 Host 兼容

- 状态：Accepted
- 日期：2026-12-18
- 负责人：Coding Agent（Phase 0）
- 关联 SPEC 条款：§2.6、§2.7、§11、§14.4
- 关联 TODO：B2、B15、B16、C1

## 背景与问题

MCP 是首期主要 Agent 接入协议；首期目标 Host 是本机 Hermes（桌面版）。需要决定：使用哪个 SDK/版本、哪种传输、如何处理 2026-07-28 无会话规范、如何兼容不支持 MCP Apps 的宿主，以及把 MCP 适配器放在进程拓扑的哪个位置。

复核结论（2026-12-18）：
- 官方规范 2026-07-28 移除了 `initialize` 握手与 `Mcp-Session-Id`；请求自描述；`server/discover` 可选；`sampling`/`roots`/`logging` 已弃用；Streamable HTTP 与 stdio 仍是可用传输。
- Python SDK 2.x 把 `FastMCP` 更名为 `MCPServer`（`mcp.server.mcpserver.MCPServer`），支持 `stdio`、`sse`、`streamable-http`。
- 本机 Hermes 原生 MCP 客户端支持 stdio（`command`+`args`）与 HTTP（`url`），stdio 子进程环境变量被过滤；本机已运行多个 stdio MCP 服务。MCP Apps 在 Hermes 中的支持**未验证**。

## 候选方案

### 方案 A：官方 Python SDK 2.3 + stdio 薄桥 + 可选 Streamable HTTP（采用）

- MCP 适配器基于 `mcp 2.3.x` 的 `MCPServer`；Phase 1 只启用 stdio 桥。
- 薄桥不持有领域状态，只把工具调用转换成对本地 daemon 的 HTTP 请求（loopback + agent token）。
- 后续需要时可让 daemon 直接暴露 Streamable HTTP `/mcp`（同一应用服务与契约）。
- MCP Apps 仅作为可选增强（`ui://` 资源）；Phase 1 不实现，缺失时降级为 MCP Tools + 独立 Web Panel + 文本。

收益：官方维护、协议更新跟随 SDK；与 Hermes 现有 stdio 机制一致；无会话模型天然匹配 AskMe 的显式 ID。
代价：stdio 桥多一跳 HTTP；需要管理 daemon 启动。
风险：SDK 2.x 仍在演进 —— 锁定 `<3`，业务逻辑不进入适配器。

### 方案 B：手写 JSON-RPC（参考既有 stdio MCP 实践）

收益：零依赖。
代价：自行处理协议演进、schema 校验、工具发现、错误语义；需要维护旧握手兼容。
风险：容易与 2026-07-28 规范偏离。**不采用。**

### 方案 C：TypeScript SDK

收益：生态广。
代价：与现有 Python 工具链/测试体系分裂；需要引入 Node 构建与运行时。**不采用（首期）。**

## 决定

采用 **方案 A**。具体契约：

1. **SDK 与版本**：`mcp>=2.3,<3`（`uv.lock` 锁定实际版本）；导入 `MCPServer`；`mcp>=2.3,<3` 的 API 变化只在 `adapters/mcp` 内吸收。
2. **传输**：
   - Phase 1：**stdio**（`askme mcp-stdio`），由 `%USERPROFILE%\.askme\config.toml` 的 `[server] host/port` 决定 daemon 地址；
   - 后续：daemon 提供 `/mcp` Streamable HTTP（带本机 agent token），用于支持远程/共享传输的宿主；
   - 不使用已弃用的 HTTP+SSE。
3. **无会话模型**：不依赖 MCP session/connection ID；每个工具参数显式包含 `workspace_id`/`task_id`/`expected_revision`/`idempotency_key`（按工具），等价于“由工具返回显式句柄并由模型回传”。
4. **工具注册**：27 个 `askme_*` 工具，定义见 `schemas/mcp-tools.v1.json` 与 `docs/contracts/mcp-tools.md`（见 Errata）。工具名固定；不暴露任意数据库 CRUD 或万能执行器。
5. **输入输出**：
   - 适配器先用 `schemas/mcp-tools.v1.json` 的 `input_schema` 校验入参，再调用应用服务；领域错误映射为规范错误码。
   - 返回内容统一为单个 JSON 文本块（`mcp-envelope.v1`）：`ok/envelope_version/request_id/replayed/workspace_id/task_id/new_revision/result|error`。
   - `ok=false` 时同时设置 MCP `isError=true`（通过 `ToolError(json_envelope)`），宿主既能解析文本也能感知失败；不回传裸异常栈。
   - 不在 v1 依赖 `structuredContent` 或 MCP Apps；支持这些能力的宿主只是更好，不支持也完整可用。
6. **Host 兼容矩阵**：

| Host | 传输 | 工具 | MCP Apps | 阶段 | 说明 |
|---|---|---|---|---|---|
| Hermes（本机 desktop） | stdio | 全部 | 未验证 → 按不支持处理 | Phase 1 真实 Host | 通过 `config.yaml` 的 `mcp_servers` 注册，绝对路径 venv python，`PYTHONUTF8=1` |
| 第二个 Host | stdio 或 HTTP | 核心工具 | 按宿主能力 | Phase 3 | 独立 profile 安装器；只做兼容验证 |
| 无 MCP 客户端 | — | — | — | 始终可用 | 独立 Web Panel + 导出文件 |

7. **降级**：核心数据与写操作全部存在 daemon；MCP Apps iframe/宿主 UI 状态不承载权威数据。宿主不支持 Apps 时使用 MCP Tools + 独立 Web Panel + 文本反馈（`EC-17`）。
8. **Skill**：`skills/askme/SKILL.md` 是行为规程（创建/恢复、先存后析、候选选择、恢复、错误处理）；Skill 不是权限层。安装说明与 Host 配置备份属于 Phase 3 安装器（B16）。
9. **连接与故障**：stdio 桥启动时若 daemon 未运行，按 ADR-006 尝试自动拉起；失败则返回 `RUNTIME_UNAVAILABLE` 错误信封并在 stderr 写诊断（宿主只展示可读消息）。

## 影响

- 代码模块：`adapters/mcp/server.py`、`adapters/mcp/tools.py`、`adapters/mcp/bridge_client.py`、`skill/askme/SKILL.md`。
- 数据模型：无 MCP 专属表；调用关联信息进入 `runtime_records` / `events.source_ref`。
- API/协议：工具契约独立于 SDK；HTTP API 与 MCP 工具共用应用服务。
- 用户体验：Hermes 中工具名显示为 `mcp_askme_askme_*`（Hermes 前缀规则）；Skill 指导按语义调用。
- 安全/隐私：stdio 桥只拿 agent token；不能调用 Panel 专属确认端点（ADR-004）。
- 迁移/兼容：换 SDK 大版本时只改适配器；旧 Task 数据不受影响。

## 测试与验收

- 契约测试：工具目录结构、输入输出 Schema 合法性（已通过）；
- 进程内 E2E：用 `mcp` SDK 客户端启动 stdio 桥跑通完整闭环；
- 真实 Host E2E：Hermes 中创建任务、回答、分析、候选选择、中断恢复（`HOST_E2E_TEST_PLAN.md`）；
- `EC-17` 不支持 MCP Apps 时完整可用；
- 错误信封测试：所有错误码文本可被 JSON 解析且含 `code/path/message/retryable`。

## 后续行动

- Phase 1：实现 stdio 桥 + 工具分发 + Hermes 配置接入 + Skill v0。
- Phase 3：Streamable HTTP `/mcp`、MCP Apps 视图、第二个 Host 适配器与安装器。

## Errata

- The tool catalog now contains 33 contracts with 20 exposed at runtime (`schemas/mcp-tools.v1.json`), including the generic host tools `askme_host_open_panel`, `askme_host_next_work_item`, and `askme_host_close_panel`.
- The stdio bridge auto-resolves the local daemon/runtime and executes tool calls in a thread pool; see `docs/architecture/host-protocol.md` and `docs/contracts/mcp-tools.md`.
