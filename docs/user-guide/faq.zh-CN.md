# 常见问题与排查

[English](faq.md) | 简体中文

## 安装与启动

**`uv run askme serve` 提示端口被占用怎么办？**  
先查 `uv run askme status` / `uv run askme stop`，或修改 `<data-dir>/config.toml` 的 `[server] port` 后重启。

**数据存在哪里？可以换目录吗？**  
默认 `~/.askme`；可用 `--home <dir>`、`ASKME_HOME` 或 `[storage] data_dir`。切换目录后运行 `askme init`。

**浏览器进入欢迎页而不是工作台？**  
本地会话可能过期或后端不可达。点击**进入工作台**或重试；后端未启动时运行 `uv run askme serve`。

**如何重新配对或刷新访问？**  
`uv run askme pair` 为另一个本地浏览器生成一次性配对码；`uv run askme auth revoke` 撤销所有面板会话。轮换运行时 token 需停止 daemon，删除 `<data-dir>/runtime/*.token`，再运行 `askme init`。

## 工作台行为

**面板锁定 / HTTP 423 是什么原因？**  
没有活跃面板租约。Hermes 重新输入 `/askme`（20 秒无心跳后租约过期）；Claude Code / Codex / 通用宿主重新调用 `askme_host_open_panel`。

**为什么新建任务后只有核心问题？**  
这是两段式开题。先点击核心问题设置默认追问方式，再点**开始追问**，AskMe 为宿主 Agent 排队 `OPENING` 工作项；Agent 提交首批问题后才会出现。

**点开始追问提示缺少追问方式？**  
先在核心问题上设置默认追问方式；若选自定义，说明不能为空（≤2000 字符）。

**草稿丢失了？**  
草稿保存在当前标签页的 `sessionStorage` 中；同一标签页刷新或切换语言不丢，关闭标签页、提交、放弃或清空回答会清除。

**回答丢失或被标记过期？**  
AskMe 不会静默覆盖新状态：其他写入先改变了任务 revision 时，后一个请求返回 `STALE_REVISION`，刷新任务后重试。面板提交的回答会先保存，分析失败不会丢失回答原文。

**可以同时回答两个问题吗？**  
某题待分析时可以回答其他分支的 `ACTIVE` 问题，但同一题在待分析提交/放弃前不能重复回答；需要重答可点**放弃此分析**。

## 教练型材料

**PDF 提取为什么失败？**  
只支持带可提取文本层的 PDF。加密、损坏、扫描版/无文字、不支持类型、空文件或超过 15 MB 的文件都有明确报错；可改为粘贴文本或导出文本版。提取文本超过 60000 字符会截断。

**支持哪些本地路径？**  
绝对路径的 `.pdf` / `.txt` / `.md`；`file://` URL、JSON 转义路径（双反斜杠或带引号）会自动规范化，相对路径出于安全考虑被拒绝。

**为什么 Agent 看不到整本书？**  
为控制 Context Packet 预算，默认只注入当前问题关键词附近的确定性节选（12000 字符）。完整材料保存在任务设置中；Agent 需要时可用只读文件工具读取 `coach_material_path`。

## 结果与导出

**结果一直停在「等待未完成分析」？**  
结果屏障会等待待分析提交或取消。若 Agent 未连接，先连接 Agent 或放弃待分析；结果请求会自动继续。

**结果为什么被标记为过期？**  
快照固定后图谱又发生变化。AskMe 不会自动 rebase；生成新版本即可，旧版本仍可查看。

**如何导出用户原话？**  
设置 `include_raw_quotes=true` 并完成确认挑战（或在面板确认）；CLI 使用 `--include-raw-quotes --challenge-id <id>`。默认不包含原话。

**有哪些导出预设？**  
`conclusion` 与 `full`（Markdown 或 JSON）；不支持的预设/格式返回 `SCHEMA_VIOLATION`。

**可以界面英文、内容中文吗？**  
可以。结果 Markdown 下载支持 `lang=en` / `lang=zh-CN`；任务导出支持 `lang` / `--lang`。只本地化生成标题，用户与 Agent 内容保持原语言。

## 语言

**界面语言如何决定？**  
顺序：`?lang=` > `localStorage["askme.lang"]` > `navigator.language` > `en`。中文 locale 选 `zh-CN`，其余选 `en`；工作台提供语言切换按钮。

**为什么切换界面为英文后内容还是中文？**  
内容语言与 UI 语言有意解耦：AskMe 不机器翻译用户原文或 Agent 输出。宿主 Agent 依据 Context Packet 的 `output_language` / `language_directive` 用用户主导语言生成内容。

**我想新增或修改界面文案。**  
同时修改 `src/askme/web/i18n/en.json` 与 `zh-CN.json`，通过 `data-i18n*` 或 `I18n.t()` 引用，并运行 `uv run python scripts/check_i18n.py`。见 [contributing/i18n-guide.md](../contributing/i18n-guide.md)。

## 宿主接入

**MCP 暴露多少个工具？**  
`schemas/mcp-tools.v1.json` 共 33 个工具契约，运行时注册 20 个；包括通用宿主工具 `askme_host_open_panel`、`askme_host_next_work_item`、`askme_host_close_panel`。

**Hermes 输入 `/askme` 没反应？**  
只识别精确的 `/askme`。检查 gateway 是否重载、插件目录名 `askme-host`、`plugins.enabled`、`allow_gateway_injection: true` 与 skill 目录。见 [getting-started/hermes-plugin.md](../getting-started/hermes-plugin.md)。

**提交分析返回 `STALE_REVISION`？**  
重新读取 Context Packet，按最新 revision 重建 AnalysisDelta，不要原样重试；skill 写有重试流程。

**为什么我写英文，Agent 却输出中文？**  
确认 Agent 遵循 Context Packet 的 `output_language` / `language_directive` 与新版 `skills/askme/SKILL.md`。指令本身是中文不代表输出必须是中文。

## 错误与诊断

运行 `uv run askme doctor` 校验投影、事件与检查点一致性。常见错误码：

| 错误码 | 含义 |
|---|---|
| `SCHEMA_VIOLATION` | 请求或载荷校验失败，修正输入或 Schema |
| `STALE_REVISION` / `STALE_BRANCH_REVISION` / `STALE_QUESTION_REVISION` | 状态已变化，重读上下文后重试 |
| `ANALYSIS_PENDING` | 该回答/问题已有待分析 |
| `RESULT_BARRIER_PENDING` | 未完成分析阻塞结果快照 |
| `STALE_RESULT_BASE` / `STALE_REFERENCE` | 快照后图谱变化，需要重新生成结果 |
| `IDEMPOTENCY_CONFLICT` | 同一幂等键对应不同请求指纹 |
| `CONFIRMATION_REQUIRED` / `CONFIRMATION_INVALID` | 缺少、无效或过期的确认挑战 |
| `LEGACY_READ_ONLY` | 多分支任务需对账恢复后才能写入 |
| `UNAUTHORIZED` / `CSRF_INVALID` / `SESSION_INVALID` | 会话或 CSRF 问题，重新进入工作台 |

界面错误优先按 `details.message_key` 本地化，其次按 `error.code.*`，最后显示服务端原文。