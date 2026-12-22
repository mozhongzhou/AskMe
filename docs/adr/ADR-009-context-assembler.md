# ADR-009: Context Assembler 选区顺序、预算与敏感过滤

- 状态：Accepted
- 日期：2026-12-18
- 负责人：Coding Agent（Phase 0）
- 关联 SPEC 条款：§6.7、§9.5、§11.1
- 关联 TODO：B9、C10

## 背景与问题

宿主 LLM 每轮只需要有限、可追溯的上下文。完整 Task 历史、整个 Workspace 信息库、所有原始回答与 Agent 对话都不应默认注入：会造成成本、噪声、隐私外泄与旧信息污染。需要确定选区算法、优先级、预算、敏感节点过滤与输出契约。

## 候选方案

### 方案 A：确定性选区 + 预算 + 来源清单（采用）

按固定顺序取上下文，超出预算时按规则截断并在 `budgets.truncations` 记录；输出严格符合 `schemas/context-packet.v1.schema.json`。

收益：可预测、可测试、可追溯；成本可控；敏感信息有闸门。
代价：需要维护选区策略版本；某些长回答需要截断/摘要。
风险：选区顺序不当会漏掉关键冲突 —— 把开放冲突和当前答案置于高优先级。

### 方案 B：全量注入

收益：实现简单。
代价：违反 SPEC §6.7、§9.5；成本与隐私风险。**拒绝。**

### 方案 C：向量相似度检索

收益：长历史下召回更灵活。
代价：首期不需要、结果不可解释、可能召回敏感内容、难以做稳定测试。**不采用（可后置作为补充，不替代基础选区）。**

## 决定

采用 **方案 A**。Context Assembler 为纯函数式应用服务（除了读 DB），策略版本 `context_policy_version = "1.0"`。

### 1. 输入

`assemble(task_id, workspace_id, purpose, question_id?, config)`

- `purpose`：`turn`（默认）/ `analysis` / `initial` / `candidate_selection` / `convergence` / `stage_summary`。
- 只读，不改变 revision；`context_revision` 为本次生成的唯一 ID（`ctx_<uuid7 hex>`）。
- 读到的 `task_revision` 写入包头；调用方提交写操作时必须使用该 revision 作为 `expected_revision`。

### 2. 选区顺序（固定）

1. **任务头与策略**（必选）：`head_question`、`description`、`task_kind` + 来源、`main_axis`、`status`、当前 `PolicyBinding`（id/version/config_hash/config 摘要/focus_areas/possible_omissions/limitations）。
2. **当前轮状态与当前回答**：
   - 存在 `pending_analysis` 时：包含该 `Analysis`（`analysis_id`、`answer_id`、`question_id`、`exit_kind`、**完整 `raw_text`**、`content_quality`、`based_on_task_revision`、`analysis_status`、`last_error`）。这是分析所必需的用户输入。
   - 存在活跃问题：`active_question`（文本、`why_asked`、选项、激活时间）。
   - `queued_question_ids`。
3. **当前候选组**：`active_candidate_set_id` 对应候选与状态（若 `purpose` 或状态需要；`READY_FOR_SELECTION` 时包含）。默认只包含最新活跃候选组；未选候选不展开为问题。
4. **任务启用的 InfoNodeVersion**：所有 `TaskInfoReference` 满足 `activation_state='ACTIVE'` 且通过敏感过滤的版本，按 `updated_at DESC, info_node_id` 排序。每条带 `inclusion_reason="ENABLED_IN_TASK"`。`analysis` 目的下可额外包含本次分析新生成的未确认节点？不：分析提交前尚无新节点；提交后 Context Packet 读的是已提交版本。
5. **开放冲突**：`Conflict.status='OPEN'`（包含 `EXPLAINED_UNRESOLVED` 可选，按策略；默认 OPEN），且与当前任务/选中节点相关；最多 10 条。
6. **相关祖先回答摘要（不是原文）**：沿当前问题父链 + 最近回答，取最多 `context.max_recent_answer_summaries`（暂定默认 3）条；只包含 `answer_feedback.summary`（来自 `analyses.feedback_json`），并强制 `raw_text_included=false`。无摘要的旧回答不补原文。
7. **证据摘要**：被选中的信息节点/冲突/当前分析引用的 Evidence，按 `evidence_refs` 顺序；最多 `context.max_evidence`（暂定默认 5）；每条带 `trust="EXTERNAL_UNTRUSTED_DATA"`；只放 `quote_excerpt`（最多 1000 字符）与来源/时间/四维状态。
8. **近期事件摘要**：最近 `context.max_recent_events`（暂定默认 5）条**摘要化**事件（由事件目录映射为人类可读短句，只含 ID 与状态，不含 payload 内容）。
9. **相关待办**：本任务 `PENDING` 待办（最多 10），含 `prompt_summary`。
10. **覆盖情况**：`task_coverage` 的 `touched_areas`、`open_questions`。

