# ADR-008: InfoNode 作用域、版本链与 TaskInfoReference

- 状态：Accepted
- 修订关系：`source_kind` 单字段模型由 ADR-013 取代（拆分为 `origin_type` + `content_form`，核验/授权独立）；其余版本/作用域决定不变。
- 日期：2026-12-18
- 负责人：Coding Agent（Phase 0）
- 关联 SPEC 条款：§6.3–§6.6、§10.2–§10.5、§16.4
- 关联 TODO：B11、A1、A6、C5、C9

## 背景与问题

旧设计把 InfoNode 直接绑在单个 Task 上，导致跨任务复用、版本固定引用与 `task_id` 冲突。需要一套同时支持任务内分析、跨任务复用、显式晋升、不可变版本与任务级启停的模型，并明确来源推导、敏感度与删除语义。

## 决策驱动因素

- 产品要求：任务内信息可参与当前访谈；跨任务复用必须用户显式确认；修订不覆盖历史；旧任务引用固定版本。
- 数据约束：一个节点可有多来源、多版本；一个版本被多个任务引用。
- 隐私/权限：敏感信息、BELIEF/VALUE 更严格控制；外部证据不自动成为用户事实。
- 迁移：必须能支持后续版本增加节点类别/字段。

## 候选方案

### 方案 A：Workspace 级 InfoNode + 不可变 Version + TaskInfoReference（采用）

- `InfoNode` 属于 Workspace，含 `scope`（`TASK_LOCAL`/`WORKSPACE_REUSABLE`）、`kind`（不可变）、`sensitivity`、`current_version_id`。
- `InfoNodeVersion` 内容不可变，版本号递增；`source_kind`、`source_refs_json`、`verification`、`volatility`、`applicable_scope` 属于版本。
- `TaskInfoReference` 唯一键 `(task_id, info_node_id)`，固定指向 `info_node_version_id`，带 `activation_state`、`activation_reason`、`context_visible`。

收益：身份稳定；旧任务版本固定；支持跨任务；来源可追溯。
代价：需要额外的引用表与版本推进事件；查询需 join。
风险：当前任务里的节点更新后引用是否前进 —— 见下方明确规则。

### 方案 B：InfoNode 直接挂 Task（旧模型）

收益：简单。
代价：跨任务复用要复制；身份冲突；历史引用易漂移。**不符合 SPEC §10.2。**

### 方案 C：节点级全局版本号 + 任务快照副本

收益：查询简单。
代价：内容重复存储、删除与修订同步困难。**不采用。**

## 决定

采用 **方案 A**：

### 1. 作用域与晋升

- 由分析产生的节点初始 `scope = TASK_LOCAL`，`origin_task_id` 记录来源任务。
- **晋升**为 `WORKSPACE_REUSABLE` 只能由用户确认（Panel 直接操作，或 Host 带已批准 `confirmation_challenge_id`）。分析 Delta 的 `workspace_reuse_proposal=REQUEST_USER_CONFIRMATION` 只创建 Todo（`CONFIRM_NODE_PROMOTION`），不直接晋升。
- 跨任务引用（`askme_add_info_reference`）只能引用 `WORKSPACE_REUSABLE` 节点的具体版本；默认引用当前最新版本并在引用时固定。
- 任务删除对已晋升节点的影响是产品待定项（TODO A6）：通过配置 `product.deletion.promoted_info_survives_task_delete`（暂定 `true`）表达；Phase 1 不实现硬删除 UI，仅定义行为。

### 2. 版本链

- `InfoNode.kind` 创建后不可变；提案 `target_info_node_id` 只能修订版本，不能改变 `kind`（Server 拒绝，`SCHEMA_VIOLATION` / `INVALID_STATE_TRANSITION`）。
- 修订 = 追加新 `InfoNodeVersion`（`version_no = max+1`），同一事务更新 `current_version_id` 与 `updated_at`；旧版本行永不 UPDATE。
- `source_kind` 由 **Server 根据来源与通道推导**，不信任模型自报：
  1. Panel 用户编辑/确认 → `USER_CONFIRMED`；
  2. 内容是对所引用 Answer 当前文本的**逐字子串**且引用 answer → `USER_QUOTE`；
  3. 来源只引用 Evidence 且 `kind=FACT_CLAIM` → `EXTERNAL_EVIDENCE`；
  4. 其余由 Host 分析产生 → `SYSTEM_INFERRED`；
  5. `SYSTEM_ASSESSMENT` 用于前提检查/核验判断类记录，不用于普通节点正文。
- `verification` 默认：`FACT_CLAIM`/`ASSUMPTION`/`PREDICTION` 缺省为 `UNVERIFIED`；`BELIEF`/`VALUE`/`PREFERENCE` 缺省为 `NOT_APPLICABLE`；**禁止**缺省为 `VERIFIED`。
- `volatility` 缺省 `UNKNOWN`；`applicable_scope` 可为空。

### 3. TaskInfoReference 与版本固定

