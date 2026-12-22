# 追问方式

[English](questioning-methods.md) | 简体中文

追问方式告诉宿主 Agent 如何组织后续问题。AskMe 不再为每个模式提供六种固定题型：每个任务模式只有一个自适应内置方法，另加可选的自定义说明。

## 各任务模式的方法

| 任务模式 | 方法 | 默认 | 指令要点 |
|---|---|---|---|
| 谋定型 | `handoff`（谋定追问） | 是 | 根据回答在目标、约束、偏好、取舍、风险与反例之间自适应决定最该问清什么；避免重复；问具体且能改变方案的问题 |
| 谋定型 | `custom` | 否 | 按用户自定义说明追问（不能为空） |
| 教练型 | `coach`（教练追问） | 是 | 结合材料与回答自适应诊断、拆先修、追问依据、要求复述/迁移；不按固定题型打卡 |
| 教练型 | `custom` | 否 | 按用户自定义说明追问（不能为空） |

方法按问题解析：问题级覆盖优先；否则任务默认；否则模式默认。若任务默认是 `custom` 但说明为空，自动回退到该模式的内置方法。

## 设置方法

- **任务默认**：在工作台点击核心问题，选择内置方法或自定义并应用。自定义说明长度 1–2000 字符；选择内置方法时，弹窗先展示只读的默认指令。
- **问题级覆盖**：打开任意问题节点，在聚焦视图里选择追问方式。覆盖过的问题在任务默认变化时保持自己的选择；未覆盖的问题跟随默认。
- **API**：`GET /api/v1/panel/questioning-methods`、`PUT /api/v1/panel/tasks/{task_id}/questioning-method`、`PUT /api/v1/panel/tasks/{task_id}/questions/{question_id}/questioning-method`。

## 指令如何传给宿主 Agent

服务端把方法解析为：

- `questioning_method`：规范 ID（`handoff`、`coach`、`custom`）；
- `questioning_method_label`：本地化标签；
- `questioning_method_instruction`：指令文本，末尾附加全局输出语言指令。

这些字段出现在 Context Packet 的 `opening`、`turn.active_question` 与 `turn.pending_analysis` 中，宿主 Agent 将其作为追问行为指令。

自定义说明只决定“怎么追问”，不能覆盖输出 Schema、来源与证据规则、禁止编造、禁止替用户作答等硬约束；每个 AnalysisDelta 仍由服务端校验。

## 旧方法键

旧任务可能保存历史方法 ID，AskMe 按任务模式规范化：

- 旧 ID：`opinion`、`concept`、`decision`、`design`、`exploration`、`general`、`clarify`、`taste`、`scope`、`tradeoff`、`redteam`、`diagnostic`、`socratic`、`scaffold`、`feynman`、`transfer`。
- 谋定型映射到 `handoff`；教练型映射到 `coach`；`custom` 保持 `custom`。

界面使用规范方法并显示本地化标签；API 保持对旧 ID 的向后兼容。

## 输出语言

指令块之后会附加 Context Packet 的全局 `language_directive`（`output_language` 为 `zh` 或 `en`）。指令本身含中文，但 Agent 必须用用户主导语言生成面向用户的文本，不得翻译或改写用户原文。见 [架构：上下文与分析](../architecture/context-and-analysis.md)。