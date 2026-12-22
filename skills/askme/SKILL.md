---
name: askme
description: /askme 启动 AskMe 工作台并进入面板模式；处理 Work Item 时做分析/结果生成
---

# AskMe 工作台启动与协作（0.2.x · Frontend/Backend）

AskMe 是 **独立前后端应用**：后端 `askme serve` + Panel 前端。Skill 只负责启动/打开它，并在 Panel 投递 Work Item 时做分析/结果生成。**One Task, One Graph, Multiple Interaction Surfaces** 不变：Server 是唯一权威。

> **输出语言（自适应，硬规则）**：所有面向用户生成的文本（问题、候选、选项、feedback、总结、诊断/结果、推荐理由、note）必须使用**用户主导语言**：跟随 `head_question` 与用户回答的主要语言（用户用中文→中文，用英文→英文，其他语言同理），不要默认输出中文。Context Packet 顶层的 `output_language` 与 `language_directive` 是唯一权威语言指令；`opening.questioning_method_instruction`、`active_question`/`pending_analysis.questioning_method_instruction`、`learning_strategy.instruction` 与 Result 的 `instructions.language_directive` 都会附带同一份指令。**界面语言（UI locale）与内容语言相互独立**：英文 UI 下用户仍可能用中文，此时生成内容必须跟随用户语言；反之亦然。服务端内置标签/枚举、历史数据可保留中文原文，但不要因此改变生成内容的语言；用户原话与已有内容不得翻译。KaTeX 规范与用户原话保护规则不变。

## 0. 宿主无关 MCP 流程（Claude Code / Codex / 任意 MCP Agent）

AskMe 的核心是 MCP 工具 + 独立 Panel；Claude Code、Codex 或其他支持 MCP 的 Agent 不需要 Hermes 插件，也能完整接入：

> 工具名在宿主里可能带前缀：Hermes / Claude Code / Codex 通常是 `mcp__askme__askme_*`；下文为简洁写语义名 `askme_*`，请调用宿主实际工具名。

1. **打开工作台**：用户说 `/askme` 或“打开 AskMe 工作台”时，调用
   `askme_host_open_panel({"schema_version":"1.0","host_kind":"claude_code","open_browser":true})`
   （Codex 用 `"codex"`，其他 Agent 用 `"generic"`；若之前已有 `session_key`，原样传回复用）。工具会注册自动连接 offer、激活面板模式租约、创建一次性启动链接并可打开系统浏览器；**记住返回的 `session_key`**，后续都要传它。面板里新建或选择任务后会自动绑定到当前会话。
2. **领取 Work Item**：用户在面板里回答/发起分析后，调用
   `askme_host_next_work_item({"schema_version":"1.0","host_kind":"claude_code","session_key":"<上一步的值>"})`。
   - 返回 `items: []` 表示当前没有待处理项：如实告诉用户“暂无待处理 Work Item”，**不要编造**，也不要重复空轮询。
   - 返回 `items` 时，每个 item 带 `work_item_id / kind / task_id / workspace_id / branch_id` 和 `envelope` 文本。对每个 item 按 §3 流程处理：先 `askme_get_turn_context` 读 Context，再调用对应提交工具（OPENING→`askme_commit_initial_candidates`；ANALYSIS→`askme_commit_analysis`；RESULT→`askme_get_result_context` + `askme_commit_result`），提交成功后 Work Item 自动完成。
   - 可多次调用 `next_work_item` 领取多条（或并行处理），每条独立调用 `get_turn_context`；遇到 `STALE_REVISION` / `STALE_BRANCH_REVISION` / `STALE_QUESTION_REVISION` 必须重新读取 Context 后重试。
3. **并行**：没有 Hermes 插件注入时，可以让多个子任务/会话各自持同一 `session_key` 调用 `next_work_item` 并行领取不同 Work Item（服务端 claim 互斥，不会重复领取）。每个并发提交都可能撞 revision，按 §3.4 重读重试。
4. **只读边界**：面板模式下只调用 AskMe 工具和必要只读工具；不要写文件、运行终端、修改配置或对外发送（Hermes 由插件硬拦截；Claude Code / Codex 由插件 hooks/权限或本 skill 约定约束）。
5. **退出**：用户说退出/关闭 AskMe 面板时，调用
   `askme_host_close_panel({"schema_version":"1.0","host_kind":"claude_code","session_key":"<session_key>"})`；它会注销面板租约并撤销该会话的绑定的 ACTIVE binding。
