# ADR-002: 存储、事件历史、检查点、事务与迁移

- 状态：Accepted
- 修订关系：术语与恢复承诺由 ADR-015 澄清；初始迁移范围由 ADR-016 修订（28 初始 + 8 延期，`meta` 删除）。
- 日期：2026-12-18
- 负责人：Coding Agent（Phase 0）
- 关联 SPEC 条款：§10.6、§12、§16、§19
- 关联 TODO：B4、B5、B6、B12

## 背景与问题

AskMe 需要本地优先、长期保存、可追溯、可恢复、可迁移的权威存储。需要同时满足：写入原子性、事件不复制敏感原文、检查点可重建、幂等与并发、迁移失败可回滚、删除请求能真正清理内容。同时仓库是绿地，没有既有 ORM 或数据库必须沿用。

## 决策驱动因素

- 产品要求：单用户本地部署；任务、信息节点、事件长期保留；跨 Host 恢复。
- 技术约束：Windows 11，单机文件系统；Python 标准库可用 SQLite 3.53；不引入外部服务。
- 安全/隐私：事件不保存敏感原文副本；删除能清理内容与衍生副本。
- 兼容性/迁移：schema version 必须显式；迁移前备份；失败不丢数据。

## 候选方案

### 方案 A：SQLite 状态投影 + 追加事件 + 检查点（采用）

- 当前状态表（任务、问题、回答、信息节点、引用、冲突、待办等）作为查询与交互投影。
- `events` 表追加式保存领域事件（只含结构 ID 与低敏状态）。
- `checkpoints` 表保存可恢复快照，减少重放成本。
- 迁移用顺序 SQL 文件，迁移前用 SQLite 备份 API 做快照。

收益：单文件、事务 ACID、无外部依赖；查询直接；事件审计与重建可行；删除边界清晰。
代价：需要自己写轻量仓储层与迁移运行器；SQLite 单写者约束需要显式处理。
风险：事件与投影不同步 —— 用同一事务写入 + 重建校验测试缓解。

### 方案 B：纯 Event Sourcing

状态只从事件折叠，不保存投影。

收益：历史唯一来源。
代价：查询复杂、性能差、迁移与删除难、实现成本高；首期不需要。
风险：事件 schema 演化影响所有读取路径。**不采用。**

### 方案 C：文档/JSON 文件存储

每个任务一个 JSON 文件。

收益：实现简单。
代价：事务、并发、索引、查询、部分写入都不可靠。
风险：数据损坏与丢更新。**不采用。**

### 方案 D：服务端数据库（PostgreSQL 等）

收益：并发与多用户扩展。
代价：与 Local-first 冲突，增加部署负担；首期单用户不需要。**不采用。**

## 决定

采用 **方案 A**。具体规则：

1. **数据库**：SQLite 单文件 `%USERPROFILE%\.askme\data\askme.db`。Python 标准库 `sqlite3`，不引入 ORM；SQL 显式、可审计。DDL 见 `migrations/0001_init.sql`（初始 28 张表，ADR-016）；延期的 8 张见 `migrations/planned/0002_phase2.sql`；原 37 表逐表审计见 `SCHEMA_INVENTORY.md`。
2. **连接参数**：`PRAGMA foreign_keys=ON`、`journal_mode=WAL`、`synchronous=FULL`、`busy_timeout=5000`。单 daemon 内单写连接 + 写事务串行化；读可用独立连接。
3. **事务边界**：
   - 所有写操作用 `BEGIN IMMEDIATE`；先做 revision 比较（`UPDATE tasks SET revision = revision + 1 WHERE id=? AND revision=?`，受影响行数必须为 1），再写投影与事件；全部成功才 `COMMIT`，失败整体回滚。
   - **事件与投影在同一事务提交**；不允许先写投影后补事件。
   - 每次提交分析（`AnalysisCommitted`）在同一事务内生成检查点（`checkpoints` 行）。
4. **事件**：
   - 字段见 `schemas/domain-events.v1.json` 的 `envelope_schema`；`events` 表有 `BEFORE UPDATE` / `BEFORE DELETE` 触发器，追加式不可改。
   - `task_seq` 为任务内单调递增序号，在写事务里由 `tasks.last_event_seq + 1` 分配；`aggregate_revision` 等于事件应用后的 `tasks.revision`。工作区级事件 `task_id`/`task_seq` 为 `NULL`。
   - `payload_json` 只允许事件目录中声明的字段（白名单）；禁止 `raw_text`、`content`、`quote`、`description` 等原文键（契约测试强制）。
   - 事件 `workspace_id`/`task_id` 不设外键：硬删除任务后留下仅含 ID 的最小墓碑事件。