### 3. 预算与截断

- 默认 `context.char_budget = 12000`（配置可改，最小 1000）；`used_chars` 为序列化后（去除 `budgets` 自身）的估算字符数。
- 预算不足时的截断顺序（从后往前）：证据 → 近期事件 → 祖先回答摘要 → 待办 → 冲突描述（截断为前 300 字并标记？当前 Schema 无截断标记，冲突不截断而是整项省略）→ 信息节点（按优先级保留，**`content_truncated`** 标记只对单条内容超 2000 字符截断；整条省略记入 `truncations`）。
- 必需区（任务头、策略、当前问题/当前回答）不得截断；若仍超预算，`used_chars` 如实记录并只对非必需区截断。
- 每次省略写到 `budgets.truncations[{section, omitted_count, reason}]`，`reason ∈ {BUDGET, SENSITIVITY, DISABLED, SUPERSEDED}`。
- `data_handling`：`contains_raw_user_text`（仅当包含 `pending_analysis.raw_text` 为 true）、`contains_sensitive_info`（是否包含 SENSITIVE 内容）、`excluded_sensitive_count`、`notice` 固定说明“Context Packet 会交给宿主 Agent 及其模型提供方”。

### 4. 敏感过滤

- `HIGHLY_SENSITIVE`：**永不进入** Context Packet（`reason=SENSITIVITY` 计数）。
- `SENSITIVE`：仅当对应 `TaskInfoReference.context_visible=true`（由 Panel 用户显式设置）才进入；默认不进入。
- `BELIEF`/`VALUE` 不因敏感度而特殊排除（按 sensitivity 规则），但跨任务入库需确认。
- 冲突/证据引用到被排除节点时：冲突仍可出现但 `node_refs` 标记为被排除? 简化：引用到不可见节点的冲突整项省略并记 `truncations(SENSITIVITY)`，避免泄漏内容。
- `pending_analysis.raw_text` 属于用户输入，按当前任务必要处理；若用户回答了敏感内容，仍必须让 Host LLM 分析；`data_handling.contains_raw_user_text=true` 提示外发。Skill/UI 应告知。

### 5. 可追溯与确定

- `source_refs` 列出本包引用的实体引用（`answer:...`、`info_version:...`、`evidence:...` 等，去重）。
- 同输入（同 task revision、同配置、同目的）产出的选区相同（除 `context_revision` 与 `generated_at` 外）；时间戳不作为排序唯一依据，排序加 ID 作为稳定次序。
- 不默认注入完整 Agent 对话；`RuntimeRecord.tool_call_refs` 才记录调用关联。

### 6. 输出契约

见 `schemas/context-packet.v1.schema.json`（必填字段齐全，数组可为空）。样例见 `examples/context-packet.valid.json`。

## 影响

- 代码模块：`application/context_assembler.py`、`schemas/context-packet.v1.schema.json`。
- 数据模型：读 `tasks`、`policy_bindings`、`questions`、`analyses`、`candidate_sets`、`task_info_references`、`info_node_versions`、`conflicts`、`evidences`、`events`、`todos`、`task_coverage`。
- API/协议：`askme_get_turn_context` 直接返回 Context Packet；`askme_get_task` 只返回概要。
- 用户体验：不把全部历史塞给模型；敏感节点默认不出现在外发上下文。
- 安全/隐私：Context Packet 是数据外发边界；`data_handling` 透明标注。
- 迁移/兼容：策略版本升级时 bump `context_policy_version`（当前 `1.0`）。

## 测试与验收

- Schema 契约测试：`tests/contracts/test_phase0_contracts.py::test_context_packet_valid_fixture`（已通过）；
- 选区测试：预算不足时截断顺序与 `truncations` 正确；必需区不截断；
- 敏感测试：`HIGHLY_SENSITIVE` 永不出现；`SENSITIVE` 未授权不出现，授权后出现；
- 不注入完整历史：构造 50 条回答与 50 个节点，验证只包含上限内条目；
- 确定性测试：同输入两次组装（忽略 id/时间）等价；
- `pending_analysis.raw_text` 出现在分析上下文，且 `contains_raw_user_text=true`；
- 无摘要的祖先回答不出现原文（`raw_text_included` 恒 false）。

## 后续行动

- Phase 1：实现 Context Assembler 与预算配置。
- Phase 2：补充冲突/证据相关性与更细的截断标记（如需要 bump schema）。

## Errata

- The Context Packet now includes `output_language`/`language_directive` (appended to opening, active question, pending analysis, and learning strategy instructions), `learning_strategy` (instruction, context_state, modifiers), branch/work item fields, `question_history`, `repeated_themes`, question relations, and conflicts.
- Additional budgets (`context.learning_strategy_instruction_budget`, `context.learning_context_state_budget`) and truncation records were added; see `docs/architecture/context-and-analysis.md`.
