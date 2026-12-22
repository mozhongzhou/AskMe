# ADR-011: 事件隐私、删除与备份边界

- 状态：Accepted
- 修订关系：恢复/事件语义由 ADR-015 统一；`purged_objects` 延期到 Phase 2 迁移（ADR-016）；删除边界原则不变。
- 日期：2026-12-18
- 负责人：Coding Agent（Phase 0）
- 关联 SPEC 条款：§10.6、§16.2、§16.4、§17.2 EC-18
- 关联 TODO：B12、A8、C14

## 背景与问题

事件历史追加式保存，但“追加不等于所有内容永久不可删除”。若事件复制用户原话、InfoNode 正文、反馈摘要，则硬删除无法真正清理；若保留内容哈希，也可能被用于确认敏感文本。需要定义：哪些数据进事件、删除哪些表/文件、备份如何处理、用户如何被告知。

## 候选方案

### 方案 A：事件只存结构 ID + 删除清单 + 最小墓碑（采用）

- 事件 payload 白名单（`schemas/domain-events.v1.json`），禁止原文/正文/摘要键。
- 硬删除清理所有内容表、衍生缓存、附件与检查点；事件保留仅 ID 的墓碑。
- 备份 manifest 排除认证秘密；备份保留策略向用户公示。

收益：删除可信；审计仍保留结构历史；事件 schema 稳定。
代价：事件本身不能直接展示内容，需要 join 内容表；删除后某些事件引用悬空（明确允许为墓碑）。
风险：开发者误加内容字段 —— 契约测试检查禁止键。

### 方案 B：事件保存完整快照内容

收益：过程回放自足。
代价：敏感数据无限复制；删除不可能彻底。**拒绝。**

### 方案 C：删除时物理删除相关事件

收益：彻底。
代价：破坏 append-only 与审计连续性；不同任务事件关联复杂。**不采用（除整库清空）。**

## 决定

采用 **方案 A**：

### 1. 事件 payload 白名单

- 唯一权威：`schemas/domain-events.v1.json` 的 `event_types[*].allowed`。契约测试检查禁止键集合（`raw_text`、`content`、`quote`、`title`、`url`、`description`、`summary`、`text`、`message`、`delta`、`notes` 等）。
- 允许出现码/枚举/布尔/计数/ID/数组 ID/时间为字符串；不得出现自由文本内容。
- `AnalysisCommitted` 只记录 `analysis_id`、`answer_id`、创建出的 ID 列表、`candidate_set_id`、`checkpoint_id`、`runtime_record_id`；不记录反馈文本或节点正文。
- `AnswerSubmitted` 记录 `answer_id`、`question_id`、`exit_kind`、`content_quality`、`has_text`、`analysis_id`；不记录 `raw_text`。
- 事件中的 `actor_id` 可为不透明会话/主机标识，不含令牌或邮箱等不必要 PII。

### 2. 删除级别

| 级别 | 动作 | 可恢复 | 范围 |
|---|---|---|---|
| 停用 | `TaskInfoReference.activation_state=DISABLED` | 是 | 只影响未来上下文 |
| 归档 | `Task.status=ARCHIVED` | 是 | 保留全部内容与历史 |
| 软删除 | `deleted_at` 标记（任务/节点/答案） | 是（UI 可恢复） | 默认查询隐藏；数据保留 |
| 硬删除（彻底删除） | 二次确认 + 清理内容/附件/衍生副本 + 墓碑 | 否 | 见下方清单 |

- 硬删除必须 `HARD_DELETE_REQUIRES_CONFIRM`：仅 CLI/Panel 可用，需二次确认；不使用 MCP 工具暴露。
- 不允许“只 UI 隐藏”；软删除必须可被用户主动触发硬删除。

### 3. 硬删除清单（以任务为例）

