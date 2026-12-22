# ADR-012: 未决产品选择的配置方案（不擅自冻结）

- 状态：Accepted
- 修订关系：外部工具配置键由 ADR-014 修订为 `tools.external_retrieval_enabled`；初始 schema 范围由 ADR-016 修订；其余暂定项不变。
- 日期：2026-12-18
- 负责人：Coding Agent（Phase 0）
- 关联 SPEC 条款：§5.3、§6.5、§18、§20
- 关联 TODO：A1–A8、C4、C5、C9

## 背景与问题

SPEC 与 TODO 明确列出一批【待用户决定】的产品项：当前任务内 InfoNode 默认启用规则、头脑风暴候选组单选/多选默认、首波呈现方式、首期专门策略名单、全局默认启用范围、任务完成/归档/恢复语义、首版 UI 边界、导出隐私默认值等。Coding Agent 不得静默冻结这些选择；但实现又必须能工作与测试。需要一套可配置、可见、可改默认值的方案。

## 候选方案

### 方案 A：配置文件 + 任务级覆盖 + `provisional_settings` 暴露（采用）

- 内置默认值集中在一个模块/配置 Schema，全部标记 `provisional`；
- `config.toml` 可改；任务创建时可选择部分覆盖（`task_settings` 快照）；
- API 返回 `provisional_settings`，UI 显示“暂定配置”，等待产品确认；
- 所有行为分支由配置驱动，无硬编码常量散落业务代码。

收益：不冻结；改默认只改配置；可原型对比；测试可覆盖各种配置。
代价：需要维护配置 Schema 与文档；部分行为在默认值确认前可能变化。
风险：配置过多导致理解成本 —— 只暴露产品相关项，技术调优项少而清晰。

### 方案 B：暂定硬编码，等用户确认再改

收益：实现快。
代价：违反 SPEC 规则；修改成本高；容易被当作已确认行为。**拒绝。**

## 决定

采用 **方案 A**。配置来源优先级：`task_settings` > `workspace_settings` > `config.toml` > 内置暂定默认。所有“暂定”项在 `askme_get_task` / `askme_get_turn_context` 的 `provisional_settings` 中返回当前生效值，并在 `config.toml` 注释与 UI 中标注 `[暂定]`。

### 配置项清单（与 TODO 对应）

| TODO | 配置键（`product.*` / 其他） | 暂定默认 | 可选值 | 行为影响 | 状态 |
|---|---|---|---|---|---|
| A1 当前 Task 内 InfoNode 默认启用 | `product.info_node.activation_policy` | `recommended` | `confirm_all` / `recommended` / `type_based` | 决定新节点引用初始 `activation_state`；钳制规则见 ADR-008 | 暂定 |
| A1 补充 | `product.info_node.type_policy` | `{}` | 类型映射表 | `type_based` 时按 kind/source 判断 | 暂定 |
| A2 候选组选择方式 | `product.candidates.selection_mode` | `multi` | `single` / `multi` | UI 默认；API 始终支持数组 | 暂定 |
| A2 补充 | `product.candidates.max_select_per_set` | `null`（不限，由 UI 限制） | int≥1 / null | Server 校验单次选择上限 | 暂定 |
| A2 队列 | `product.candidates.activation_queue_limit` | `1` | int≥1 | 同一任务同时 `ACTIVE` 问题数（架构约束：首期恒为 1，不由产品项决定） | 固定 |
| A3 首波呈现 | `product.opening.mode` | `anchor_then_expand` | `anchor_then_expand` / `opening_set` | `commit_initial_candidates` 数量校验与 Skill 指导 | 暂定 |
| A3 补充 | `product.opening.opening_set_size` | `3` | int 1–8 | `opening_set` 时首批上限 | 暂定 |
| A4 首期专门策略名单 | `policy.enabled` | `["general-balanced"]` | 列表 | 可绑定策略；未在其中返回 `POLICY_NOT_FOUND` | 暂定 |
| A5 全局默认启用信息 | `product.info_library.global_defaults_enabled` | `false` | bool | 首期只支持任务级手动引用 | 暂定 |
| A6 任务完成/归档/恢复 | `product.lifecycle.allow_reopen_completed` | `false` | bool | 完成/归档是否可继续；未确认前 false | 暂定 |
| A6 补充 | `product.lifecycle.archive_keeps_info_reusable` | `true` | bool | 归档任务对可复用节点的影响 | 暂定 |
| A6 补充 | `product.deletion.promoted_info_survives_task_delete` | `true` | bool | 删除任务时已晋升节点是否保留 | 暂定 |
| A7 首版 UI 边界 | 无配置（路线图） | Phase 1 最小 Panel | — | 见 Phase 1 计划 | 待确认 |
| A8 导出隐私默认 | `export.include_raw_quotes_default` | `false` | bool | 导出默认不含原话；显式参数才纳入 | 暂定 |
| A8 补充 | `export.include_evidence_default` | `true` | bool | 导出预设默认包含证据摘要 | 暂定 |
| 候选数量（C4） | `product.candidates.brainstorm_min` / `brainstorm_max` / `target` | `2` / `4` / `3` | int（min ≤ target ≤ max ≤ 8） | Server 校验候选数量；Skill 提示 | 暂定（SPEC 设计默认） |
| 候选组过期 | `product.candidates.set_ttl_days` | `30` | int / null | 过期懒判定 | 暂定（设计默认） |
| 待办 TTL | `todos.default_ttl_days` | `7` | int | 新 Todo 过期时间 | 暂定（SPEC 设计默认） |
| 删除/收敛等 | `product.lifecycle.*` | 见配置模板 | — | — | 见上 |
| 上下文预算 | `context.char_budget` | `12000` | int ≥1000 | Context Assembler 预算 | 技术默认 |
| 上下文摘要 | `context.max_recent_answer_summaries` | `3` | int 0–10 | 祖先摘要条数 | 技术默认 |
| 上下文证据 | `context.max_evidence` | `5` | int 0–20 | 证据摘要条数 | 技术默认 |
| 上下文事件 | `context.max_recent_events` | `5` | int 0–20 | 近期事件摘要条数 | 技术默认 |
| 修复重试 | `analysis.max_repair_attempts` | `2` | int 0–5 | 连续 Schema 错误后的建议重试上限 | 技术默认 |
| 网络出站 | `tools.external_retrieval_enabled` | `false` | bool | 默认关闭全部外部网络；启用后低风险公开只读可自动（ADR-014） | 安全默认（ADR-014） |

