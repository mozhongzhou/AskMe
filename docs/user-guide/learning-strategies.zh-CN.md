# 学习策略

[English](learning-strategies.md) | 简体中文

AskMe 提供 16 种学习策略（含默认的 `adaptive`）与 7 种可组合增强策略。策略同时改变给宿主 Agent 的指令和后端确定性引擎（调度问题、跟踪状态、计算学习路径）。可随时在**学习模式**弹窗切换策略：当前任务保留，但历史策略的状态不会迁移。

## 如何选择

| ID | 名称 | 做什么 | 适合 |
|---|---|---|---|
| `adaptive` | 自适应追问 | 不指定固定教学法，跟着回答调整 | 不确定适合哪种模式、一般访谈/调研、混合目标 |
| `prereq_backward` | 先修倒推 | 看不懂就往下拆先修，补完再回到上层 | 读论文/公式推导、数学与算法原理、层级依赖强 |
| `mastery` | 掌握学习 | 先诊断，未达标补救再测，达标才前进 | 考试复习、基础知识点、明确达标线 |
| `scaffolding` | 支架式引导 | 只给最小提示，逐步撤掉脚手架 | 解题/证明、编程与写作训练、容易卡壳 |
| `socratic` | 苏格拉底式 | 用问题暴露矛盾与边界，而非直接讲授 | 概念辨析、批判性思维、论文论证评估 |
| `feynman_teachback` | 费曼教回 | 让用户讲给你听，从卡壳处补洞 | 检验是否真懂、面试/答辩准备、论文复述 |
| `paper_3pass` | 论文三遍精读 | 三遍读：抓问题→验证据→挑假设 | 读论文、文献综述、科研训练 |
| `case_pbl` | 案例驱动 / PBL | 从真实案例出发，按需补概念，再回到案例 | 应用型知识、工程/管理/医学 |
| `project_based` | 项目式 / 做中学 | 用一个可交付小作品倒逼理解 | 编程/设计/写作、技能学习 |
| `inquiry` | 假设—验证 / 探究式 | 先提假设，再找证据和反例检验 | 科研训练、实验设计、开放问题 |
| `contrastive` | 对比辨析 / 误区驱动 | 成对比较易混概念，用反例划边界 | 易混概念群、术语辨析、错因概念不清 |
| `retrieval_spaced` | 检索练习 / 间隔重复 | 闭卷回忆，立即反馈，按间隔再测 | 公式/术语/事实、长期记忆 |
| `interleaving` | 交错练习 | 混着练不同题型，先判断用什么方法 | 考试刷题、题型识别 |
| `concept_map` | 概念图 / 关联发散 | 从一个概念发散，画清关系网络 | 建立知识网络、章节复习、论文概念地图 |
| `metacognition` | 自解释 / 元认知 | 答完问自己：为什么、哪里不确定、怎么改 | 长期学习、复盘错题、自我监控 |
| `exam_drill` | 考试刷题 / 错因归类 | 按考纲刷题，错因归类，再出同型变式 | 资格证/升学考试、标准化考试、错题归因 |

## 组合增强

主策略之外最多叠加 **3** 个增强策略。可用的增强策略：`scaffolding`、`feynman_teachback`、`mastery`、`socratic`、`retrieval_spaced`、`metacognition`、`contrastive`。增强策略不能等于主策略或 `adaptive`，重复项会被忽略。

- 组合策略标识为 `primary+enhancer1+enhancer2`。
- 每次分析先运行增强引擎，再运行主引擎（主模式的 `next_move` 优先），各增强引擎仍独立保存自己的题目状态。
- 组合计划附带受上限约束的增强状态与标签（带增强策略名），Context Packet 在预算截断前追加 `【组合增强 …】` 指令段。

## 确定性引擎行为

调度、上限与状态迁移由后端引擎决定，而不是 LLM：

- `prereq_backward` 维护显式先修 DAG（`question_prerequisites`），计算 frontier 与可重访题目，推荐回到已掌握的上层问题。
- `mastery` 要求连续 2 次 `MASTERED` 才算通过，并记录尝试次数与原始掌握数。
- `scaffolding` 跟踪 0–3 级提示，逐步提高支持。
- `socratic` 跟踪追问深度，连续追问后回落。
- `feynman_teachback` 统计教回轮次与掌握数。
- `paper_3pass` 推进三遍阅读阶段与阶段掌握阈值。
- `retrieval_spaced` 计算 `due_at` 间隔并接入复习队列。
- `exam_drill` 累计轮次与错因标签（概念、计算、阅读、前置、表达、时间、无）。
- 其他策略分别统计轮次、案例、配对、探究轮次、概念/关系数、交错轮次、反思轮次与阶段。

## 学习路径与复习队列

- **学习路径**（`GET /api/v1/panel/tasks/{task_id}/learning-plan`）返回策略 ID、可供前端本地化的结构化 `summary.chip_specs`（同时保留旧的中文 `chips` 兼容字段）、问题项、带 `reason_code`/`reason_params`（并保留旧 `reason`）的推荐，以及增强策略信息。大任务有上限（最近 400 题、先修深度上限 20），支持 `limit`/`offset` 分页与按 revision 失效的短缓存。
- **间隔复习队列**：`retrieval_spaced` 模式下，当任务没有 `ACTIVE`/`QUEUED` 问题且有到期复习时，服务端把原问题物化为一条 `Review: …` 的 `ACTIVE` 问题（挂原问题父节点）；回答后更新原题下次到期日并把队列项标记完成。同一到期时间不会重复物化。

## AI 推荐学习策略

连接 Hermes 时，**学习模式**弹窗提供**AI 帮我选学习模式**。面板登记推荐请求，插件轮询 `/internal/host/strategy-recommendations`，调用宿主 LLM 依据任务目标、类型与材料从 16 种策略中选择，返回 `strategy_id` 与理由（≤100 字符）；采用后写入任务的 `learning.strategy`。失败或超时只提示，不改变当前策略。没有插件时可手动选择。

## 与宿主 Agent 配合

所选策略的元数据与指令以 `learning_strategy` 注入 Context Packet。Agent 需结合 `learning_strategy.context_state` 与预算（`context.learning_strategy_instruction_budget` 默认 1600，`context.learning_context_state_budget` 默认 1400）执行；超限截断记录在 `budgets.truncations`。Agent 在 `answer_feedback.strategy_signal` 中回报每题信号（`verdict`、`next_move`、`note`，考试模式附 `error_tag`）；无效信号会被拒绝或按确定性规则处理。

模块结构与设计见 [架构：学习引擎](../architecture/learning-engine.md)，决策记录见 [ADR-017](../adr/ADR-017-learning-strategies.md)。