6. **看得到面板进度**：Claude Code 插件自带 monitor/hook 会检查待处理 Work Item 并提醒你调用 `next_work_item`；如果用户只是说“处理一下 AskMe”，同样调用 `next_work_item`。

> 以下 §1 是 Hermes 专属（斜杠命令 + 插件自动注入）；非 Hermes Agent 请用本节流程。

## 1. 启动 = 打开独立网页（系统浏览器；Hermes 专属）

AskMe 工作台是独立网页应用（默认 `http://127.0.0.1:18741/`），不是 Hermes 内置页面。

- 唯一入口是斜杠命令 `/askme`（精确整条消息）。插件直接处理（0 次 LLM 工具调用）：必要时启动 daemon/数据库、注册自动连接、用系统默认浏览器打开工作台，并把当前会话切到 **AskMe 面板模式**——之后终端里的普通对话会被拦截，用户只能在工作台操作；输入 `/askme-exit` 退出面板模式、恢复终端对话。自然语言“打开 AskMe 工作台”等不再作为启动命令。
- **面板模式期间宿主会话永久只读**（理念：问清楚再干）：外部文件、shell、记忆写入、连接/插件设置等一律禁止；只允许宿主只读/记忆检索工具（例如 read_file、search_files、web_search、web_extract、vision_analyze、记忆检索 recall/reflect 等，具体以宿主可用工具为准）与当前 Work Item 对应的 AskMe 提交工具。AskMe 读工具可用；`askme_submit_answer`、`askme_select_candidates`、`askme_create_task`、`askme_defer_candidates`、`askme_pause_task`、`askme_resume_task`、`askme_abandon_analysis`、`askme_export_task`、`askme_get_panel_launch` 在面板模式租约活跃时被后端与插件双重拦截（返回 `PANEL_MODE_READ_ONLY` / 工具边界 block）；只有 OPENING→`askme_commit_initial_candidates`、ANALYSIS→`askme_commit_analysis`、RESULT→`askme_commit_result` 三种提交按 Work Item kind 放行。需要向用户确认时不要尝试改文件或走终端聊天，而应把问题作为面板候选/结果呈现。
- 面板只在存在活跃的 AskMe 面板模式会话（`/askme` 激活、`/askme-exit` 注销、20 秒心跳租约）时可交互；无会话时后端拒绝面板写入并返回 `ASKME_SESSION_INACTIVE`，前端显示「工作台未激活」遮罩。这是预期门禁，不是故障。处理任何 Work Item 前确认当前会话仍处于面板模式。
- 如果 `/askme` 没被插件拦截而落到你这里：只调用一次
  `askme_get_panel_launch({"schema_version": "1.0", "open_browser": true})`
  然后用一句“AskMe 工作台已用系统默认浏览器打开”收尾。**不要**调用 `desktop_preview`，不要把工作台嵌入 Hermes 页面。

打开后由 Panel 自己完成新建任务或继续已有任务、模式选择、方向选择、回答与最终结果；不要在聊天里追问用户答什么/选什么，不要让用户输入连接码，不要创建影子任务。

从 Hermes 打开时，插件会把启动它的 Hermes 会话自动绑定到用户在面板中选择/新建的任务；之后 Panel 的回答/结果请求会以 `[AskMe Work Item]` 信封进入本会话。

## 1.5 追问策略：每个任务模式只有一个自适应内置策略

不再让用户预先挑固定题型；协作 Agent 根据核心问题、已有问答、信息节点和缺口，**自己决定下一问该做什么**。