在同一事务（或分步可恢复的作业）中：
1. 删除 `task` 关联内容表：`answer_revisions`、`premise_checks`、`conflicts`、`info_relations`（task_id 过滤）、`evidences`（task_id 过滤）、`stage_summaries`、`export_artifacts`（同时删除 `exports/` 下文件）、`attachments`（仅本任务且无其他引用的 blob，按 sha256 引用计数）、`todos`、`confirmation_challenges`、`candidate_sets`/`question_candidates`/`question_nodes`、`analyses`、`analysis_attempts`、`runtime_records`、`checkpoints`、`task_coverage`、`task_settings`、`policy_bindings`、`task_revisions`、`tasks`。
2. 清理本任务的 `idempotency_records`（响应 JSON 可能含候选/节点内容）与 `external_calls`/`tool_grants`（task 级）。
3. 本任务的 `TASK_LOCAL` InfoNode 及其版本/引用一并删除；`WORKSPACE_REUSABLE` 节点保留与否由配置 `product.deletion.promoted_info_survives_task_delete`（暂定 `true`）决定；若删除，需检查其它任务引用（有引用则保留或要求用户处理，不能破坏引用完整性）。
4. 事件：**保留**（append-only）；事件 payload 仅 ID，已无内容；若事件表包含 `source_ref` 等引用字符串可保留（不含正文）。不得在墓碑保存内容哈希/加密副本。
5. 写入 `purged_objects(id, workspace_id, object_type, object_id, purged_at, method)` 与 `TaskPurged` 事件（task_id 指向已删任务，仅 ID）。**不保存内容哈希**。
6. 若触发点是 `Answer`/`InfoNode` 硬删，按同思路清理对应 `answer_revisions`、`analyses`（该 answer 的分析与 attempts）、`premise_checks`、引用该版本的关系/冲突/引用（删除或按策略保留其他对象，冲突需同步处理）；删除后其它引用完整性检查失败则整单回滚并返回错误。

### 4. 附件与导出

- 附件按内容 sha256 命名存于 `attachments/<前两位>/<sha256>`；删除时仅当无其它 `attachments` 行引用同一 sha256 才删 blob。
- 已下载到用户本地的导出文件无法追回；UI 在导出与删除说明中明确告知。`exports/` 内由 AskMe 生成的文件在任务硬删时删除。
- 备份中的旧副本：见下节告知与保留策略。

### 5. 备份与恢复

- 备份内容：`askme.db` 一致快照（SQLite backup API）+ 所需附件 + `manifest.json`（app version、db schema、contract schema 版本、文件清单与 sha256、创建时间）。
- **不包含**：`runtime/` 令牌、`panel_sessions`、`pairing_codes`、`confirmation_challenges` 的 nonce 哈希?（nonce 非秘密但可清空）、daemon 日志。
- 备份保留：默认保留最近 7 份本地备份（可配），旧备份按轮转删除。硬删除不会追溯清理既有备份；UI/CLI 必须说明“旧备份在轮转前仍含被删数据”，并提供 `askme backup purge`（删除所有备份）选项。
- 恢复：先备份当前状态 → 校验 manifest 与引用完整性 → 失败不覆盖当前数据；恢复成功后需重新配对（会话不恢复）并运行重建校验（`EC-09`）。真实 restore 演练纳入 Phase 2（C14）。

### 6. 日志

- 日志只记录事件类型、ID、错误码、耗时、请求 ID；不记录 `raw_text`、节点内容、令牌、配对码、Cookie、Authorization 头。
- 错误消息中的 HTML/控制字符转义；调试日志默认关闭。

## 影响

- 代码模块：`application/privacy_service.py`、`application/backup_service.py`、`adapters/persistence/sqlite`、`domain/events/payload_rules.py`。
- 数据模型：`purged_objects`；各表 `deleted_at`；事件目录白名单。
- API/协议：硬删除仅 Panel/CLI 端点；导出/删除说明文案。
- 用户体验：删除真正生效；备份边界透明。
- 安全/隐私：不保留内容哈希/副本；认证秘密不进备份。
- 迁移/兼容：删除不追溯旧导出；备份 schema version 校验。

## 测试与验收

- `EC-18` 删除含敏感内容任务：内容表、附件、幂等记录、检查点清理；事件仅剩 ID 墓碑；无内容哈希可恢复；
- 事件 payload 白名单测试（已通过）；
- 备份 manifest 不含敏感秘密；恢复失败不覆盖现有 DB；恢复后重建校验通过；
- 软删/恢复/硬删权限测试（Agent 不能触发硬删）；
- 导出下载鉴权与路径穿越测试。

## 后续行动

- Phase 1：实现软删除标记、事件白名单写入器、备份基础函数。
- Phase 2：硬删除端点、备份/恢复 UI、真实 restore 演练、备份轮转/清理命令。

## Errata

- Export artifacts and result artifacts have their own storage; deleting a task from the panel is a soft delete (`deleted_at`, status `ARCHIVED`) and does not automatically purge rows or files. See `docs/architecture/storage-and-recovery.md` and `docs/user-guide/data-and-privacy.md`.
- Event payload whitelist remains enforced by `schemas/domain-events.v1.json`; raw answer text and info content are excluded.
