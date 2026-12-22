# ADR-013: 用户来源、转述与确认授权模型

- 状态：Accepted
- 日期：2026-12-18
- 负责人：Coding Agent（Phase 0 最终审查）
- 关联 SPEC 条款：§6.4、§11.5、§16.5、§17.2（EC-15、ST-002）
- 关联 TODO：B8、C10；最终审查指令 §2.1、§3
- 修订关系：取代 ADR-008 中 `source_kind` 单字段模型；修订 ADR-004 的高影响操作确认流程、ADR-010 的来源推导段。旧 ADR 保留原文，不覆盖历史。

## 背景与问题

Host Runtime 模式下，MCP Server 收到的是宿主 Agent 转发的工具调用。Server 通常无法独立读取宿主完整对话，也无法仅凭工具参数证明某段文本确实来自用户。因此：

- 不能把 Agent 传入的 `source=user` 或 `confirmed=true` 当作已独立验证的用户事实或授权；
- 用户直接通过 AskMe 面板操作、Host 转交用户回答、Host 报告用户已确认、模型推导、外部工具证据是**不同语义**，必须分开；
- 这些语义不能混成一个枚举字段，也不能与证据/可信度（verification）和操作授权（authorization）混用；
- 安全机制保护高风险操作，不能要求普通用户每答一题都去 Panel 二次确认。

## 决策驱动因素

- 产品要求：普通访谈保持自然对话；高风险操作必须用户可验证地确认；不增加日常摩擦。
- 事实约束：Host Runtime 下 Server 无法验证宿主对话原文。
- 安全/隐私：来源标签不能误导用户；Agent 不能伪造 Panel 用户身份；确认凭证不能跨操作重放。
- 迁移/兼容：数据模型/契约现在处于 Phase 0 修订期，无已部署数据；变更须登记在 CONFLICT_REGISTER 并同步 Schema/DDL/测试。

## 候选方案

### 方案 A：分离四类维度（采用）

1. **调用者/认证通道** `actor_type` + `source_channel`（Server 按认证通道设置，不可自报）：`PANEL_USER` / `CLI_USER` / `HOST_AGENT` / `TOOL_ADAPTER` / `SYSTEM`。
2. **内容来源身份** `origin_type`（Server 按通道 + 操作 + 内容校验推导）：
   - `PANEL_USER`：用户通过 AskMe 已认证面板直接提交/确认；
   - `HOST_REPORTED_USER_INPUT`：Host Agent 转交其所接收的用户回答（普通访谈回答）；
   - `HOST_REPORTED_CONSENT`：Host Agent 报告用户在对话中作出确认，但 Server 无独立确认凭证；
   - `AGENT_INFERENCE`：LLM/系统对回答的结构化推导；
   - `TOOL_EVIDENCE`：外部工具返回材料。
3. **内容形态** `content_form`：`VERBATIM_QUOTE` / `STRUCTURED_SUMMARY` / `INFERENCE` / `EXTERNAL_EXCERPT`（说明文本与来源的关系，避免把转述/推导标成原话）。
4. **核验/信任** `verification`（既有枚举）与 Evidence 四维状态：独立于来源。
5. **授权/确认** 通过操作记录 + `confirmation_challenges` 记录，不属于来源枚举；低风险自动/宿主转述允许，高风险必须 Panel 会话或 Server 验证的一次性挑战。

收益：语义准确；高风险不可被自报字段绕过；普通问答无额外 friction；字段可解释、可测试、可迁移。
代价：Schema/DDL/视图/事件需增加字段并替换旧 `source_kind`；需要明确哪些操作属于高影响。
风险：实现者误把 `HOST_REPORTED_CONSENT` 当作已验证 → 用 Server 规则与测试禁止用于高影响操作。

### 方案 B：保留单一 `source_kind` 枚举并在描述里区分

收益：改动小。
代价：继续混淆 origin/verification/authorization；高风险判断不可靠；违反最终审查 §3.2。**不采用。**

### 方案 C：要求所有回答都经 Panel 二次确认

收益：来源绝对可信。
代价：破坏自然对话体验；用户明确反对。**不采用。**

## 决定

采用 **方案 A**：

### 1. 各记录上的字段落点