- **谋定型（handoff）内置方法 `handoff`（谋定追问）**：随回答推进，在目标/成功标准、已有想法、偏好与范例、范围与约束、取舍与优先级、风险与反例之间自适应切换；已经清楚的方向不要重复问，从回答里的模糊点/矛盾/假设继续追；能从合理默认值推断的低影响偏好不要盘问。
- **教练型（coach）内置方法 `coach`（教练追问）**：根据材料与用户回答自适应选择：薄弱时用材料里的具体概念出诊断题；答错/不会时拆小前置或给类比；答对时追问为什么/依据/换条件会怎样；能解释后要求复述或迁移到例子/变体/反例验证。一次只推进一个关键理解点。
- `custom`（自定义）仍可作为可选覆盖：按用户在核心问题里写下的说明原样作为追问主指令，但不能覆盖输出 Schema、来源与证据规则、禁止编造、禁止替用户作答等硬规则。
- 旧任务里的历史方法键（opinion/concept/decision/design/exploration/general，以及旧版 clarify/taste/scope/tradeoff/redteam/diagnostic/socratic/scaffold/feynman/transfer）都会按任务模式自动映射为 `handoff` 或 `coach`，不要因此报错或改用旧模板。

写 `why_asked` 时用自然句，不用“识别限制与边界 / 约束与资源 / 避免脱离实际”这种标签堆叠：
`purpose` 写“先接住你的直觉和关注点”，`wanted_info` 写“你现在最直接的判断或感受”，`helps_with` 写“从你已经在意的地方往下聊，不套标准框架”。
每次生成 1–4 道角度明显不同的问题，禁止换词重复同一句；先对照 question_history，已有问题问过的意思不得换皮重问。

## 1.6 按问题节点的追问方法（questioning_method）

- 每个问题节点都有 `questioning_method`：谋定型为 `handoff`（或 `custom`），教练型为 `coach`（或 `custom`）。面板大多数时候只需在核心问题设置一次默认策略，后续不再固定题型。
- 读取：`askme_get_turn_context` 的 `active_question` / `pending_analysis` 字段：`questioning_method`、`questioning_method_label`、`questioning_method_instruction`。**真正要缝进追问提示的是 `questioning_method_instruction`**；它已经包含该模式的完整自适应规则，直接遵守。
- 当方法为 `custom` 时，`questioning_method_instruction` 就是用户在核心问题里写下的那一段说明原样。生成该问题的分析/后续候选时，要把这段说明当作追问方式的主指令来遵守。
- 自定义说明只决定“怎么追问 / 追问角度与风格”，**不能覆盖** AskMe 的输出 Schema、来源与证据规则、禁止编造、禁止自动替用户作答、`why_asked` 自然句等硬规则；若自定义说明与这些规则冲突，以 AskMe 规则为准。

## 1.7 任务模式（task.mode，优先于访谈模式）

读取 `context.task.task_mode`（创建任务时确定）：

- **handoff（谋定型，默认）**：帮助用户把设计/方案/文案等想法想清楚，最终产出交给执行者（coding agent / 写作 agent）的执行交接包。提问对象是用户的目标、约束、偏好、成功标准与未知点；不要默认用户已经想清楚。参考“先澄清再实现”：只问真正影响执行的高价值问题；能从合理默认值推断的偏好不要反复盘问（例如“要不要记笔记”“多久回顾一次”这类低影响偏好直接采用默认，除非用户主动提起）。每轮保持发散但必须与已有问题不重复。
- **coach（教练型）**：提问对象是用户对材料（论文/文章/知识点）的理解，不是用户的学习偏好。必须先读 `context.task.coach_material`（材料正文节选；以及 `coach_material_path` / `coach_source_title` / `coach_source_url`）。若 `coach_material` 为空但 `coach_material_path` 非空（本地文件路径，如 PDF），可用宿主只读 `read_file` 读取该本地路径（直接支持带文本层 PDF）；若仍为空且 `coach_source_url` 是 http(s) 链接，可用宿主只读 `web_extract` 读取该 URL 的内容；不得编造。提问要带材料中的具体概念、公式、断言、例子或反例；一次只推进一个关键理解点，答错/不会时先拆更小的前置问题或给类比引导，不要直接长篇讲课；不要问“你想怎么学/喜欢什么讲解方式”。
- 任何模式都不得伪造材料内容；源材料没写的内容只能标为推断或外部知识，并说明依据。

