# ADR-014: 外部工具授权——简单默认规则与可替换策略接口

- 状态：Accepted
- 日期：2026-12-18
- 负责人：Coding Agent（Phase 0 最终审查）
- 关联 SPEC 条款：§9.1–§9.5、§16.5
- 关联 TODO：B14、C11；最终审查指令 §2.2、§4
- 修订关系：澄清并收窄 ADR-004/ADR-011 中的外部工具授权段；不改变已确认原则（D-022、D-023）。

## 背景与问题

已认可原则（D-022/D-023）：授权按动作类型、数据敏感度、操作影响综合判断；低风险公开只读/计算可自动，写入/付费/敏感外发/高影响需授权。此前文档中“默认不出站 + 外部工具受授权控制”容易被实现成“每次检索都弹确认”或“建一个通用权限中心”。用户明确要求：**只实现满足自身需要的最小授权机制，为未来扩展预留空间。**

## 候选方案

### 方案 A：简单默认规则 + 小型 `ToolAuthorizationPolicy` 接口（采用）

- 固定几类风险，不做规则编辑器；
- 配置全局/任务启用外部能力；
- 启用后低风险公开只读自动；其余需确认/拒绝；
- 策略判断是一个可替换接口，首期实现有限规则。

收益：实现小、可预测、符合 Local-first；不破坏体验；未来可扩展。
代价：首期不支持细粒度策略表达式（不需要）。
风险：工具元数据不准确 → 工具注册时必须声明风险类别，未知类别默认需确认/拒绝。

### 方案 B：完整多维权限策略引擎

收益：灵活。
代价：复杂、需要 UI 与审计、与首期需求不匹配；用户明确反对。**不采用。**

### 方案 C：只按工具名白名单，所有非白名单拒绝

收益：最简单。
代价：无法区分同一工具的只读/写入动作；已启用外部检索仍需逐次授权（退化成确认疲劳）。**不采用。**

## 决定

采用 **方案 A**。

### 1. 默认规则（固定，写入 `ToolAuthorizationPolicy` 实现）

| 操作类别 | 默认行为 | 说明 |
|---|---|---|
| 本地计算、格式转换、纯本地处理 | 自动允许 | 不触网；无外部副作用 |
| 低风险公开只读检索、公开知识查询 | **用户已启用相应外部检索能力后自动允许**（不逐次弹确认） | 启用方式：全局 `tools.external_retrieval_enabled=true`（默认 false）或任务级授权（Phase 2）；仍受数据最小化约束 |
| 写入/修改外部系统 | 需要用户确认 | 单次确认挑战（Panel） |
| 付费操作 | 需要用户确认 | 单次确认挑战；不自动续费/批量付费 |
| 发送隐私/敏感私人上下文到外部服务 | 需要明确授权；优先最小化/脱敏 | 高影响；不能凭 Host 自报同意；用 Panel 挑战或直接 Panel 操作（ADR-013） |
| 高影响、不可逆、长时、未知风险工具 | 需要确认或拒绝自动调用 | 未知工具默认拒绝自动；首次使用需确认 |
| Skill/PolicyPack 自行请求网络/文件/写入/付费权限 | 不允许 | 声明式 manifest 只是声明，不是授权凭证 |

- **一致性口径**：`tools.external_retrieval_enabled=false` 时 = 全部外部网络工具不可用（Local-first 默认）；设为 true 后 = 低风险公开只读查询**可以自动**（无逐次确认），但写入/付费/敏感外发/高影响仍按上表需要确认。两句话不矛盾：默认关闭的是“外部能力开关”，不是“每次调用都要确认”。

### 2. 接口（小型、可替换）

```text
ToolAuthorizationPolicy.decide(request) -> Decision
request: { tool_name, tool_risk_class, action_kind, data_sensitivity,
           workspace_id, task_id, external_retrieval_enabled,
           task_grant?, single_use_challenge? }
Decision: ALLOW | DENY | REQUIRE_CONFIRMATION
         + reason_code (e.g. LOCAL_ONLY, PUBLIC_READONLY_AUTO,
           EXTERNAL_DISABLED, WRITE_REQUIRES_CONFIRMATION,
           PAID_REQUIRES_CONFIRMATION, SENSITIVE_DATA_REQUIRES_CONFIRMATION,
           UNKNOWN_TOOL_DENY) + policy_version
```

- 首期实现：`DefaultToolAuthorizationPolicy` 按表判定；`tool_risk_class` 来自工具注册元数据（`readonly_public` / `local_only` / `write_external` / `paid` / `sensitive_egress` / `unknown`）。
- `tool_risk_class=unknown` → `REQUIRE_CONFIRMATION` 或拒绝自动（默认拒绝自动调用）。
- 首期外部工具执行本身不进入 Phase 1（`tools.external_retrieval_enabled=false` 默认；`askme_attach_evidence` 为 planned 工具，不注册）；接口与规则有单元测试；外部工具实现与授权 UI 在 Phase 2。
- 数据模型：Phase 1 不建 `external_calls`/`tool_grants` 表（见 ADR-016，放入 `0002_phase2.sql`）；任务级授权 Phase 2 使用 `tool_grants`；单次确认复用 `confirmation_challenges`（purpose 扩展在 Phase 2）。

### 3. 不做的事情

- 不实现通用多维权限规则编辑器；
- 不为每次低风险公开检索弹确认；
- 不把 Agent 的 tool call 当作授权；
- 不让 Skill/PolicyPack 自行授予网络/文件/写入/付费权限；
- 不因教学 Skill 默认可用就自动发送全部任务历史/敏感信息（Context Assembler 继续过滤）。

### 4. 未来扩展点

- 白名单/任务级覆盖/更细粒度策略通过替换 `ToolAuthorizationPolicy` 实现与新增表（`tool_grants`）扩展；
- 不改变现有工具契约与事件字段；
- 如改变默认规则或风险分类，写新 ADR 并更新测试。

## 影响

- 代码模块：`domain/tool_policy.py`（Phase 1 接口+默认策略+单测）、`adapters/tools`（Phase 2）。
- 数据模型：`external_calls` / `tool_grants` 延期到 Phase 2（`migrations/planned/0002_phase2.sql`）；Phase 1 配置键 `tools.external_retrieval_enabled=false`。
- API/协议：外部工具调用工具/附件证据工具 `planned`；Phase 1 MCP 不注册 `askme_attach_evidence`。
- 用户体验：启用外部检索后查询无需反复确认；写入/付费/敏感外发才确认。
- 安全/隐私：Local-first 默认无出站；敏感外发最小化；Skill/Policy 不授权。
- 迁移/兼容：Phase 2 表为新增，不改已有表。

## 测试与验收

- 单元测试（Phase 1）：六类操作 → 预期 ALLOW/DENY/REQUIRE_CONFIRMATION；未知工具不自动允许；外部检索关闭时公开只读也被拒（`EXTERNAL_DISABLED`）；启用后公开只读自动、写入/付费/敏感仍需确认；Skill/Policy manifest 无法改变决策；
- Phase 2：`external_calls` 审计、`tool_grants` 任务级授权、单次挑战、Prompt Injection（EC-16）、授权拒绝错误 `TOOL_NOT_AUTHORIZED`。

## Errata

- `tools.external_retrieval_enabled` (default `false`) exists in configuration, while external tool execution and the `external_calls` / `tool_grants` tables remain deferred to Phase 2 (`migrations/planned/0002_phase2.sql`). External evidence tools are planned and not exposed at runtime; the catalog has 33 contracts with 20 exposed tools.
- See `docs/architecture/security-model.md` and `docs/contracts/mcp-tools.md` for current authorization behavior.
