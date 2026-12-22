# ADR-001: Host-first Runtime（推理运行时与核心分离）

- 状态：Accepted
- 日期：2026-12-18
- 负责人：Coding Agent（Phase 0）
- 关联 SPEC 条款：§2.4、§2.5、§11.1、§11.6、§19
- 关联 TODO：B3、C1、C2

## 背景与问题

AskMe 的核心工作包含语义理解、信息增益分析、前提检查与候选问题生成，都需要 LLM 推理。产品已确认（D-003）首期借用宿主 Agent 的 LLM，不要求用户再配置模型 API；同时（D-004）预留 Managed Runtime 但不实现。MCP 的 `sampling` 在 2026-07-28 规范中已弃用，不能作为通用 LLM 回调。于是需要明确：谁负责推理、Server 负责什么、未来如何替换推理提供方。

## 决策驱动因素

- 产品要求：不增加第二套模型配置；同一任务可跨 Host 继续；访谈质量由 Core 的规则与契约保障，而不是绑定某个模型。
- 技术约束：MCP Server 无法强制宿主遵循流程；模型输出必须视为**不可信提案**。
- 安全/隐私：模型可能读到的上下文必须受 Context Assembler 与敏感策略控制。
- 兼容性/迁移：Managed Runtime 后置，但接口不能把 Host 逻辑写死在领域层或 MCP 层。

## 候选方案

### 方案 A：Host-first + Runtime 抽象（采用）

Server 只持有权威状态并提供工具契约；宿主 LLM 在工具调用之间完成推理并提交结构化提案；代码中定义 `ReasoningRuntime` 元数据接口与适配边界，首期只实现 Host 协作契约。

收益：不要求第二套模型；接入成本低；跨 Host 状态一致；符合已确认决定。
代价：依赖宿主遵循 Skill；不同模型输出质量有差异；需要 pending/恢复机制。
风险：宿主漏调用、误读结果、输出非法 JSON —— 用协议状态机、错误信封、重试与真实 Host 测试缓解。

### 方案 B：Managed Runtime 优先

AskMe 自己接 Provider API，自主调用模型。

收益：行为一致、可评测。
代价：需要模型配置、密钥管理、计费、上下文与重试工程；与 D-003 冲突；首期范围膨胀。
风险：用户感觉被要求接入第二套 AI 系统。

### 方案 C：依赖 MCP sampling 回调宿主模型

Server 在工具处理中反向请求宿主采样。

收益：形式上是“宿主模型”。
代价：`sampling` 在 2026-07-28 已弃用，且并非所有宿主实现；把推理耦合进协议扩展。
风险：兼容性与长期维护风险高，不符合官方方向。**拒绝。**

## 决定

采用 **方案 A（Host-first + Runtime 抽象）**：

1. **AskMe Core / Server 不调用任何 LLM**。它只做：校验、版本、权限、状态迁移、事件、检查点、持久化、导出。
2. 宿主 Agent 的 LLM 负责：任务类型初判、首批与后续候选问题、回答反馈、InfoNode 提案、前提/事实主张识别、冲突提案、阶段小结/收敛草稿。
3. 所有模型产出都是**提案**，经 Server 按 JSON Schema 与领域不变量校验后在事务中提交；非法提案不落库。
4. `ReasoningRuntime` 边界（Phase 1 实现；现由 `src/askme/application/analysis_service.py` 写入 `runtime_records`，见 Errata）：
   - `RuntimeDescriptor`：`runtime_type`（`host|managed`）、`host_name`、`host_version`、`model_provider`、`model_id`、`askme_version`、`schema_version`。未知字段记 `null`，**禁止推测**。
   - 推理输入 = `ContextPacket v1`（`schemas/context-packet.v1.schema.json`）。
   - 推理输出 = `InitialCandidates v1.1` 或 `AnalysisDelta v1.1`（`schemas/`）。
   - Host 实现 = MCP 工具契约 + AskMe Skill；Managed 实现（后置）= 同一输入的内部执行器，产出同样的 Delta，不改变领域模型与 HTTP/MCP 契约。
5. 每次提交分析写入一条 `RuntimeRecord`，并挂到 `AnalysisCommitted` 事件。无法获得的元数据保持 `null`。
6. 失败恢复以 **Answer 先存、Analysis 后提交** 为硬边界（见 `HOST_RUNTIME_RECOVERY.md`）：Answer 保存后状态必为 `ANALYSIS_PENDING`，与宿主进程生命周期无关。

## 影响

- 代码模块：`domain/runtime`、`application/context_assembler`、`application/analysis_service`、`adapters/mcp`、`skill/askme`。
- 数据模型/Schema：`runtime_records` 表；`AnalysisDelta v1.1` 不含模型自报 confidence 的权威字段。
- API/协议：MCP 工具面即推理契约；不暴露任意模型调用接口。
- 用户体验：用户无需配置 API Key；UI 必须展示“回答已保存，分析未完成”而不是假装成功。
- 安全/隐私：Context Packet 的选区与敏感过滤是模型数据外发的唯一闸门（见 `SECURITY_DATAFLOW.md`）。
- 迁移/兼容：未来 Managed Runtime 复用同一 Schema，旧 Task 不迁移。

## 测试与验收

- `FT-001` 新 Task 创建并独立于 Host conversation；
- `FT-004` Answer 先保存、Analysis 后提交；
- `DT-007` Answer/Analysis 部分失败恢复；
- `IT-004` 跨 Host 恢复同一 Task；
- Host 模拟器（MCP SDK client）端到端；真实 Host（Hermes）端到端（`HOST_E2E_TEST_PLAN.md`）。
- 验证 `RuntimeRecord` 中未知字段为 `null` 而非编造值。

## 后续行动

- Phase 1：实现 `runtime_records` 写入、Host 契约工具与恢复流程。
- 后置：Managed Runtime 执行器（仅当用户另行批准）；不在当前里程碑。

## Errata

- Runtime metadata is recorded by `src/askme/application/analysis_service.py` into the `runtime_records` table; there is no separate `domain/runtime.py` module.
- Host integration expanded beyond the Phase 1 MCP tools to include work items, host bindings, result artifacts, and the generic host protocol; see `docs/architecture/host-protocol.md`.
- HOST_RUNTIME_RECOVERY concepts are implemented in `src/askme/application/work_items_service.py` and `docs/architecture/storage-and-recovery.md`.
