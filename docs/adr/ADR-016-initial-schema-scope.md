# ADR-016: 初始迁移范围——28 张 Phase 1 表 + 8 张延期表

- 状态：Accepted
- 日期：2026-12-18
- 负责人：Coding Agent（Phase 0 最终审查）
- 关联 SPEC 条款：§10、§16.3、§18
- 关联 TODO：B5；最终审查指令 §5.1、§5.3
- 修订关系：修订 Phase 0 初版 `0001_init.sql`（37 表）。逐表审计已归档到本地历史目录；当前模型见 `docs/contracts/domain-model.md` 与 `migrations/`（见 Errata）。

## 背景与问题

初版 DDL 一次放入 37 张表，其中部分属于 Phase 2/后续（Todo 中心、外部工具、附件、收敛、硬删除墓碑、工作区设置），还有一张无独立生命周期的 `meta`。最终审查要求逐表论证：不机械删表，也不因“未来可能用”全部进入首期数据库；需要给出明确的初始迁移表集合与延期影响。

## 决策驱动因素

- Phase 1 纵向闭环实际需要：workspace/task/policy、候选/问题/回答、分析/尝试/运行记录、InfoNode 版本/引用/关系、冲突/前提检查、确认挑战（来源与高风险授权）、导出记录、事件/检查点/幂等、Panel 会话/配对。
- 延期表须在逻辑模型保留，并在未来以新增迁移加入，不破坏已有契约。
- 无已部署数据；Phase 0 可修订 `0001_init.sql`，但每项变化必须登记（CONFLICT_REGISTER / SCHEMA_INVENTORY）。

## 候选方案

### 方案 A：28 表初始 + 8 表延期 + `meta` 删除（采用）

- `0001_init.sql`：28 表（列定义见 DDL）。
- `migrations/planned/0002_phase2.sql`：8 表（`workspace_settings`, `evidences`, `stage_summaries`, `todos`, `external_calls`, `tool_grants`, `attachments`, `purged_objects`），Phase 1 迁移运行器不应用。
- `${meta}`：删除（`schema_migrations` 已承担 schema 版本记录；无独立生命周期）。

收益：初始库只含已实现/本期用到的表；未来迁移增量小且可验证（0002 可在 0001 上干净应用）；减少误用未实现表的风险。
代价：Phase 2 需要执行追加迁移（成本低）；部分 Phase 2 工具无法在 Phase 1 暴露（已按工具分级处理）。
风险：实现者误用延期表名 → 测试断言初始表集合，越界即失败。

### 方案 B：保留 37 表全部在 0001

收益：不用追加迁移。
代价：首期库存在未使用表，易被误当成已实现功能；违反最终审查“未来可能用到不能全放首期”的要求。
风险：状态/权限边界模糊。**不采用。**

### 方案 C：只建极简 10 表，其余全部丢弃

收益：最省。
代价：破坏核心数据模型（版本、事件、检查点、引用、确认挑战等），无法满足已确认不变量与后续迁移承诺。**不采用。**

## 决定

采用 **方案 A**：

| 类别 | 表 |
|---|---|
| 初始（28） | `schema_migrations`, `workspaces`, `tasks`, `task_settings`, `task_revisions`, `task_coverage`, `policy_bindings`, `candidate_sets`, `question_candidates`, `question_nodes`, `answers`, `answer_revisions`, `analyses`, `analysis_attempts`, `runtime_records`, `info_nodes`, `info_node_versions`, `task_info_references`, `info_relations`, `conflicts`, `premise_checks`, `confirmation_challenges`, `export_artifacts`, `events`, `checkpoints`, `idempotency_records`, `panel_sessions`, `pairing_codes` |
| 延期（8，`migrations/planned/0002_phase2.sql`） | `workspace_settings`, `evidences`, `stage_summaries`, `todos`, `external_calls`, `tool_grants`, `attachments`, `purged_objects` |
| 删除（1） | `meta` |

同时修订的列/约束（与 ADR-013/014 配套）：

1. `answers.origin_type` 新增（`PANEL_USER`/`HOST_REPORTED_USER_INPUT`）。
2. `info_node_versions` 的 `source_kind` 拆分为 `origin_type` + `content_form`（旧 `source_kind` 删除，映射见 CONFLICT_REGISTER C-01）。
3. `task_info_references.activation_reason` 改为 `AUTO_POLICY`/`PANEL_CONFIRMED`/`HOST_REPORTED_CONSENT`/`ANALYSIS_REVISION`/`IMPORTED`。
4. `confirmation_challenges` 增加 `operation_fingerprint`、`used_at`、`used_by_actor_type`；移除 `todo_id`（Phase 2 由 `todos.challenge_id` 关联）；增加 purposes `ENABLE_INFO_REFERENCE`、`EXPORT_RAW_QUOTES`。
5. Phase 1 规则：`AnalysisDelta.evidence_refs` 必须为空（`evidences` 表延期，外部工具未启用；非空返回 `REFERENCE_NOT_FOUND` 或 `TOOL_NOT_AUTHORIZED`，实现按 ADR-010 校验管道）；`workspace_reuse_proposal=REQUEST_USER_CONFIRMATION` 在 Phase 1 只记录在分析提案/返回结果（`promotion_todo_id=null`），不创建 Todo、不晋升（Todo Phase 2 实现）。
6. 迁移测试更新：`0001` 精确 28 表；`0002_phase2.sql` 在 `0001` 上可干净应用 → 36 表；`source_kind` 不存在。

## 影响

- 代码模块：`adapters/persistence/sqlite/migrations.py`（Phase 1 只跑 `migrations/*.sql`，忽略 `migrations/planned/`）。
- 数据模型/Schema：见上；`SCHEMA_INVENTORY.md` 逐表说明。
- API/协议：Phase 1 MCP 仅注册 13 个工具（`MCP_TOOL_INVENTORY.md`）；延期表对应工具标 `phase1_exposed=false`。
- 用户体验：无影响（未实现功能不伪装可用）。
- 安全/隐私：减少未使用表/权限面；确认挑战更严格。
- 迁移/兼容：未来 `0002` 为增量；Phase 0 无历史数据；旧文档已同步计数 28/8（见 CONFLICT_REGISTER C-06）。

## 测试与验收

- 契约测试：`test_migration_0001_initial_scope_and_planned_0002_applies`（28 表；8 表不在初始；0002 应用成功；触发器；来源/确认列）；
- 源码/Docs grep 无过时 “37 张表已建” 作为当前状态（历史审计表保留说明原 37）；
- Phase 1 `migrations.py` 忽略 `planned/` 的测试。

## Errata

- `migrations/0001_init.sql` remains the initial 28-table schema; subsequent migrations `0002`–`0013` add the current tables (branches, host bridge, work items, results, learning, review queue, and others). See `docs/architecture/storage-and-recovery.md` and `docs/contracts/domain-model.md`.
- Phase 0 documents and the v1.1 baseline package are historical and kept locally outside the public tree.