| 记录 | 字段 | 允许值/规则 |
|---|---|---|
| Answer | `actor_type`（调用者） | `HOST_AGENT`（MCP）或 `PANEL_USER`（Panel） |
| Answer | `origin_type` | `HOST_REPORTED_USER_INPUT`（MCP）或 `PANEL_USER`（Panel）；不需用户额外确认 |
| InfoNodeVersion | `origin_type` | 5 值；由 Server 推导（见 §2），不接受请求自报 |
| InfoNodeVersion | `content_form` | `VERBATIM_QUOTE` / `STRUCTURED_SUMMARY` / `INFERENCE` / `EXTERNAL_EXCERPT` |
| InfoNodeVersion | `verification` | 既有枚举（独立） |
| TaskInfoReference | `activation_reason` | `AUTO_POLICY` / `PANEL_CONFIRMED` / `HOST_REPORTED_CONSENT` / `ANALYSIS_REVISION` / `IMPORTED` |
| ConfirmationChallenge | `purpose`,`target_type`,`target_id`,`operation_fingerprint`,`status`,`nonce_hash`,`expires_at`,`used_at` | 绑定具体操作/目标/有效期/一次性；仅 Panel 会话可批准；`used_at` 置位后不可复用 |
| Event | `actor_type` + `source_channel` + `confirmation_basis`（相关事件） | 记录“谁通过什么通道确认了什么”；payload 不含原文 |

`AnalysisDelta`、请求体不包含来源/确认字段；`additionalProperties=false` 拒绝自报 `source`/`confirmed`/`origin_type`。

### 2. `origin_type`/`content_form` 的 Server 推导规则

按优先级（对象为 InfoNodeVersion 提案）：

1. Panel 用户直接编辑/提交的节点内容 → `origin_type=PANEL_USER`，`content_form=STRUCTURED_SUMMARY`（若恰好逐字等于某 Answer 文本，可标 `VERBATIM_QUOTE`）。
2. `content` 是所引用 Answer 当前文本的逐字子串（忽略首尾空白）且 `source_refs` 含该 `answer:` → `origin_type` 取该 Answer 的 `origin_type`（`PANEL_USER` 或 `HOST_REPORTED_USER_INPUT`），`content_form=VERBATIM_QUOTE`。
3. `content` 是所引用 Evidence 引文的逐字子串（Phase 2 有 Evidence 时）→ `origin_type=TOOL_EVIDENCE`，`content_form=EXTERNAL_EXCERPT`。
4. 其余由 Host LLM 分析生成的节点 → `origin_type=AGENT_INFERENCE`，`content_form=STRUCTURED_SUMMARY`（摘要/整理）或 `INFERENCE`（推断）。
5. `HOST_REPORTED_CONSENT` 只用于用户确认类记录（事件/确认依据/经由 Host 转述的用户明确确认节点，Phase 2），不得由模型自动产生；**不得作为高风险操作的授权凭证**。
6. `USER_QUOTE`/`USER_CONFIRMED`/`SYSTEM_INFERRED`/`EXTERNAL_EVIDENCE`/`SYSTEM_ASSESSMENT` 旧 `source_kind` 值停止使用（映射记录在 CONFLICT_REGISTER）。

### 3. 授权强度分级（最小实现，不破坏日常体验）

| 类别 | 操作 | 授权/记录 |
|---|---|---|
| 普通访谈 | 创建任务、提交回答（含 Host 转交）、提交分析、选择/延后候选、暂停/恢复 | 允许 Host 直接执行；Answer 标 `HOST_REPORTED_USER_INPUT` 或 `PANEL_USER`；记录 actor/channel |
| 低风险、可逆任务内操作 | 普通 InfoNode 创建/版本追加（Phase 1 分析提交产生）、普通导出（不含原话） | 允许 Host 直接执行；来源按 §2 标注；记录 actor；无需逐次确认 |
| 需 Panel 直接确认（高影响） | 跨任务晋升 `WORKSPACE_REUSABLE`；敏感/`BELIEF`/`VALUE` 长期保存或启用；硬删除；向外部发送敏感私人上下文；付费/写入外部系统/不可逆/高影响；策略切换；导出含原始用户原话；收敛确认（Panel 或记录用户请求断言） | 不能仅凭 Host 自报 `confirmed=true`；使用 `confirmation_challenges`（Panel 会话批准）或 Panel 直接操作 |
| 外部工具 | 见 ADR-014 | 简化默认规则：启用公开只读检索后可自动；写入/付费/敏感/高影响需确认 |

### 4. 确认挑战（Confirmation Challenge）契约

