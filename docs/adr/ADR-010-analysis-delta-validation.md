# ADR-010: AnalysisDelta 校验、引用解析与 Schema 版本演化

- 状态：Accepted
- 修订关系：来源推导规则由 ADR-013 取代（`origin_type` + `content_form`）；`evidence_refs` 在 Phase 1 必须为空（ADR-016 延期 `evidences` 表）；Schema 校验管道不变。
- 日期：2026-12-18
- 负责人：Coding Agent（Phase 0）
- 关联 SPEC 条款：§11.4、§11.5、§19、附录 A/D
- 关联 TODO：B3、B10、C2、C5

## 背景与问题

Host LLM 提交的 `AnalysisDelta` 是提案，不是可信数据。它可能：不符合 JSON Schema、引用不存在/跨任务的对象、把模型推断冒充用户原话、创建敏感/冲突/候选违规、使用过期的 `based_on_task_revision`。Server 必须在任何写入前做确定性校验；无效 Delta 不得部分提交。还需要明确的 Schema 版本策略与模型输出修复/重试策略。

## 候选方案

### 方案 A：严格 Schema + 引用解析 + 业务校验管道（采用）

- 契约：`schemas/analysis-delta.v1.1.schema.json`（Draft 2020-12，`additionalProperties=false`，有长度/数量上限）。
- 校验分阶段：解析 → JSON Schema → 结构/引用解析 → 领域不变量与授权 → revision → 单事务提交。
- 引用采用带类型前缀的 `entity_ref`（`answer:<id>`、`proposal:<proposal_id>` 等）。

收益：错误定位清晰（字段路径）；不信任模型自报；新增节点可在同一 Delta 内被引用；可测试。
代价：模型需严格按 Schema 输出；错误路径需要 Skill 指导修复。
风险：模型多次输出非法 —— 限制重试次数并保留 Answer，不伪装成功。

### 方案 B：宽松解析 + 服务端猜测修补

收益：模型成功率高。
代价：语义被服务端篡改，不可审计；可能把推断变成事实。**拒绝。**

### 方案 C：让模型直接调用细粒度 CRUD 工具

收益：无需 Delta。
代价：非原子、易产生部分状态、违反“LLM 不直接写库/事务提交”不变量。**拒绝。**

## 决定

采用 **方案 A**。

### 1. 契约文件与版本

- 当前：`analysis-delta.v1.1.schema.json`（`schema_version="1.1"`）。
- 破坏性变更（删除字段、改类型/枚举、改必填）必须 bump 版本（`v1.2` 或 `v2.x`），旧版本在兼容窗口内继续支持（至少覆盖当前版本与前一 minor；实际窗口在发布说明中写明）。
- 非破坏性新增可选字段可在同版本追加并更新 Schema `$id`? **不**：Schema 文件带版本号，任何变更都复制新文件并 bump；详情写 `CHANGELOG.md`。
- Server 只接受白名单内的 `schema_version`；未知版本返回 `SCHEMA_VIOLATION`（path `/schema_version`）。
- 契约样例与测试在 `examples/` 与 `tests/contracts/`。

### 2. 校验管道（`commit_analysis`）

1. **工具层**：`askme_commit_analysis` 入参 Schema 校验（`workspace_id/task_id/expected_revision/idempotency_key/delta`）；`delta.task_id == task_id`；`delta.based_on_task_revision == expected_revision == task.revision`（否则 `STALE_REVISION`）。
2. **JSON Schema**：对 `delta` 用法 Draft 2020-12 校验；错误返回 `SCHEMA_VIOLATION` 或 `MISSING_FIELD`，`error.path` 精确到 JSON Pointer（如 `/candidate_set/candidates/1/why_asked/helps_with`），`details.errors[]` 最多返回前 10 条结构化错误；**不写入任何业务表**。
3. **Analysis 状态**：该 `answer_id` 属于该 task；Analysis 存在且状态 `PENDING`（或重试时仍 `PENDING`）；若已 `COMMITTED` → `INVALID_STATE_TRANSITION`（details 给 `candidate_set_id`、`analysis_id`）；`FAILED` 需重新打开（Phase 2 `abandon` 反向流程）。
4. **引用解析**：按 `$defs/entity_ref` 语法解析：
   - `proposal:<proposal_id>`：解析到当前 Delta 的 `info_node_proposals[proposal_id]`；必须存在且唯一，否则 `REFERENCE_NOT_FOUND`（path 指向引用处）。
   - `info_node:<id>`：节点存在、属于同一 workspace；仅用于 `target_info_node_id` 之外的引用场景需指向当前版本（若需要固定版本，用 `info_version:`）。
   - `info_version:<id>`：版本存在且属于同一 workspace；跨任务引用仅允许 `WORKSPACE_REUSABLE` 节点或本任务已有引用。
   - `answer:<id>` / `answer_revision:<id>`：属于当前任务（当前 Answer 或该任务历史 Answer）；跨任务 Answer 引用拒绝。
   - `evidence:<id>`：存在且属于当前任务（`evidences.task_id == task_id`）或显式附加到任务的 workspace 证据；不允许跨 workspace。
   - `question:<id>` / `conflict:<id>`：属于当前任务。
   - `proposal:` 不得在 `evidence_refs` 中出现（`evidence_refs` 只接受已保存 `evd_*` ID）。
   - 所有引用解析成内部 canonical `(type, id)` 后再落库；事件/关系表只存解析后的 ID。