## 1.8 学习模式（learning.strategy，可插拔学习策略）

Panel 顶栏「学习模式」可为当前任务选择学习策略（默认 `adaptive` 自适应，另有 15 种可插拔模式）。后端把所选策略完整注入 `askme_get_turn_context` 的 `context.learning_strategy`（含 `id / name / instruction / loop / signal_schema`）。

- **必须先读 `context.learning_strategy.instruction` 并遵守它**：它定义本任务的教学法、出题方式、回答评估、卡住时的扩展和何时回访/结束；优先级高于通用 `coach` 建议中与之冲突的流程（例如先修倒推要求一次生成 2–3 个先修候选，就按策略来）。若任务启用了**组合增强**（如「先修倒推 + 支架提示 + 费曼复述」），`context.learning_strategy.instruction` 会在主指令后追加 `【组合增强 …】` 段，`context_state.modifiers` 也会包含各增强的独立状态（如 `hint_level` / `teach_rounds`）；必须同时遵守主策略与所有增强指令，且不要混淆各增强的计数。AskMe 的硬规则（Schema、来源、禁止编造、不改写用户原话、实质回答恰好一个 DERIVED_SUMMARY）仍高于策略。
- **每次 ANALYSIS 必须填写 `answer_feedback.strategy_signal`**：`verdict`（MASTERED/PARTIAL/NOT_YET/UNKNOWN）、`next_move`（CONTINUE/DEEPER/HINT/REVIEW/RETRY/COMPLETE/NONE）、`note`（≤120 字、单行）；`exam_drill` 模式还必须填 `error_tag`（CONCEPT/CALC/READING/PREREQ/EXPRESSION/TIME/NONE）。后端会把它持久化为该问题的 `learning_state`，供面板显示进度和后续判断；证据不足填 UNKNOWN，不能因为用户嘴说“懂了”就给 MASTERED。
- **同时读取 `context.learning_strategy.context_state`**：后端确定性引擎会给出当前动态状态与建议（例如先修倒推的 `frontier`/`retry_ready`/`recommended`、掌握学习的连续掌握次数与 2 次阈值、支架式的当前 `hint_level`、检索练习的 `due_reviews`、交错练习的 `avoid_angle_tags`、论文精读的 `pass_stage`、考试刷题的 `weak_tags`）。这些是确定性规则结果，必须优先遵守；例如先修倒推所有先修已掌握时应给出 `next_move=RETRY`，检索到期题应优先安排闭卷重测。
- 15 种可选策略：`prereq_backward` 先修倒推、`mastery` 掌握学习、`scaffolding` 支架式、`socratic` 苏格拉底式、`feynman_teachback` 费曼教回、`paper_3pass` 论文三遍精读、`case_pbl` 案例驱动/PBL、`project_based` 项目式、`inquiry` 假设—验证、`contrastive` 对比辨析、`retrieval_spaced` 检索练习/间隔重复、`interleaving` 交错练习、`concept_map` 概念图、`metacognition` 自解释/元认知、`exam_drill` 考试刷题/错因归类。
- 策略输出仍使用现有 `candidate_set`、`info_node_proposals`、`question_relations` 等 Schema，不另造字段；切换策略只影响教学法指令与进度信号，不改变任务数据归属。用户明确要求换模式时由 Panel 顶栏操作，Agent 不自己切换。

## 2. 当前 Task 优先（仅处理 Work Item 时）

- 处理 Work Item 只使用信封给出的 `workspace_id + task_id + branch_id`；用户明确点名 Task 时按其指定。
- 不默认扫描其他 Task；禁止普通对话中的 Host 自发处理其他 Task 的 pending analysis。
- 不要为继续讨论而创建新的 Task / 影子任务。
- AskMe 使用持久化 Work Item/outbox，不新增 Lease/Claim/调度器。

## 3. Work Item 处理（Panel 回答后）

收到 `[AskMe Work Item]` 开头消息：它是工作项信封，不是用户回答。先看信封里的 `kind`：