- 创建：Host 调用高影响操作但无有效 `confirmation_challenge_id` → Server 创建 `confirmation_challenges`（`status=PENDING`，`purpose` 枚举，`target_type/target_id`，`operation_fingerprint = sha256(canonical(tool_name, workspace_id, task_id, purpose, target, normalized_action_params))`，`nonce_hash`，TTL 10 分钟），返回 `CONFIRMATION_REQUIRED`（或专用 `POLICY_SWITCH_REQUIRES_CONFIRM` 等）并带 `details.challenge_id`；**不改变目标状态**。
- 批准：只能由已认证 Panel 会话（`PANEL_USER`）在 `/api/v1/confirmations/{id}/approve` 操作；写 `ConfirmationChallengeResolved` 事件（含 purpose/target/fingerprint/decision/confirmation_basis=`PANEL_SESSION`，envelope actor=Panel 用户）。拒绝/过期分别写 REJECTED/EXPIRED。
- 消费：Host 重试高影响操作并带 `confirmation_challenge_id`；Server 校验：存在、`status=APPROVED`、`used_at IS NULL`、未过期、`purpose/target` 与当前请求一致、`operation_fingerprint` 与当前请求规范化指纹一致、workspace/task 一致。校验通过后在同一事务内置 `used_at`、`used_by_actor_type` 并执行操作；任何一项不匹配 → `FORBIDDEN` 或 `CONFIRMATION_REQUIRED`（不泄露敏感细节），不消费。
- 一次性：已使用/过期/目标不匹配的挑战不能再用；不得跨操作/跨版本/跨任务复用。
- 同时提交：Panel 直接执行与 Host 带挑战执行竞争同一操作时，按任务 revision/幂等规则只有一个生效，另一个返回 `STALE_REVISION`/`ALREADY_RESOLVED` 或条件不满足错误，不重复生效。
- Phase 1 实际使用场景：导出含原话（`askme_export_task(include_raw_quotes=true)`）需 Panel 挑战；`ENABLE_INFO_REFERENCE` 对敏感节点（Phase 2 工具）预留；`PROMOTE_INFO_NODE`/`SWITCH_POLICY`/硬删除/收敛在 Phase 2 实现。Todo 关联在 Phase 2（`todos.challenge_id`），Phase 1 只返回 `challenge_id`。

### 5. 测试要求（对应最终审查 §3.4）

- Agent 伪造 `source=PANEL_USER`/`origin_type`/`confirmed=true` 字段被 Schema 拒绝（`additionalProperties=false`）；
- Host 转交普通回答可保存，Answer.origin_type=`HOST_REPORTED_USER_INPUT`，UI/API 显示“来自宿主对话，由 Agent 转交”；
- Panel 直接提交的回答 origin_type=`PANEL_USER`；
- Host 自报确认不能单独完成高风险授权（`CONFIRMATION_REQUIRED`/`FORBIDDEN`）；
- Panel 确认凭证绑定 purpose/target/operation_fingerprint，不能跨操作复用；
- 过期、已使用、目标不匹配、指纹不匹配的挑战被拒绝；
- Panel 确认与 Host 同时提交幂等，只生效一次；
- 确认事件记录 actor/channel/challenge/target/fingerprint，payload 不含原文。

## 影响

- 代码模块：`domain/provenance.py`、`application/auth_service.py`、`application/confirmation_service.py`、各服务来源推导。
- 数据模型：`answers.origin_type`；`info_node_versions.origin_type/content_form`；`task_info_references.activation_reason`；`confirmation_challenges.operation_fingerprint/used_at/used_by_actor_type`（移除 `todo_id`，Phase 2 由 `todos.challenge_id` 关联）。
- Schema：`askme-common`、`context-packet`（origin_type/content_form），`domain-events` payload；`mcp-tools` 结果字段；`AnalysisDelta` 不变（仍拒绝未知字段）。
- API/协议：高影响操作错误码 `CONFIRMATION_REQUIRED`/`POLICY_SWITCH_REQUIRES_CONFIRM`；Panel 确认端点。
- 用户体验：普通问答零额外确认；高风险才出现 Panel 确认；来源标签清晰（Panel / Host 转交 / 系统推导 / 外部证据）。
- 安全/隐私：禁止 Agent 自报用户身份；确认挑战防重放；事件不含正文。
- 迁移/兼容：Phase 0 无已部署数据；DDL/Schema 同步更新，测试覆盖；旧 ADR 不改写，标注修订关系。

## 后续行动

- Phase 1：实现来源推导、确认挑战服务、导出原话的挑战流程、来源字段贯通与测试（见 `PHASE1_PLAN.md`）。
- Phase 2：Todo 关联、晋升/策略切换/硬删除/收敛确认、`HOST_REPORTED_CONSENT` 低风险流转。

## Errata

- Provenance (`origin_type`, `content_form`, `verification`), confirmation challenges, and raw-quote export confirmation are implemented in the current code; see `docs/architecture/security-model.md` and `docs/contracts/analysis-delta.md`.
- The MCP catalog keeps 33 contract tools with 20 exposed at runtime; planned Phase 2 tools are not registered; see `schemas/mcp-tools.v1.json` and `docs/contracts/mcp-tools.md`. The old `source_kind` field is retired (mapped to `origin_type` + `content_form`); see `schemas/askme-common.v1.schema.json`.
