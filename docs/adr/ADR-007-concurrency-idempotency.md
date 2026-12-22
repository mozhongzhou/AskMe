# ADR-007: 并发、乐观 revision 与幂等

- 状态：Accepted
- 日期：2026-12-18
- 负责人：Coding Agent（Phase 0）
- 关联 SPEC 条款：§11.3、§12.5、§19
- 关联 TODO：B7、C3

## 背景与问题

同一任务可能同时被 Host Agent（MCP）、Panel、CLI 修改；Host 中断后可能用相同请求重试。需要保证：重复请求不产生重复数据；并发写入不静默覆盖；多通道同时处理待办只有一次生效；失败重试可识别首次结果。

## 候选方案

### 方案 A：单写者 + 悲观锁（全局）

所有写操作排队，忽略客户端 revision。

收益：实现简单。
代价：客户端无法得知自己基于旧状态；冲突时会覆盖别人的修改（静默）。**不满足 SPEC。**

### 方案 B：乐观 revision + 每任务串行提交 + 幂等记录（采用）

- 每个 Task 有单调递增 `revision`；每次写请求必须带 `expected_revision`。
- daemon 内 SQLite 写事务用 `BEGIN IMMEDIATE` 串行；在事务内条件更新 `tasks.revision`，受影响行数为 0 即冲突。
- 幂等表保存首次响应，重复请求原样返回。

收益：不静默覆盖；实现简单；与 SQLite 单写者契合；幂等可恢复宿主重试。
代价：并发写会给后到者 `STALE_REVISION`，需客户端重读重试；需要清理幂等记录。
风险：幂等键误复用 —— 指纹校验与作用域约束缓解。

### 方案 C：每个聚合独立锁 + CRDT

收益：高并发。
代价：复杂度远超首期需求；冲突语义不适合访谈数据。**不采用。**

## 决定

采用 **方案 B**：

1. **Task.revision**：创建时为 1；所有改变任务领域状态的提交（`commit_initial_candidates`、`submit_answer`、`commit_analysis`、`select_candidates`、`defer_candidates`、`pause/resume`、`update_info_node`（含任务引用）、`set_info_reference_enabled`、`add_info_reference`、`promote_info_node`、`attach_evidence`、`create_stage_summary`、`request/confirm_convergence`、`switch_policy`、`abandon_analysis`）成功后 +1，并在同一事务写事件（`aggregate_revision` = 新值）。
   - 例外：`askme_export_task` 与 `askme_resolve_todo` 不改任务领域状态，**不递增 revision**；但仍要求 `expected_revision` 等于当前值以确认快照一致，响应中 `new_revision` 返回当前值。
2. **写请求前置校验**：`expected_revision == task.revision`；否则返回 `STALE_REVISION`（HTTP 409），`error.details.current_revision` 给出当前值，`retryable=true`。不得静默覆盖。
3. **`based_on_task_revision`**：`askme_submit_answer` 在同一事务保存 Answer 并创建 `PENDING` 的 Analysis，`Task.revision+1`，返回的 `new_revision` 即派生 Delta 必须使用的 `based_on_task_revision`。`askme_commit_analysis` 校验 `expected_revision == delta.based_on_task_revision == current revision`。期间任何其它写入都会使 commit 得到 `STALE_REVISION`，Host 必须重新读取 Context Packet 并重新分析（不得盲目重放旧 Delta）。
4. **幂等表** `idempotency_records(tool_name, idempotency_key)`：
   - 键作用域 =（工具名，幂等键）；同一幂等键换工具视为不同操作（但仍建议客户端全局唯一）。
   - `request_fingerprint` = 规范化 JSON（键排序、UTF-8、去除易变字段如 `request_id`）的 SHA-256。
   - 同键同指纹：不执行第二次，直接返回首次成功响应（重新包装 envelope，`replayed=true`、`notice.code="IDEMPOTENT_REPLAY"`）。
   - 同键不同指纹：返回 `IDEMPOTENCY_KEY_CONFLICT`（409），不执行。
   - 失败请求（`ok=false`）不写入幂等表（除非法请求本身成功记录了 `ANALYSIS_PENDING` 等业务状态）；只有已提交成功的结果可重放。分析校验失败不改业务状态，重试可用同一或新幂等键。
   - 幂等记录保存响应 JSON（可能含内容）；硬删除任务时删除对应记录（ADR-011）；保留期默认与任务同生命周期，可配置清理完成且超过 N 天的记录。