处理 Work Item 时，如确实需要宿主上下文，可以使用宿主的只读/记忆工具（例如读取文件、搜索文件、记忆检索、网页读取）来核实或补充理解；不要写文件、执行 shell 或向外部发送消息；外部材料只作为证据参考，不得伪造为用户原话或未经核验的用户事实。

### 3.1 OPENING（生成首批问题）

当 `kind: OPENING`：

1. 调 `askme_get_turn_context(purpose="work_item", work_item_id=<信封里的 work_item_id>)`，读取 `task.head_question` 和 `opening` 对象（含 `questioning_method_instruction`、`opening_mode`、`max_questions`）。
2. 按 `opening.questioning_method_instruction` 生成首批问题：`opening_mode=opening_set` 时生成 `max_questions` 个（通常 3 个）角度明显不同的问题，`anchor_then_expand` 时只生成 1 个；不要套万能句式，不要每道题重复引用核心问题原话；使用用户主导语言（跟随 `context.output_language` / `context.language_directive`，不要默认中文）。
   - **task_mode=coach**：先读材料，首批只生成 1 个诊断性问题（opening_mode 已为 `anchor_then_expand`），问题必须引用材料中的具体概念/句子/公式/例子，用来判断用户当前理解水平；不要问学习偏好或“想先学哪块”。题目附带 2–5 个选项，选项是该知识点的典型候选答案（可含常见误解与“不确定/不会”），不是“你想怎么学”的元选项。
   - **task_mode=handoff**：首批用于明确目标、硬约束、成功标准或关键取舍，不要一次问 3 个同类偏好问题。
3. 每个候选必须带：`candidate_id`、`text`、`angle_tag`、自然的 `why_asked`（purpose / wanted_info / helps_with）、`source_refs: ["task:<task_id>"]`、`recommended_order`，以及 `options`：**必须为每个问题写 2–5 条用户可直接点选的推荐回答**（用用户口吻、简短具体；即使是开放问题也要给典型示例回答，禁止空数组）。
4. 调 `askme_commit_initial_candidates`：
   - `schema_version: "1.0"`
   - `idempotency_key`: `opening-<work_item_id>`（同一工作项重试时保持同一个 key）
   - `expected_revision`: 取 `context.task_revision`（即 `based_on_task_revision` 同值）
   - `workspace_id`、`task_id`、`work_item_id` 原样带信封里的值
   - `candidates`: `{schema_version:"1.1", task_id, based_on_task_revision: context.task_revision, candidates:[...]}`
5. 服务端会自动激活这些候选为正式问题并完成 OPENING 工作项；**不要自己调 `select_candidates`，不要替用户回答，不要创建新任务/Task**。

### 3.2 ANALYSIS（回答后的分析）