5. **字段与语义规则**：
   - `info_node_proposals`：`proposal_id` 在本 Delta 内唯一；`target_info_node_id` 为 null 表示新建；非 null 时节点存在、属于本 workspace、`kind` 与提案一致（`kind` 不可变）、`sensitivity` 不可自动降级；新建节点 `source_refs` 至少一条；修订节点至少有 `source_refs` 且可追溯到 Answer/Evidence/已有版本。
   - `kind` 与来源一致性：`PREFERENCE`/`BELIEF`/`VALUE`/`IDENTITY_STABLE` 不能以 `EXTERNAL_EVIDENCE` 为唯一来源（`SCHEMA_VIOLATION` 或 `FORBIDDEN`? 用 `SCHEMA_VIOLATION` path 对应项）。
   - `USER_QUOTE` 不来自模型自报：由 Server 推导（逐字子串校验）；模型只能产生 `SYSTEM_INFERRED`/`EXTERNAL_EVIDENCE` 节点。
   - `verification` 缺省按 ADR-008；不得缺省为 `VERIFIED`。
   - `task_activation_proposal` 按 ADR-008 策略钳制（只能被 Server 降级，不能被模型提权）。
   - `workspace_reuse_proposal`：`REQUEST_USER_CONFIRMATION` 只创建 Todo `CONFIRM_NODE_PROMOTION`；绝不直接晋升。
   - `relations`：`from_ref`/`to_ref` 必须解析到允许的类型（info version/proposal/answer/evidence）；关系对象不能自环（可校验 from!=to 解析后）；`support_level` 缺省 null。
   - `conflict_proposals`：`node_refs` 至少解析出 2 个**不同**对象；`conflict_kind` 合法；同任务内已存在相同（排序后 node_refs + kind）的 `OPEN` 冲突则复用已有，不重复创建（记录在 `details.deduplicated=true`）。
   - `premise_checks`：`status` 合法；每条记录持久化。
   - `coverage_update`：合并/覆盖 `task_coverage`（以最新一次为准：`touched_areas` 与 `open_questions` 取本 Delta 的集合；历史保留在 analyses.coverage_json 与事件里）。
   - `candidate_set`：`generation_mode` 缺省 `brainstorm`；候选数必须在配置的 `[product.candidates.brainstorm_min, product.candidates.brainstorm_max]` 内（暂定 2–4），Schema 上限 8；规范化文本（去首尾空白、压缩空白、大小写? 中文无大小写）不得重复；`why_asked` 三要素非空；`options` ≤5；Server 为候选生成新的 `cand_*` ID 与 `cset_*` ID（忽略模型传入的 `set_id` 用于持久化，但可记录在 `analyses.delta_json`）。
   - `evidence_refs`：每个 ID 存在且属于任务；若为空允许。
   - `answer_feedback.summary` 必填（可空串但不建议）；服务器记录到 `analyses.feedback_json`。