- 每个 Task 对每个 InfoNode 至多一条引用（唯一 `task_id, info_node_id`），引用固定一个 `info_node_version_id`。
- **本任务内**由分析提交产生的新版本：若该节点已在本任务有引用且引用指向 `base_version`（或任何版本），同一事务可把本任务引用推进到新版本，并记 `InfoReferenceVersionAdvanced(reason_code="ANALYSIS_REVISION")`。这只影响当前任务。
- **其它任务**的引用**绝不自动变化**；它们继续指向旧版本。
- 用户显式更新引用版本：`askme_update_info_node` 带 `advance_task_reference=true`（默认）或在 Panel 显式选择版本时推进，记 `InfoReferenceVersionAdvanced(reason_code="USER_UPDATE")`。
- 停用/启用只改本任务引用的 `activation_state`（`ACTIVE` ↔ `DISABLED`），不改节点、不改其它任务，不影响过去分析；事件 `InfoReferenceEnabled/Disabled`，并记录历史影响查询所需数据（由事件 + 分析引用推导）。
- 引用创建时 `activation_state` 的确定（`activation.policy` 见 ADR-012）：
  - 默认暂定策略 `recommended`：
    - 提案 `DO_NOT_ACTIVATE` → `DISABLED`（仍创建引用但不启用，便于 UI 列出）；
    - 提案 `ACTIVATE` 且 `sensitivity=NORMAL` 且 `kind ∈ {FACT_CLAIM, PREFERENCE, CONSTRAINT, CAPABILITY, UNKNOWN, PREDICTION}` 且 `source_refs` 含当前 Answer → `ACTIVE`（`AUTO_POLICY`）；
    - 其余（`SENSITIVE`/`HIGHLY_SENSITIVE`、`BELIEF`/`VALUE`、`ASSUMPTION`、`DERIVED_SUMMARY`、无直接回答依据）→ `PENDING_CONFIRMATION`；
  - 配置 `confirm_all`：全部 `PENDING_CONFIRMATION`；
  - 配置 `type_based`：按可配置类型表。
- `context_visible`：默认 `true`；`HIGHLY_SENSITIVE` 始终不可进入 Context Packet（即使开启）；`SENSITIVE` 默认不进入，必须由 Panel 用户显式设置 `context_visible=true` 才进入。
- 外部证据：`kind=FACT_CLAIM` 且来源为 `EXTERNAL_EVIDENCE` 的节点保持 `verification=UNVERIFIED` 直至评估；不得生成 `PREFERENCE`/`BELIEF`/`VALUE` 的用户事实断言（Server 拒绝 `EXTERNAL_EVIDENCE` 且 kind 为个人属性类的组合）。

### 4. 敏感度

- 分析提案 `sensitivity` 由模型建议；Server 只能**升级**不能自动降级：若节点已有 `SENSITIVE`/`HIGHLY_SENSITIVE`，新版本提案为 `NORMAL` 时保留原级别，除非 Panel 用户显式降级。
- `HIGHLY_SENSITIVE` 节点默认 `PENDING_CONFIRMATION`，不进上下文，跨任务不可提升（需额外确认）。

### 5. 跨任务合并

- 仅凭文本相似度静默合并 = 0 次；合并是用户确认操作（Phase 2）；Phase 1 不做自动合并。

## 影响

- 代码模块：`domain/info_node.py`、`application/info_service.py`、`application/analysis_commit.py`。
- 数据模型：`info_nodes`、`info_node_versions`、`task_info_references`、`info_relations`；索引 `ix_task_info_refs_node`。
- API/协议：`askme_update_info_node`、`askme_set_info_reference_enabled`、`askme_add_info_reference`、`askme_promote_info_node`；事件 `InfoNodeVersionCreated`、`InfoReferenceVersionAdvanced` 等。
- 用户体验：旧版本折叠显示“已被替代”；停用可查看历史影响；敏感节点有明确标记。
- 安全/隐私：敏感节点默认不进模型上下文；跨任务晋升需确认；删除规则见 ADR-011。
- 迁移/兼容：字段演进而非改表结构时可加 config/枚举扩展；涉及表结构按 ADR-002 迁移。

## 测试与验收

- `DT-001` InfoNode 与 InfoGainAnalysis 分离；
- `DT-002` 版本不可变（旧版本内容不变）；
- `DT-003` 引用固定版本（其它任务不随源更新变化）；
- `DT-004` 停用只影响未来；
- `DT-005` 来源可追溯（source_refs 解析）；
- `EC-14` 源版本更新后既有 Task 引用不变（跨任务）；当前任务推进有事件；
- 敏感节点不自动启用/不跨任务自动提升；
- 外部证据不生成用户偏好/事实断言（`FT-011`）；
- `BELIEF`/`VALUE` 缺省 `NOT_APPLICABLE`，不得被标成事实错误。

## 后续行动

- Phase 1：实现节点/版本/引用表与提交逻辑、默认启用策略配置。
- Phase 2：晋升/合并/影响视图 UI；时效重新确认 Todo。

## Errata

- Provenance fields (`origin_type`, `content_form`), sensitivity, verification, volatility, and applicable scope are derived/stored per version per ADR-013 and later migrations; speculative kinds never auto-activate.
- Workspace-reusable info nodes, promotion, and task references are exposed through panel endpoints; see `docs/contracts/domain-model.md`.