5. **检查点**：
   - 每次分析提交生成一条：`task_revision`、`event_seq`（当时 `task_seq`）、`state_json`（结构投影快照）、`state_hash`、`checkpoint_seq`。
   - 重建算法：取最新检查点 → 按 `task_seq` 顺序折叠其后的任务事件（纯函数 reducer）→ 得到重建投影 → 与当前表投影比较；不一致报 `INTERNAL_INVARIANT_VIOLATION` 并写诊断日志，不继续修改相关数据。
6. **幂等**：`idempotency_records(tool_name, idempotency_key, request_fingerprint, response_json)`。同键同指纹返回首次结果（`replayed=true`）；同键不同指纹返回 `IDEMPOTENCY_KEY_CONFLICT`。详见 ADR-007。
7. **迁移**：
   - `migrations/NNNN_name.sql` 顺序执行；`schema_migrations` 记录 version、name、applied_at、sha256 checksum。
   - 启动时如发现未应用迁移：先 `sqlite3.Connection.backup()` 到 `%USERPROFILE%\.askme\backups\pre-migrate-<from>-to-<to>-<ts>.sqlite`，再在事务中依次应用；任何一步失败回滚并还原备份。
   - 迁移只前进；已应用迁移文件不可修改（校验 checksum 不符即拒绝启动）。
   - 产品契约版本（如 `analysis-delta 1.1`）与数据库 schema 版本分开记录。
8. **删除与保留**：见 ADR-011；硬删除清理内容表、附件、分析 delta/feedback、检查点、幂等缓存，保留最小墓碑事件（仅 ID + 时间）。
9. **备份**：`BackupService` 用 SQLite backup API 生成一致快照，附 `manifest.json`（应用版本、DB schema、附件清单、sha256），不包含会话令牌/配对码/agent token。

## 影响

- 代码模块：`adapters/persistence/sqlite`（db、migrations、repositories、tx）、`domain/events`、`application/recovery`。
- 数据模型：`migrations/0001_init.sql` 定义全部表与索引（含 `ux_question_one_active_per_task`、`ux_events_task_seq`、`ux_policy_bindings_current`、`todos.idempotency_key UNIQUE`）。
- API/协议：业务层不暴露 SQL；只通过应用服务与仓储接口访问。
- 用户体验：备份/恢复可验证；迁移前自动备份；重启后状态不丢。
- 安全/隐私：事件不承载内容；删除覆盖衍生副本；备份不含认证秘密。
- 迁移/兼容：未来表结构变化追加 `0002_*.sql`；不静默丢弃历史版本。

## 测试与验收

- `DT-006` 事件重放与状态投影一致（含检查点后折叠）；
- `EC-08` 大量事件分页/归档不破坏回放；
- `EC-09` Server 重启从投影/检查点恢复；
- `EC-10` 并发 revision 冲突不静默覆盖；
- 迁移测试：空库应用 `0001`；模拟失败回滚并验证备份不变；checksum 不一致拒绝启动；
- `EC-18` 删除任务清理内容、附件、幂等缓存、分析 delta 与检查点，事件仅保留 ID；
- 契约测试：`tests/contracts/test_phase0_contracts.py::test_migration_0001_applies_and_enforces_core_invariants`。

## 后续行动

- Phase 1：实现迁移运行器、仓储、事件存储、检查点生成与重建校验、幂等记录。
- Phase 2：备份/恢复 UI 与真实 restore 演练（C14）。

## Errata

- Migrations `0002`–`0013` add branches, host bridge/work items/results, auto-connect, questioning methods, opening work items, agent trace, multi-task sessions, default workspaces, question relations, learning states, strategy engines, and the review queue. `migrations/0001_init.sql` remains the initial 28-table schema.
- `ux_question_one_active_per_task` was replaced by a per-branch active-question uniqueness index in `migrations/0003_p2_04_b6_index_switch.sql`; state and invariants are documented in `docs/contracts/state-machines.md` and `docs/contracts/domain-model.md`.
- Backups are created before pending migrations; checkpoints and `askme doctor` verification are described in `docs/architecture/storage-and-recovery.md`.