6. **空回答规则（EC-01）**：若 Answer `content_quality != SUBSTANTIVE`（空或纯标点），`info_node_proposals` 必须为空（路径 `/info_node_proposals` 报 `SCHEMA_VIOLATION`，message 明确“空回答不能产生信息节点”）；仍允许 `candidate_set`、`coverage_update`、`answer_feedback` 等。
7. **授权/通道**：`workspace_reuse_proposal` 不能直接提升；`sensitivity` 提升可自动，降低需用户；任何试图通过字段伪造用户身份/确认（如自报 `source_kind`、`user_confirmed=true`）在 Schema 中不存在，Server 也不接受额外字段（`additionalProperties=false`）。
8. **原子提交**：见 `HOST_RUNTIME_RECOVERY.md` 与 ADR-002；校验全部通过后单事务写入；任何失败回滚，不留下部分节点/候选/事件。失败时记录 `analysis_attempts`（outcome=`REJECTED`, error_code/path/message, attempt_no+1, 幂等键）并在**独立小事务**写 `AnalysisAttemptRejected` 事件（不改变 Task.revision、不改变 Analysis 状态；用于审计/恢复）。答案仍为 `ANALYSIS_PENDING`，`last_error` 更新。
9. **修复/重试策略**：Host Skill 指引：收到 `SCHEMA_VIOLATION`/`REFERENCE_NOT_FOUND` 时按 `path` 修正并重试；同一 Answer 默认**最多 2 次修复重试**（`analysis.max_repair_attempts=2`，可配）；之后返回 `ANALYSIS_OUTPUT_INVALID` 或保持 `ANALYSIS_PENDING` 并展示错误，Answer 保留，可换 Host/稍后重试。每次重试使用新的 `idempotency_key`（内容不同）；同幂等键同请求重放。
10. **模型自报 confidence**：Schema 不接受；证据状态、影响等级、任务启用状态分开表达（D-017/术语映射）。

### 3. 引用语法（统一）

```text
proposal:<proposal_id>      当前 Delta 内的 info_node_proposal
info_node:<node_id>         InfoNode（稳定 ID）
info_version:<version_id>   InfoNodeVersion（不可变）
answer:<answer_id>          Answer（同一任务）
answer_revision:<id>        AnswerRevision（同一任务）
evidence:<evidence_id>      Evidence（同一任务/附加到任务）
question:<question_id>      QuestionNode（同一任务）
conflict:<conflict_id>      Conflict（同一任务）
todo:<todo_id>              Todo
event:<event_id>            事件
task:<task_id>              仅用于初始候选/任务级引用（如 source_refs 可空）
```

`target_info_node_id` 是裸 `node_*` ID，不是 `entity_ref`。

### 4. 错误反馈示例

```json
{
  "code": "SCHEMA_VIOLATION",
  "path": "/candidate_set/candidates/0/why_asked/helps_with",
  "message": "必填字段缺失或不符合约束",
  "retryable": true,
  "details": {"errors": ["'/candidate_set/candidates/0/why_asked': 'helps_with' is a required property"]}
}
```

## 影响

- 代码模块：`application/analysis_commit.py`、`domain/refs.py`、`domain/validation.py`、`schemas/analysis-delta.v1.1.schema.json`。
- 数据模型：`analyses`（delta_json/feedback/coverage/last_error）、`analysis_attempts`、`premise_checks`、`conflicts`、`info_nodes` 等。
- API/协议：`askme_commit_analysis` 输入 `delta` 引用；错误信封带 path。
- 用户体验：反馈可定位；无效输出不会污染数据；空回答不会凭空生成节点。
- 安全/隐私：`additionalProperties=false` 与引用校验阻止跨任务/跨 workspace 读取；模型输出不可自报用户确认。
- 迁移/兼容：Schema 版本号显式；Server 支持版本列表；旧 Task 的 `analyses.delta_schema_version` 保留。

## 测试与验收

- 契约：合法/非法 fixture（`tests/contracts/test_phase0_contracts.py`）；Schema 元校验；
- 引用解析：proposal 内互引、未知引用、跨任务引用、裸 URL 拒绝；
- 空回答不得产生 InfoNode（`EC-01`）；
- 重复候选文本拒绝、超数量拒绝、缺 `why_asked` 拒绝；
- 无效 Delta 不部分提交：数据库行数与 revision 不变；
- `STALE_REVISION` 与 `based_on_task_revision` 不匹配拒绝；
- 重试：同一修复重试成功；同键重放 `replayed=true`；同键异指纹 `IDEMPOTENCY_KEY_CONFLICT`；
- 分析失败后 Answer 保留、可恢复（`EC-12`/`EC-13`）。

## 后续行动

- Phase 1：实现校验管道、引用解析、提交服务与测试。
- Phase 2：加入分析质量夹具与跨模型评测（C2/C4）。

## Errata

- The current schema is `schemas/analysis-delta.v1.1.schema.json` with tightened patterns and optional `question_relations`, `work_item_id`, branch/question revisions, and learning `strategy_signal`; see `docs/contracts/analysis-delta.md`.
- Validation now also enforces the single `DERIVED_SUMMARY` rule, `SKIP`/`UNSURE`/`DONT_UNDERSTAND` semantics, candidate duplicate/option rules, and provenance derivation.