> 注：`product.*` 表中标“暂定”的值不是用户已确认决定。产品确认后，更新默认值与 `CHANGELOG.md`，保留配置覆盖能力。

### 配置示例（`config.toml` 节选）

```toml
[server]
host = "127.0.0.1"
port = 18741

[product.opening]
# [暂定] 待产品确认：anchor_then_expand | opening_set
mode = "anchor_then_expand"
opening_set_size = 3

[product.candidates]
# [暂定] 待产品确认
selection_mode = "multi"
brainstorm_min = 2
brainstorm_max = 4
target = 3
set_ttl_days = 30

[product.info_node]
# [暂定] 待产品确认：confirm_all | recommended | type_based
activation_policy = "recommended"

[policy]
enabled = ["general-balanced"]

[export]
# [暂定] 默认不含用户敏感原话
include_raw_quotes_default = false

[context]
char_budget = 12000
max_recent_answer_summaries = 3
max_evidence = 5
max_recent_events = 5

[analysis]
max_repair_attempts = 2

[tools]
# 默认关闭全部外部网络；启用后低风险公开只读可自动（ADR-014）
external_retrieval_enabled = false
```

### 无代码硬编码约束

- 所有上述默认值集中在 `src/askme/config.py`（Phase 1）的常量与配置 Schema 中；业务代码不得散落数字/枚举默认。
- 新增产品行为分支必须接入配置并写入本 ADR 或新产品 ADR。
- `provisional_settings` 返回当前生效的关键暂定项 + `provisional: true`；UI 展示提示文案。
- 测试需要覆盖至少：`activation_policy` 三种模式、`opening.mode` 两种模式、`selection_mode`、候选数量上下限、导出默认值。

## 影响

- 代码模块：`config.py`、`application/settings_service.py`、各服务读取配置。
- 数据模型：`task_settings`（Phase 1，创建时的覆盖快照）、`workspace_settings`（Phase 2，随 `0002_phase2.sql` 延期）。
- API/协议：`askme_get_task` / `askme_create_task` 返回 `provisional_settings`；`askme_create_task` 可传 `opening_mode`（任务级覆盖）。
- 用户体验：UI 标注暂定配置；产品决策变更不改代码。
- 安全/隐私：导出默认不含原话；网络默认关闭。
- 迁移/兼容：配置新增键有默认值；旧任务无 `task_settings` 时回落全局配置。

## 测试与验收

- 配置加载优先级测试；
- 修改 `opening_mode` 与候选数量后 `commit_initial_candidates` 接受/拒绝数量变化；
- `activation_policy=confirm_all` 时新节点全部 `PENDING_CONFIRMATION`；`recommended` 时低风险普通节点 `ACTIVE`、敏感/信念节点 `PENDING_CONFIRMATION`（不可由提案提权）；
- `export.include_raw_quotes_default=false` 时导出不含原话；
- 未知配置值启动时报清晰错误（不静默回落）。

## 后续行动

- Phase 1：实现 `config.py` + 默认模板 + `provisional_settings` 输出。
- 产品确认后：更新本 ADR 默认值与 `CHANGELOG.md`，保留用户配置覆盖。

## Errata

- Later provisional keys include `product.candidates.max_open_questions`, `product.branch.multi_branch_enabled`, learning context budgets (`context.learning_strategy_instruction_budget`, `context.learning_context_state_budget`), and related settings; `config.example.toml` and `src/askme/config.py` are the current reference.
- Default `product.candidates.brainstorm_min` is 1 (with brainstorm max 4, target 3); see the defaults in `src/askme/config.py`.
