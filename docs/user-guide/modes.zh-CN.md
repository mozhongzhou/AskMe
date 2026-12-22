# 任务模式与访谈模式

[English](modes.md) | 简体中文

AskMe 区分三个相关设置：**任务模式**（想要什么产出）、**访谈模式**（候选如何生成）与**开题模式**（首批问题数量）。

## 任务模式

| 任务模式 | 默认追问方式 | 适用场景 | 结果标题 |
|---|---|---|---|
| **谋定型（handoff）** | `handoff` | 把方案、决策、文案或设计想清楚，产出可交给执行者的交接包 | 执行交接包 |
| **教练型（coach）** | `coach` | 围绕给定材料，通过诊断、拆先修、追问依据、复述与迁移真正理解 | 学习诊断报告 |

任务模式保存在任务设置 `task.mode` 中。两种模式共用图谱、回答、分析、工作项与结果机制，只在默认值、Agent 指令、材料处理与结果分区标题上不同。

### 教练型材料

教练型任务需要学习材料，可通过以下方式提供：

- 直接粘贴文本；
- 上传 `.pdf`（浏览器把字节发到 `POST /api/v1/panel/coach/extract`，服务端用 `pypdf` 提取文本层，超过 60000 字符截断，并对空文件、加密、损坏、扫描版/无文字、不支持类型或过大文件给出明确错误）；
- 填写本地 `.pdf` / `.txt` / `.md` 路径（自动规范化引号、JSON 转义反斜杠与 `file://` URL；单文件上限 15 MB）；
- 填写来源链接作为参考信息。

材料超过 12000 字符时，Context Packet 会按当前问题关键词确定性抽取相关段落，而不是注入全文。完整材料与 `coach_material_path` 保存在任务设置中；结果快照包含 `coach_material_path`，宿主可用只读文件工具按需读取。

## 访谈模式

| 模式 | 含义 |
|---|---|
| **发散（brainstorm）** | 生成更广的后续追问角度（默认范围 1–4，目标 3） |
| **审议（deliberation）** | 收窄并比较选项（默认范围 3–4，目标 3） |

访谈模式影响候选生成提示与校验范围，不改变状态机。可在工作台模式弹窗中调整（`PUT /api/v1/panel/tasks/{task_id}/interview-mode`）。

## 开题模式

| 模式 | 行为 |
|---|---|
| **anchor_then_expand**（默认） | 首批只生成 1 个锚点问题，回答后再扩展 |
| **opening_set** | 首批生成 `product.opening.opening_set_size` 个问题（1–8，默认 3） |

开题模式来自配置（`product.opening.mode`）与任务设置。两种模式下，设置默认追问方式并点击**开始追问**后，面板只排队一个 `OPENING` 工作项。

## 并发与任务生命周期

- 任务状态：`CREATED`、`ACTIVE`、`PAUSED`、`STAGE_CONVERGED`、`COMPLETED`、`ARCHIVED`。
- 默认启用多分支（`product.branch.multi_branch_enabled = true`）：每个分支最多一个 `ACTIVE` 问题，不同分支并行推进。若关闭开关时任务已有多分支/多个 `ACTIVE` 问题，任务进入 `LEGACY_READ_ONLY`，需在面板或宿主中对账恢复。
- 暂停停止后续流程；恢复后重新激活。面板删除任务为软删除，并取消未完成工作项。

## 相关文档

- [追问方式](questioning-methods.zh-CN.md)
- [学习策略](learning-strategies.zh-CN.md)
- [结果与导出](results-and-exports.zh-CN.md)
- [架构：学习引擎](../architecture/learning-engine.md)