# ADR-015: 存储与恢复语义统一（投影 + 审计事件 + 不可变版本 + 检查点）

- 状态：Accepted
- 日期：2026-12-18
- 负责人：Coding Agent（Phase 0 最终审查）
- 关联 SPEC 条款：§12、§16、§17.2
- 关联 TODO：B6、B12；最终审查指令 §6
- 修订关系：澄清/替代 ADR-002 与 ADR-011 中“重建投影/Event Sourcing/恢复承诺”的表述；核心存储方案（SQLite 状态表 + 事件 + 检查点）不变。

## 背景与问题

Phase 0 文档在使用“事件重放与状态投影一致”“检查点重建”等表述时，容易被误读为系统可仅凭审计事件无损重建全部内容；但事件 payload 按隐私要求不含用户原话/InfoNode 正文，纯事件无法还原内容。同时需要统一术语与恢复承诺，避免实现阶段把事件当内容备份或把内容塞进事件。

## 决策驱动因素

- 隐私：事件不得复制敏感原文；硬删除要彻底。
- 一致性：投影与事件必须同事务，不能出现事件成功但状态未更新。
- 可恢复性：本地备份恢复完整；检查点+事件验证/恢复结构状态；`doctor` 检查一致性。
- 成本与复杂度：首期不采用完整 Event Sourcing（不以此作为内容权威存储）。

## 候选方案

### 方案 A：事务化状态投影 + 追加式审计事件 + 不可变内容版本 + 检查点（采用）

- **权威内容与当前状态**：SQLite 规范化状态表 + 不可变内容版本表（如 `info_node_versions`）。
- **审计事件**：追加式记录发生什么、谁/什么通道触发、影响哪些实体/版本与必要状态元数据；不复制正文。
- **检查点**：记录某 revision/event_seq 的结构状态快照 + 校验摘要，用于恢复/校验。
- **投影**：当前状态表即投影，与事件同一事务更新；供查询/UI。

收益：隐私与一致性兼得；查询简单；恢复与校验清晰；事件 schema 演化可控。
代价：事件不能独立重建内容（明确限定恢复承诺）；需要维护投影 reducer（仅结构状态）。
风险：实现者把事件字段扩成内容 → 白名单与契约测试禁止。

### 方案 B：完整 Event Sourcing（事件携带全量内容/快照）

收益：理论上可完整重放。
代价：敏感内容在事件中无限复制、删除不可能彻底、存储成本高、schema 演化复杂；违反 SPEC 隐私要求。**不采用。**

### 方案 C：仅状态表 + 审计日志文件（无检查点/事件表）

收益：简单。
代价：审计与一致性验证弱；恢复依赖备份；无法验证状态变化链。**不采用。**

## 决定

采用 **方案 A**，统一术语与承诺：

### 1. 术语（全项目统一）

- 称 **“事务化状态投影（transactional state projection）”**；**不**称“完整 Event Sourcing”。
- **不可变内容版本**：`info_node_versions`、`answer_revisions` 等内容行只追加（版本不可变；逻辑替代由指针/事件表达）。
- **审计事件**：`events` 表，append-only，payload 白名单（见 `schemas/domain-events.v1.json`），只含 ID/状态/计数/枚举。
- **检查点**：`checkpoints` 表，保存结构化投影快照（task 指针/状态、问题/候选状态、启用引用版本集合、开放冲突 ID、覆盖摘要、`last_task_seq`）与 `state_hash`。

### 2. 事务要求

- 同一次业务状态变化：状态表 + 不可变版本 + 事件 + 幂等记录 + 必要检查点在同一 SQLite 事务中提交；失败整体回滚，不得留下“事件成功但投影未更新”或“投影更新缺事件”。
- LLM 调用与网络调用（Host/外部工具）不得置于 SQLite 写事务内。
- 写事务短小；单写连接 + `BEGIN IMMEDIATE` + 乐观 revision。

### 3. 恢复承诺（准确边界）

| 恢复方式 | 能恢复/验证什么 | 不能做什么 |
|---|---|---|
| 有效数据库备份恢复 | 恢复完整状态表、不可变版本、事件、检查点、附件（`attachments` Phase 2）到备份时刻 | 不能恢复备份之后的新数据；不包含运行时令牌/会话（需重新配对） |
| 检查点 + 后续事件折叠（结构 reducer） | 验证/恢复**检查点之后被事件覆盖的状态变化**（ID/状态/指针/启用集合等结构投影）；截断/损坏恢复时比对当前投影 | **不能**仅凭事件重建内容正文（事件不含正文）；内容以状态表/版本表为准 |
| `doctor --verify` | 检查实体版本链、投影、事件引用、序号连续性（task_seq）、检查点与投影一致性；发现不一致报 `INTERNAL_INVARIANT_VIOLATION` 并输出差异 | 不自动修复历史；不恢复已硬删除数据 |
| 已硬删除内容 | 内容表/版本/附件/缓存/导出文件删除；事件仅保留 ID 墓碑 | 无法从事件/墓碑恢复原文；不承诺撤回用户已下载导出副本 |

- **不得**宣称“仅凭事件即可无损重建所有原始内容”；事件是审计历史，不是内容备份。
- 事件折叠 reducer 只处理结构状态；若某事件仅引用 ID 而内容来自版本表，重建投影时可从表读取内容 ID 对应行校验存在性（内容不一致由 `doctor --verify` 报告）。

### 4. 检查点语义

- `commit_analysis` 成功时在同一事务生成检查点；`trigger ∈ {ANALYSIS_COMMITTED, MANUAL, PERIODIC}`。
- `state_json` 只存结构字段（不含用户原文/节点正文/冲突描述），`state_hash` 为规范化 JSON 的 SHA-256。
- 损坏检查点：可回退到更早检查点重放结构事件；仍不一致 → 记录并停止相关写入。

## 影响

- 代码模块：`application/recovery.py`（结构 reducer、doctor）、`adapters/persistence/sqlite/events.py`、`checkpoints.py`。
- 数据模型：不变（`events`/`checkpoints` 语义明晰；无字段新增）。
- API/协议：`doctor --verify` 输出；错误 `INTERNAL_INVARIANT_VIOLATION`。
- 用户体验：备份/恢复可预期；删除承诺准确。
- 安全/隐私：事件不含内容；恢复不依赖事件存原文。
- 迁移/兼容：文档术语修正，无数据迁移。

## 测试与验收（Phase 1）

- 事件与投影同事务：注入失败点 → 无半状态；
- 结构 reducer：检查点后事件折叠结果与当前投影一致；
- `doctor --verify`：正常通过；人为制造投影/事件不一致 → 报错；
- 损坏检查点回退更早检查点；
- 不将任何正文写入事件（白名单测试）；
- 硬删除后不能从事件恢复内容（Phase 2 硬删除测试）。

## Errata

- Recovery and consistency verification are implemented in `src/askme/application/recovery.py` (`checkpoints`, event/checkpoint consistency checks) and exposed through `askme doctor` (no separate `--verify` flag); see `docs/architecture/storage-and-recovery.md`.
- Events remain append-only with a payload whitelist (no raw answer text or info-node content); hard deletion and `purged_objects` remain planned Phase 2 work (`migrations/planned/0002_phase2.sql`).