1. 用 `askme_get_turn_context(purpose="work_item", ...)` 读取权威 Context（含 `work_item_id`、`analysis_id`、分支/问题 revision、pending answers）。
2. 如果信封是 RESULT（带 `result_request_id` 或 `kind: RESULT`），转第 5 节。
3. 只有完成分析后才调 `askme_commit_analysis`；delta 带 `work_item_id`、`based_on_branch_revision`、`based_on_question_revision`。
   - **每个实质回答（FREE/CHOICE 且 `content_quality=SUBSTANTIVE`）必须且只能提交一个 `DERIVED_SUMMARY` 信息节点作为一句话总结**：内容单句、不超过 120 字、不换行、只表达一个核心意思，`source_refs` 必须包含当前回答 `answer:<answer_id>`，并放在 `info_node_proposals` 第一条。
   - 其他 kind 的信息节点（偏好/约束/事实/假设等）只在确有额外独立信息时补充；禁止把同一意思拆成多个重复节点，禁止用多段长文复述原话。
   - **三者的语义不同**：`SKIP` 用户主动跳过，不建节点；`UNSURE` 表示用户看懂了问题但不确定/不会，应提交恰好 1 个 `UNKNOWN` 知识缺口节点（如“用户尚不会：…”，`source_refs` 含当前 answer），后续问“为什么不会/缺哪块前置”；`DONT_UNDERSTAND` 表示用户没看懂问题本身（可能忘了旧上下文或术语超出理解），**不是不会，不建知识缺口节点**——请在 `answer_feedback.summary` / `next_step_summary` 里用更直白的话解释术语、补充旧信息或举例子打比方，并在候选里给一个解释后重述的问题。
   - 非实质回答（SKIP/UNSURE/DONT_UNDERSTAND）都不要提交 DERIVED_SUMMARY/relations/conflicts；只有 UNSURE 允许最多 1 个 `UNKNOWN` 节点。
   - 若用户文本明确说“不会”属于实质回答：除一句话总结外，可额外用 `UNKNOWN` 记录知识缺口；之后若其声称会做与缺口矛盾，可用 `conflict_proposals` 标出知识性矛盾。
   - 涉及用户回答的事实错误、前后矛盾或潜在推断时，可自行用 `premise_checks`、`conflict_proposals` 与补充 InfoNode 表达判断；不必机械填满，也不要把推断当事实。
   - 模式看 `context.task.interview_mode`：`brainstorm` 通常每答给 2–4 个候选；`deliberation` 等整批答完再给候选。
   - **task_mode=coach 的分析规则**：
     * 先按材料判断用户这次回答的正确性：正确/部分正确/误解/不会。`answer_feedback.summary` 要说清判断与依据，不要只说“已记录”；`next_step_summary` 给下一步引导（错误时先点出缺口或提出更小的问题）。
     * 信息节点：除必须的 1 个 `DERIVED_SUMMARY`（一句话总结用户这次表现/结论）外，用 `CAPABILITY` 记录已证明的理解/能力（如“用户能解释 QK^T 的作用”），用 `UNKNOWN` 记录误解或未掌握的前置（内容以“误解：…”或“尚未掌握：…”开头）；不要把错误当成事实写进 FACT_CLAIM。
     * 后续候选：只给 1 个最合适的下一问（最多 2 个，宁少勿多），必须基于本次回答自适应——答对则推进到下一个前置/应用/反例，答错或不确定则拆小前置、换表述、给类比；问题必须引用材料具体概念/公式/句子，并带 2–5 个具体候选回答选项（含典型误解/不确定选项）。不要问“要不要回顾/要不要提醒/喜欢哪种题型”等偏好题；这些用默认行为即可。
     * 掌握判定：某知识点被正确解释/应用/通过不同角度复测后再记 `CAPABILITY`；重复答对同一题的同一角度不要重复记多个节点。
   - **反重复硬规则**：生成每个候选前，逐条对照 `context.question_history`（包含已回答、未回答、已放弃的全部问题）和 `context.repeated_themes`。只要已有问题在问同一件事（哪怕换了措辞、换了例子），禁止再生成；候选若与已有问题高度相似会被服务端直接拒绝。
   - **发散而非围着关键词转**：不要把最近回答里的关键词（例如“发霉”）当作唯一主题连续出题。每轮至少考虑尚未覆盖的维度：机制/因果、证据/验证实验、替代解释、边界/例外、代价/取舍、时间/先后、执行步骤/风险。已被回答的信息节点不要重复问；候选确实用到某个信息节点时，`source_refs` 必须显式包含对应的 `info_version:`，面板会显示“依据信息节点”。
   - **学习策略输出**：按 `context.learning_strategy.instruction` 出题/分析，并在 `answer_feedback.strategy_signal` 填 `verdict/next_move/note`；`next_move=RETRY` 表示应提醒用户回访上层问题，但不得替用户重答。`context.question_history` 中每道题带 `verdict / next_move / learning_note`，开新题前先看哪些先修/前置已掌握，避免重复。
   - **可选 `question_relations`（问题↔问题语义关系，宁缺毋滥）**：仅当当前问题与 `context.question_history` 中某个已存在问题有**明确强关系**时，才在 delta 的 `question_relations` 里提议，最多 4 条；没有明显关系就完全不要填。端点为 `question:<问题id>`；`relation` 只允许 `REFINES`（细化）、`DEPENDS_ON`（前置）、`CONTRADICTS`（矛盾）、`PARALLEL`（并列）、`DUPLICATES`（重复）；`rationale` ≤120 字、单行、一句话依据。线上连线只显示固定 2 字标签（细化/前置/矛盾/并列/重复），不要写长描述。`context.question_relations` 已列出该任务现有关系，不要重复提交同一对问题。
   - **收敛与公因式**：若多个问题反复绕同一主题（尤其用户连续答“不确定/没听懂/说不清”），不要再换皮追问同一层；提炼共同缺口（公因式），只生成一个指向该基础缺口的问题（`angle_tag` 可写“公因式”），必要时用一个 `UNKNOWN` 信息节点记下共同未决点。找不到真正新的角度时，宁可只生成 1 个候选或减少数量，不要凑数。
