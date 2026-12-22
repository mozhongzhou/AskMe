# ADR-017: 可插拔学习策略与确定性引擎

- 状态：Accepted
- 日期：2026-12-22
- 关联：`docs/user-guide/learning-strategies.md`、`docs/architecture/learning-engine.md`、`skills/askme/SKILL.md` §1.8

## 决策

1. 每个学习模式是一个独立策略模块（`src/askme/application/learning_strategies/<id>.py`），提供：
   - 元数据与给宿主 Agent 的 `instruction`（“教学法 Skill”）；
   - 独立的确定性 `ENGINE`（继承 `BaseStrategyEngine` / `CounterEngine`），负责状态转换、调度与学习路径推荐；
   - 模块通过 `registry.py` 注册，并经 `context.learning_strategy` 注入 Context Packet。
2. 任务通过 `task_settings` 键 `learning.strategy` 选择模式（默认 `adaptive`）；每个任务同一时间一个主策略。
3. 统一输出信号 `answer_feedback.strategy_signal`（`verdict/next_move/note`，考试模式附 `error_tag`），持久化到 `question_learning_states` 与 `strategy_data_json`；策略级状态在 `task_learning_states`；先修关系在 `question_prerequisites`（goal ← prerequisite DAG，迁移 0012）。
4. 不确定性规则（先修 frontier、掌握阈值、支架层级、间隔复习调度、错因统计、阶段推进等）由后端引擎确定性计算并注入 `context.learning_strategy.context_state`；LLM 只在指令边界内做语义判断与出题/评估。
5. 面板提供「学习模式」选择界面与「学习路径」弹窗；`GET /api/v1/panel/tasks/{task_id}/learning-plan` 返回引擎计算的结果。

## 理由

- 学习方式因人而异，教学法必须可插拔；但顺序、上限、去重、回访、复习调度不能交给 LLM 自由发挥。
- 每种模式一个模块便于独立演进与测试（技能文本 + 引擎行为同处一模块）。
- 不新增 15 个 Hermes Skill，避免技能库膨胀；主 `askme` Skill 只负责读取 Context 中的策略指令并遵守 AskMe 硬规则。

## 后果

- 新增模式只需新增一个模块文件并在 `registry.py` 登记（含 `STRATEGY` 与 `ENGINE`）。
- 已有任务未设置 `learning.strategy` 时保持 `adaptive` 行为与向后兼容。
- 组合策略/多策略并存留待后续；当前任务单策略，切换模式不迁移旧 `strategy_data_json` 语义状态。

## Errata

- Composable enhancers (`scaffolding`, `feynman_teachback`, `mastery`, `socratic`, `retrieval_spaced`, `metacognition`, `contrastive`; up to 3) and `CompositeEngine` were added after the initial decision.
- `Context Packet` instructions now append the global `output_language`/`language_directive`; plans expose structured `chip_specs` and `reason_code` for localization while keeping legacy text fields.
- The Hermes plugin can request AI strategy recommendations via `/internal/host/strategy-recommendations`; see `docs/user-guide/learning-strategies.md` and `docs/architecture/learning-engine.md`.