5. **并发场景**：
   - 两 Host 同时提交分析：一个成功，另一个 `STALE_REVISION`；后到者重读。
   - Host 提交分析 vs Panel 启停信息引用：后到者冲突；若 Panel 先成功，Host 的 `commit_analysis` 失败且 Answer 仍 `ANALYSIS_PENDING`；Host 重新取上下文重算。
   - 两通道同时处理同一 Todo：`UPDATE todos SET status=... WHERE id=? AND status='PENDING'` 条件更新；只有一个 `changes=1`；后到者返回 `ALREADY_RESOLVED` 并附首次结果（`details.first_result`）。过期 Todo 先按时间条件更新为 `EXPIRED` 再返回 `EXPIRED`（410）。
   - 同一 Answer 并发重复 `submit_answer`：第一请求保存并推进 revision；第二请求若同幂等键 → 重放；若不同键但旧 `expected_revision` → `STALE_REVISION`；若刷新 revision 后对同一问题重答 → 需要显式 `supersedes_answer_id` 且无 pending analysis，否则拒绝（`ANALYSIS_PENDING` 或 `INVALID_STATE_TRANSITION`）。
6. **唯一约束兜底**：一个任务最多一个 `ACTIVE` 问题（部分唯一索引）；一个任务最多一个当前策略绑定；每个 Answer 唯一 Analysis；`todos.idempotency_key UNIQUE`。
7. **不实现**多人协作、字段级合并、自动 rebase；冲突一律显式返回。

## 影响

- 代码模块：`application/tx.py`、`adapters/persistence/sqlite/idempotency.py`、各应用服务。
- 数据模型：`idempotency_records`、`tasks.revision`、`tasks.last_event_seq`、唯一索引。
- API/协议：错误码 `STALE_REVISION`、`IDEMPOTENCY_KEY_CONFLICT`、`ALREADY_RESOLVED`、`EXPIRED`；成功响应 `replayed`。
- 用户体验：冲突时 UI/Host 提示刷新并重试，不丢数据。
- 安全/隐私：幂等缓存含内容，纳入硬删除清单。
- 迁移/兼容：无历史数据。

## 测试与验收

- `EC-10` / `IT-003` 两客户端同时修改 → 一成功一 `STALE_REVISION`；
- 幂等重复调用测试：同键同指纹 `replayed=true`，结果一致且无新增事件/行；
- 同键不同指纹 `IDEMPOTENCY_KEY_CONFLICT`；
- `IT-002` Todo 幂等：两通道同时处理，后到 `ALREADY_RESOLVED` 并返回首次结果；
- 过期 Todo 返回 `EXPIRED`；
- 两 Host 并发提交分析测试；
- 刷新 revision 后对已答问题重复提交的拒绝/显式替代测试。

## 后续行动

- Phase 1：实现事务包装、revision 校验、幂等表与错误映射。
- Phase 2：幂等记录清理任务；Todo 过期调度。

## Errata

- The idempotency fingerprint-conflict error code is `IDEMPOTENCY_CONFLICT` (not `IDEMPOTENCY_KEY_CONFLICT`); see `src/askme/errors.py`.
- Active-question uniqueness is enforced per branch (`migrations/0003_p2_04_b6_index_switch.sql`), and multi-branch tasks can have several ACTIVE questions; see `docs/contracts/state-machines.md` and `docs/contracts/domain-model.md`.
- Todo tools (`askme_list_todos`, `askme_resolve_todo`) and their `ALREADY_RESOLVED` / `EXPIRED` outcomes remain planned catalog contracts and are not exposed at runtime; see `schemas/mcp-tools.v1.json`.