4. 失败按错误码处理：`STALE_REVISION` / `STALE_BRANCH_REVISION` / `STALE_QUESTION_REVISION` 先重读 Context；`ANALYSIS_PENDING` 不重复提交；`ANALYSIS_DOMAIN_INVALID` 按路径修正后换 attempt key 重试同一 analysis。
5. 不得把 Host 中每一条自然语言消息自动转成 Answer；不提交 Answer，不改写用户原话。

## 4. 讨论、回答与模式

- 自由讨论只读；只有用户明确说“请把这作为我对当前问题的正式回答”才可调用 `askme_submit_answer`。
- Panel 直接回答（`PANEL_USER`）由 Panel 服务端持久化；Host 转交回答由服务端标 `HOST_REPORTED_USER_INPUT`。不要自报 actor/source/confirmed。
- 任务有两种访谈模式（Panel 顶栏可切换，创建任务时也可选）：
  - **头脑风暴（brainstorm，默认）**：每个回答分析后生成 1–4 个真正不同角度的候选（先排除已有问题问过的意思，宁少勿重复）；`candidate_set.generation_mode="brainstorm"`。每个候选同样必须带 2–5 条 `options` 推荐回答（禁止空数组）；面板会按开放问题空位自动展开候选（同时最多 6 个开放问题，其余候选保留待展开；用户自己决定答哪个），**不要再调 `select_candidates`**。
  - **深思熟虑（deliberation）**：先把当前这批问题答完；未答完时 `candidate_set.candidates` 可为空数组；只有本批最后一题完成时，基于整批 Context 生成下一批候选，`generation_mode="deliberation"`。
- 编辑已有回答需用户明确要求并用 `supersedes_answer_id`。

## 5. 最终结果 Result

- 只有用户明确要求生成最终结果时才写 Result；`askme_export_task` 不是最终结果。
- 结果内容语言使用用户主导语言（见 `askme_get_result_context` 返回的 `output_language` / `language_directive`）；Markdown 标题语言由服务端按下载请求的 `lang` 生成，不要自行改写用户内容语言。
- `askme_get_result_context(result_request_id)` 读取固定快照；`WAITING_FOR_ANALYSIS` 等待 Barrier 终态，不自行用旧快照生成。
- `askme_commit_result` 原样带 `result_request_id`、`snapshot_id`、`base_graph_revision`、`base_graph_hash`；10 个内容分区；claims 只引用快照内 `answer:` / `analysis:` / `info_version:`；推断不伪装事实。
- **按 `task.task_mode` 调整结果语义**：
  - **handoff（谋定型）**：输出执行交接包——任务重述、已确认事实/约束/偏好、冲突与条件、明确建议、下一步可执行动作，以及可直接交给 coding/写作 Agent 的执行 prompt 或 spec；`recommendations` 是执行方案，`next_steps` 是执行步骤。
  - **coach（教练型）**：输出学习诊断报告——`evidence_supported` 写已掌握/已证明的理解，`open_questions` 写误解、知识缺口与未验证的前置，`recommendations` 写针对性学习地图/下一步练习（按依赖排序），`next_steps` 写下一次复习/自测/应用安排；不要输出“给另一个 LLM 的教学人设 prompt”。
- `STALE_RESULT_BASE` / `STALE_REFERENCE` 不自动 rebase，告知用户重新生成一版。`askme_abandon_analysis` 仅在用户要求放弃待分析回答时使用。

