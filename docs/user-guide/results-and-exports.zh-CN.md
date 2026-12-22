# 结果与导出

[English](results-and-exports.md) | 简体中文

AskMe 有两条输出路径：**版本化结果产物**（结构化的最终成果）与**任务导出**（任务快照 Markdown/JSON）。两者默认都不包含用户原话。

## 结果请求与产物

1. 在工作台点击**生成最终结果**，创建结果请求。
2. 若仍有未完成分析，请求在屏障处等待（`WAITING_FOR_ANALYSIS`），直到分析进入终态或被放弃/取消；随后固定不可变快照（图谱 revision、graph hash、任务 revision 与各类计数）。
3. 服务端为宿主 Agent 排队 `RESULT` 工作项。Agent 调用 `askme_get_result_context` 读取快照、必填分区、来源引用、`output_language` 与 `language_directive`，再通过 `askme_commit_result` 提交。
4. 提交后的产物不可变并带版本号（`version_no` 递增；旧版本永不覆盖，状态变为 `SUPERSEDED`）。
5. 快照固定后图谱若再变化，请求标记为 `STALE`（`STALE_RESULT_BASE`）；AskMe 不会自动 rebase，需要基于当前图谱生成新版本。

### 结果分区

两种任务模式使用相同的 10 个 key，标题与 Markdown 标题按模式本地化：

| Key | 谋定型标题 | 教练型标题 |
|---|---|---|
| `task_restatement` | 任务重述 | 任务重述 |
| `evidence_supported` | 已确认事实 | 已掌握 / 已证明的理解 |
| `user_preferences` | 用户偏好 | 学习方式偏好 |
| `user_constraints` | 约束与边界 | 当前约束与前置缺口 |
| `assumptions` | 执行假设 | 诊断假设 |
| `open_questions` | 待确认问题 | 误解与知识缺口 |
| `conflicts_and_conditions` | 冲突与条件 | 矛盾与条件 |
| `recommendations` | 执行建议 | 学习地图与建议 |
| `next_steps` | 下一步行动 | 下一步练习与复习 |
| `sources_and_versions` | 来源和版本 | 来源和版本 |

`task_restatement` 为字符串，其余 9 个分区为字符串数组。来源引用必须指向快照中有效的 `answer:`、`analysis:` 或 `info_version:` ID。

### 结果状态

结果请求：`WAITING_FOR_ANALYSIS`、`QUEUED`、`CLAIMED`、`GENERATING`、`READY`、`FAILED`、`STALE`、`CANCELLED`；产物：`GENERATING`、`READY`、`FAILED`、`SUPERSEDED`。

### 结果 Markdown 下载

`GET /api/v1/panel/result-artifacts/{artifact_id}/download?format=md|json` 下载产物。`format=md` 时可传 `lang=en` 或 `lang=zh-CN` 本地化生成标题与固定文案；用户或 Agent 的内容不会被翻译。不传 `lang` 时返回存储的 `content_markdown`。工作台下载链接会自动带上当前 UI 语言。

## 任务导出

`POST /api/v1/panel/tasks/{task_id}/export` 或 CLI：

```bash
uv run askme export <task_id> --format markdown --preset conclusion --lang en
```

- **格式**：`markdown`、`json`。
- **预设**：`conclusion`（仅 ACTIVE 信息节点与结论视图）、`full`（全部信息节点与事件摘要元数据）。
- **原话**：`include_raw_quotes` 默认 `false`。设为 `true` 需要确认挑战（`POST /api/v1/confirmations/{challenge_id}/approve`），或面板发起的导出走面板会话确认路径；CLI 使用 `--include-raw-quotes` 配合 `--challenge-id`。
- **语言**：`lang`（或 CLI `--lang zh-CN|en`）本地化生成标题与固定文案；JSON 中的数据值保持原内容语言。
- 导出会在数据目录 `exports/` 下生成文件，记录 SHA-256、任务 revision 与 `ExportCreated` 事件；导出不改变任务 revision。

## 不被翻译的内容

UI 标签、结果分区标题、导出标题与错误 `message_key` 提示跟随请求的 UI 语言。用户回答、问题、信息节点内容、结果内容与 Agent 反馈按原始语言保存和展示。宿主 Agent 遵循 `output_language` / `language_directive`，让生成内容使用用户主导语言。