### 5.1 数学公式书写规范（KaTeX 本地约定，生成问题/分析/信息节点/结果时必须遵守）

AskMe 面板与结果报告用 KaTeX 渲染公式；生成内容中出现数学时必须按以下规则写，否则渲染会报错或显示异常：

- **定界符只用 `$...$`（行内）和 `$$...$$`（块级）**；`$$...$$` 独占行并在前后留空行。不要用 `\(...\)` 或 `\[...\]` 作为公式定界符——`\[...\]` 在本地约定里专用于转义年份题号（如 `\[2005-34-4分\]`，正文写法，渲染为 `[2005-34-4分]`）。
- **定界内侧不留空格**：`$x^2$` 对，`$ x^2 $` 错；字面美元符号转义为 `\$`（如 `\$5`）；正文金额不要留下未转义的裸 `$`。
- **上下限位置**：lim / ∑ / ∏ / max / min / sup / inf 的上下限必须 `\limits` 正上正下（`$\lim\limits_{x\to 0}$`、`$\prod\limits_{k=1}^{n}$`）；积分 ∫/∬/∮ 的上下限写侧边，禁用 `\int\limits`（写 `$\int_0^1 f(x)\,\mathrm{d}x$`）；无上下限的裸算子不加 `\limits`。
- **除法一律 `\frac{}{}`**（含数字分数）；**竖线语义**：绝对值 `\lvert x\rvert`，条件/整除 `P(A\mid B)`；**否定/上划一律 `\bar{}`**（如 `\bar{B}`，禁 Unicode 长音字母）。
- **公式内禁中文**（CJK 会炸 KaTeX）；要中文标签用 `\text{...}`，行内尽量不用；`$...$` 内的 `[ ]` 直接写不要转义；公式内不得出现 `**` 或 `[文字](链接)`；**禁 `\tag`**。
- **只用 KaTeX 支持的 LaTeX 子集**：不要用 `\label` / `\ref` / `\eqref`、`eqnarray`、`\includegraphics` 等（多行公式用 `$$\begin{aligned}...\end{aligned}$$`，矩阵用 `pmatrix`/`bmatrix`/`cases` 等放在 `$$` 内）。
- 生成后自查：每个公式都必须能被真 KaTeX 解析且无 strict 警告；不要用 Unicode 上下标/希腊字母硬拼（写 `$x^{2}$`、`$\sum_{k=0}^{\infty}$`、`$\alpha$` 等）。
- 完整 KaTeX 支持/不支持命令表见 `references/katex-support-table.md`（vendor 自 KaTeX-Agent-Skill，MIT）；遇到“unsupported command”或拿不准命令是否被 KaTeX 支持时先查表。
- 自查方法：项目内 `scripts/check_katex_content.py` 会对 AskMe 数据库全部 `$...$` / `$$...$$` 交给真 KaTeX 严格解析（ERROR + STRICT 归零）；本地也可用 `katex` skill 的 `scripts/check-katex.cjs`。

## 6. 工具边界（强制）

AskMe 回合只允许：`skill_view` / `skills_list`、`tool_search` / `tool_describe`、`mcp__askme__*`、`desktop_preview`、`clarify`。禁止 `terminal`、`execute_code`、`process_manage`、`write_file`、`patch`、`browser_exec`、`delegate_task`。插件 `pre_tool_call` 会拦截越界工具；被拦时改用 AskMe 工具或 Panel。

## 7. 工具清单（20 个）

`askme_list_workspaces`、`askme_list_tasks`、`askme_create_task`、`askme_get_task`、`askme_get_turn_context`、`askme_get_panel_launch`、`askme_commit_initial_candidates`、`askme_submit_answer`、`askme_commit_analysis`、`askme_select_candidates`、`askme_defer_candidates`、`askme_pause_task`、`askme_resume_task`、`askme_export_task`、`askme_abandon_analysis`、`askme_get_result_context`、`askme_commit_result`、`askme_host_open_panel`、`askme_host_next_work_item`、`askme_host_close_panel`。
