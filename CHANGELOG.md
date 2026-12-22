# Changelog

本项目遵循 [Semantic Versioning 2.0.0](https://semver.org/lang/zh-CN/)。当前处于 `0.y.z` 初始开发阶段，公共 API 尚未稳定，版本号可能随迭代快速变化。

> 历史条目按当时版本记录，部分行为、路径与计数后来已演进；当前行为以代码与当前文档（`docs/README.md`）为准，旧 ADR 的差异见各 ADR 的 Errata。

## [0.3.0-rc.1] — 2026-12-23

### 新增
- **显式 key i18n 与后端结构化（方案 B）**：`src/askme/web/i18n/` 词典 + runtime、后端错误 `details.message_key`/`params`、学习计划 `summary.chip_specs` 与 `recommendation.reason_code/reason_params`（保留旧 `chips`/`reason` 兼容）、绑定 `friendly_name_key`/`surface`、结果与导出 Markdown `lang` 本地化（`src/askme/i18n.py`，CLI `--lang`）、结果下载/导出 `lang` 参数。
- **工作台交互修复**：任务 meta 完整本地化（不再半中文）、学习模式 toast 正确拼接、草稿按问题持久化到 `sessionStorage`（刷新/切语言不丢）、结果版本时间按本地时区/语言格式化、欢迎页语言切换、英文顶栏换行修复、用户内容不再被 UI 翻译流程改写。
- **教练型本地 PDF 材料直读（web v7.58，新增依赖 `pypdf`）**：新建任务教练字段支持选择 `.pdf`（浏览器读字节 → `POST /api/v1/panel/coach/extract` 服务端用 pypdf 抽取文本层填入材料框，超过 60000 字自动截断并提示；扫描版/加密 PDF 给出明确报错）以及填写本地路径 `coach_material_path`；创建任务时后端自动把本地 PDF/TXT/MD 抽成 `coach.material` 并保留 `coach.material_path`；旧任务把本地路径存在 `coach.source_url`（带引号/双反斜杠）会自动规范化并按路径回退抽取；Context Packet 与 RESULT 快照新增 `coach_material_path`，`recommendation.material_excerpt` 也能从本地路径抽取；SKILL（主仓 + Codex 插件 + Hermes profile）补充「material 为空且有 `coach_material_path` 时用宿主只读 `read_file` 读 PDF」规则；新增 coach material 集成测试。Claude Code / Codex 插件副本统一同步为同一份 `skills/askme/SKILL.md`，并由 `scripts/sync_integrations.py --check` 在 CI 中校验一致。
- **面板展示前提检查与冲突（web v7.56，无迁移）**：图谱投影补上 `conflicts`（Analysis 节点 `data.conflicts` + 响应顶层 `conflicts` 列表，含 `conflict_kind/status/description/conditions/node_refs/resolution_*`）；问答聚焦弹窗在最近一次分析完成后展示「前提检查」（5 种状态中文标签 + 主张 + 说明）与「发现的冲突」（5 类冲突 + 状态 + 描述 + 成立条件 + 涉及信息节点名称）；信息节点详情新增「相关冲突」区（按 `info_node:` / `info_version:` 引用匹配）；仅只读展示，不改变冲突状态（冲突消解/管理 UI 仍属 P2）；新增图谱投影与前端资产契约测试。
- **两种任务模式（谋定型 / 教练型，web v7.33）**：新建任务可选任务类型。谋定型输出「执行交接包」（目标/约束/偏好/成功标准/执行建议与下一步 prompt/spec）；教练型要求粘贴学习材料或填链接，首批只生成 1 个引用材料的诊断问题，回答后判定正确/部分正确/误解/不会，用 CAPABILITY / UNKNOWN 记录理解与缺口，后续最多 2 个自适应问题，结果输出「学习诊断报告」。任务设置新增 `task.mode` / `coach.material` / `coach.source_title` / `coach.source_url`；教练型默认追问方法后来在 v7.38 收成为 `coach`（教练追问），旧方法键按模式映射。
- **长材料节选与结果分区**：Coach 材料超过 12000 字时按当前问题关键词选相关段落注入 Context Packet；结果 Markdown 标题与分区按任务模式切换（执行交接包 / 学习诊断报告），handoff 分区改为「已确认事实 / 用户偏好 / 约束与边界 / 执行假设 / 待确认问题 / 执行建议 / 下一步行动」。
- **任务模式 UI 与重试入口（web v7.34）**：任务标题元信息显示「谋定型 / 教练型」；结果按钮按模式改名；回答待分析卡片新增「重新唤醒协作 Agent」按钮（调用 retry-delivery 重排 outbox 并重置卡住的 Work Item）。
- **面板会话级 Host 路由（0.5.26，migration 0008）**：Panel Session 记住当前 `/askme` host offer；新建任务服务端自动绑定、切换任务 stale 自动重绑、一个 Hermes 会话可服务多个任务；插件同一会话串行注入 Work Item。修复换上下文/新建任务后无 binding、outbox 挂空的问题。
- **问题发散与反重复（web v7.31）**：全局近重复候选硬拦截（相似度 ≥0.68 拒绝）、开放问题硬上限 6、question_history 扩至 200、头脑风暴候选 1–4；信息节点引用可追溯（问题 Focus 显示依据信息节点，右栏显示被引用次数）。
- **中断回答后可直接改选 不会/不确定（web v7.30）**：放弃分析自动进入重新回答模式；修复 re-answer 模式下非回答确认框不显示。
- **头脑风暴并发分析（插件 0.5.27→0.5.29）**：主会话继续显式处理第一条 Work Item；同会话其余待处理 Work Item（含同一会话绑定的多个任务）由后台派发器并行启动独立 `hermes -z` CLI Worker 子进程执行（最多 `ASKME_MAX_WORKERS=3`，含主会话），CLI Worker 通过 AskMe MCP deferred tools 提交并在未提交退出时自动 release 重新排队。已移除在后台线程调用 `ctx.subagent_lifecycle` 的做法（Hermes 官方文档要求子代理只能在活跃 Agent hook/tool 中启动）。
- **回答选项与自定义文字互斥清晰化（web v7.43）**：推荐回答选项支持再次点击取消；在“你的回答”输入文字会自动取消已选推荐选项并改为 FREE 提交；CHOICE 提交只发送选中选项（`raw_text` 由后端填入选项文本，不携带输入框残留文字）；新增“将提交：…”摘要条实时显示最终提交的是推荐回答还是自定义回答；选择“跳过/不会/没听懂”时也清除选项选中。
- **引入 KaTeX-Agent-Skill（MIT）参考与归属**：核实上游 `sohampatwardhan/KaTeX-Agent-Skill` 为 MIT（Copyright (c) 2026 Soham Patwardhan）；vendor `third_party/katex-agent-skill/`（LICENSE、SKILL.md、references/support-table.md），补 `THIRD_PARTY_NOTICES.md` 与 KaTeX 0.19.0 LICENSE；AskMe skill 内置 `references/katex-support-table.md` 并同步 profile 与 Claude/Codex 插件包；§5.1 指向支持/不支持命令表。
- **策略组合（web v7.55，迁移无）**：支持主学习策略 + 最多 3 个可组合增强（`learning.strategy_modifiers`：scaffolding/feynman_teachback/mastery/socratic/retrieval_spaced/metacognition/contrastive），新增 `CompositeEngine` 合并 on_analysis/context_state/plan，Context 指令追加 `【组合增强 …】` 段并保持预算截断；API 目录返回 `modifier_ids/max_modifiers`，PUT learning-strategy 接受并校验 `modifiers`，任务详情/计划返回组合信息；前端学习模式弹窗新增「组合增强」chips（最多 3 个）、顶栏显示 `+N` 与完整名称 tooltip；学习路径 plan 展示增强状态/标签；新增组合引擎/上下文/API 测试。
- **测试覆盖增强**：新增 `tests/integration/test_learning_strategies_all.py`（16 个策略参数化 roundtrip/序列化 + 掌握阈值、支架层级、苏格拉底回落、论文三阶段、复习间隔、错因统计、元认知循环边界）；新增 `tests/contracts/test_frontend_assets.py`（HTML 唯一/必需 ID、脚本模块顺序与版本一致、JS 静态 DOM 引用、node --check 语法、学习 UI 控件检查）；新增 `learning-plan` 缓存键命中与失效断言（主策略 / modifiers / task revision / graph_revision 变化均绕过缓存，见 `test_learning_plan_cache_key_covers_strategy_modifiers_and_revisions`）。
- **主图谱先修可视化（web v7.54）**：graph 投影把 `question_prerequisites` 的 goal→prerequisite 边标注 `data.label="先修"`、`prerequisite=true`（并给缺失父边的显式先修补边）；前端主图谱在对应树上绘制虚线边与中点 2 字「先修」标签（`edge-label`），不增加长文本；保留学习路径树与回访按钮；新增图谱边标注测试。
- **间隔复习自动回流（迁移 0013）**：新增 `review_queue` 表与 `ReviewQueueService`；`retrieval_spaced` 模式在任务当前没有 ACTIVE/QUEUED 问题时，由 graph 轮询或分析提交自动把到期知识点的原问题物化为一条「复习：…」ACTIVE 新问题（复制选项/追问方式、挂原问题父节点），不再依赖 LLM 主动插入候选；回答复习题后自动更新原题复习间隔（下次到期日）并把队列项标 DONE；防重复（同 due_at 唯一）。新增队列 roundtrip 集成测试。
- **大任务学习路径性能（web v7.53）**：先修深度递归改迭代并硬上限 `MAX_DEPTH=20`；`build_question_items` 最多取最近 `MAX_PLAN_QUESTIONS=400` 道题；`GET learning-plan` 支持 `limit/offset` 分页与 15 秒 revision-keyed LRU 缓存（32 条，任务 revision/graph_revision/策略变化自动失效）；前端学习路径弹窗首屏 100 条 +「加载更多」懒加载；新增深度/上限/分页测试。
- **Context 学习策略体积预算**：新增 `context.learning_strategy_instruction_budget`（默认 1600）与 `context.learning_context_state_budget`（默认 1400）；超限时确定性截断 Skill 指令与 context_state（先截字符串再按最长列表逐项裁剪），并在 `budgets.truncations` 标注 `learning_strategy.instruction` / `learning_strategy.context_state`；新增预算截断集成测试。
- **大文件模块化拆分（web v7.52）**：`app.py` 抽出 `routes_learning.py`（学习策略/学习路径/AI 推荐 7 路由）、`routes_graph.py`（图谱/分支/兼容 3 路由）、`routes_results.py`（结果请求/产物 6 路由）、`routes_host.py`（Host 桥/面板模式/绑定 30 路由），`app.py` 2115→约 1450 行；前端抽出 `workbench-math.js`（KaTeX 渲染）、`workbench-graph-core.js`（图几何/测量/防碰撞）、`workbench-results.js`（结果弹窗/版本历史）、`workbench-learning.js`（学习模式/学习路径/AI 推荐），`workbench.js` 约 4280→3500 行；HTML 按依赖顺序加载（v7.52）。
- **AI 自动推荐学习模式（web v7.51，插件 0.5.31）**：问答模式与学习模式选择界面新增「✨ AI 帮我选学习模式」；面板请求 `POST/GET /api/v1/panel/tasks/{task_id}/recommend-strategy`，Hermes 插件后台轮询 `/internal/host/strategy-recommendations`，调用宿主 LLM 从 16 个模式中按目标/任务类型/材料选择并返回 `strategy_id + reason`；`/internal/host/strategy-recommendations/{task_id}/complete` 校验合法 id 后自动写入 `learning.strategy` 并标记 applied；支持失败/超时提示，未知 id 拒绝；新建任务弹窗可预选「AI 帮我选」。新增 API 集成测试与插件 handler 单测。
- **学习模式确定性引擎 v2（web v7.50，迁移 0012）**：每个策略模块新增独立 ENGINE（`BaseStrategyEngine`/`CounterEngine` 复用）；先修倒推新增 `question_prerequisites` 显式先修 DAG（候选问题创建时自动落边）、frontier/retry_ready/recommended 确定性推荐与回访；掌握学习连续 2 次 MASTERED 阈值与进度；支架式 hint_level 0–3 升级；苏格拉底 probe_depth 第 3 次回落；费曼教回轮次；论文三遍 pass_stage 阶段推进；案例/PBL、项目式、假设验证、对比辨析、交错练习、概念图、元认知、考试刷题错因统计（error_tag）与检索练习真实 due_at 间隔调度；Context 注入 `learning_strategy.context_state` 动态状态；新增学习路径弹窗与 `GET /api/v1/panel/tasks/{task_id}/learning-plan`。
- **可插拔学习模式 v1（web v7.49，迁移 0011，16 个策略含默认自适应）**：新增 `src/askme/application/learning_strategies/` 模块化策略包（prereq_backward/mastery/scaffolding/socratic/feynman_teachback/paper_3pass/case_pbl/project_based/inquiry/contrastive/retrieval_spaced/interleaving/concept_map/metacognition/exam_drill + adaptive），每个模式含元数据与完整 Skill 指令；`context.learning_strategy` 注入宿主 Agent；`answer_feedback.strategy_signal` 写入 `question_learning_states` 并在图/Context/聚焦弹窗显示；新增学习模式选择界面（顶栏按钮 + 新建任务预选，卡片/详情/指令预览/切换）；先修倒推支持未掌握时生成先修子问题、掌握后提示回到上层重试。新增 `GET /api/v1/panel/learning-strategies`、`PUT /api/v1/panel/tasks/{task_id}/learning-strategy`。
- **问题节点语义关系 v1（web v7.48，迁移 0010）**：`analysis-delta.v1.1` 新增可选 `question_relations`（每轮最多 4 条，任务上限 60；只允许 `question:<id>` 端点；关系枚举 `REFINES/DEPENDS_ON/CONTRADICTS/PARALLEL/DUPLICATES` 固定映射 2 字短标签 细化/前置/矛盾/并列/重复；`rationale` ≤120 字单行仅存库作悬停依据）；`question_relations` 表 + `QuestionRelationCreated` 事件；Context Packet 追加现有关系；图谱投影输出 `question_relation` 边（最多 24 条）；前端用紫色虚线 + 2 字中点标签绘制，避免堆砌；askme skill §3.2 增加严格使用限制并同步 profile/Claude/Codex 插件。
- **修复信息节点详情按钮失效**：`renderAll` 中不存在的 `maybeAutoOpenCandidates()` 改为 `maybeAutoActivateCandidates()`（曾导致每次刷新渲染报错）；`panel_promote_info_node` / `panel_add_info_reference` 补导入 `EventWriter` 并把默认 `source_channel` 由非法 `"PANEL"` 改为 `"panel"`（曾导致保存到用户层 500 / 信息引用接口异常）；新增面板 context-visibility + promote 集成测试。
- **移除图谱动态效果 + 根节点居中径向布局（web v7.47）**：删除 `动效：开/关` 按钮、节点漂浮 rAF 动画、边流光脉冲、思考节点虚线/点闪烁、信息节点出生缩放等全部图谱动画及 CSS keyframes；布局从「蜂巢在根下方」改为以根节点 (0,0) 为中心的径向树——按子树权重把 360° 分给各分支，沿射线向外递增半径，碰撞只推开且保持根固定；间距滑块改为围绕根节点缩放；视图边界对根对称并在结构变化（新节点/新边/尺寸变化）时自动 fit，使每次更新后根节点位于画布中心、节点向四周延展。
- **KaTeX 渲染对齐本地 katex skill 规范（web v7.46）**：只认 `$...$` / `$$...$$` 为标准公式定界符（`\[...\]` 专用于本地年份题号转义并在正文显示为 `[...]`，不再被误当块级公式）；扫描器处理转义 `\$`、金额边界、空格边界；渲染前自动按本地约定补齐/规范上下限（lim/∑/∏/max/min/sup/inf 强制 `\limits`，积分移除 `\limits`）；KaTeX 解析失败回退原文而不显示红色错误；新增 `scripts/check_katex_content.py/.cjs` 真 KaTeX 严格校验门禁（对库内全部内容提取 `$` 公式，ERROR/STRICT 归零）；AskMe skill 新增 §5.1 数学公式书写规范并同步 profile 与 Claude/Codex 插件包。
- **左右侧栏可收起（web v7.42）**：顶栏新增「左栏」「右栏」切换按钮，侧栏内部也有「‹ 收起 / ›」按钮；收起后图谱画布自动占满剩余宽度并在过渡结束后重新 fit；状态保存在 localStorage（`askme.leftCollapsed` / `askme.rightCollapsed`）。
- **修复跨线程插件状态分裂导致并发失效（插件 0.5.30）**：`ctx.state` 的 `data_dir` 随线程 `HERMES_HOME` 变化，poller 与 `pre_llm_call` 各自读写不同的 `state.json`，导致派发器读不到 bindings（不启动 CLI Worker）、poller 读不到 turn_marks（30 秒后把第二个 Work Item 注入主会话排队）。改为 AskMe runtime 下按 profile hash 固定的 `plugin_state_<hash>.json`，带跨线程/跨进程文件锁；派发器额外直接从后端拉取 ACTIVE bindings 兜底。
- **通用 MCP Host 协议（跨 Agent：Claude Code / Codex / 任意 MCP 客户端）**：新增 3 个 MCP 工具 `askme_host_open_panel` / `askme_host_next_work_item` / `askme_host_close_panel`：打开面板时自动注册 offer、激活通用 host 面板租约（12h）、创建 ticket 并自动绑定；无 Hermes 注入时由 Agent pull 领取 Work Item（claim+delivered+started）；关闭时注销租约并撤销 binding。新增 `GET /internal/host/pending-summary` 供 monitor/hook 查询待处理数量；`askme serve` 写 `~/.askme/runtime/install.json` 供跨宿主启动脚本定位 venv；`HostBindingService` 对 `claude_code/codex/generic` 绑定跳过 90s 心跳过期；MCP 工具调用改在线程池执行避免长轮询阻塞。提供 `integrations/claude-code/askme/`（MCP+skill+hooks+monitor，`claude plugin validate` 通过）与 `integrations/codex/askme/` 插件包及 `docs/getting-started/other-agents.md`。
- **并发执行改 CLI Worker 子进程池（插件 0.5.29）**：后台派发器不再调用 `ctx.subagent_lifecycle`（官方要求仅活跃 hook/tool），改为按 `ASKME_MAX_WORKERS` 上限启动独立 `hermes -z` 进程处理其余 Work Item，worker 退出未提交则自动 release 重排；worker 提示补充 STALE_REVISION / 分支/问题 revision 冲突的重读重试规则。
- **新建工作区显示修复（web v7.41）**：`visibleWorkspaces()` 不再隐藏空的自定义工作区，新建后立即出现在侧栏与新建任务下拉框。
- **公式渲染（web v7.40）**：内置本地 KaTeX 0.19（`/static/vendor/katex/`，含字体），问题标题、选项、追问理由、信息节点、分析 trace、最终结果等文本支持 `$...$`、`$$...$$`、`\(...\)`、`\[...\]` 渲染；静态路由支持子路径与字体 MIME。 注：v7.46 起仅 `$...$` / `$$...$$` 为标准公式定界符，`\[...\]` 专用于年份题号转义（见上）。
- **追问策略收成自适应单策略（web v7.38）**：每个任务类型只保留一个内置追问策略 `handoff`（谋定追问）/ `coach`（教练追问），由协作 Agent 根据回答历史、信息节点和缺口逐步决定下一问方向（目标/约束/偏好/取舍/风险，或诊断/拆前置/追问依据/复述/迁移），不再预选固定题型；`custom` 保留为可选覆盖；隐藏 AI 推荐追问方式入口；所有历史方法键按模式映射到统一策略。
- **追问方法按任务模式拆分（web v7.37）**：谋定型方法集 = 谋定澄清 / 偏好与范例 / 范围与约束 / 取舍与优先级 / 风险与反例 + 自定义；教练型方法集 = 诊断提问 / 苏格拉底追问 / 脚手架拆分 / 复述与讲解 / 应用与迁移 + 自定义。旧任务的历史方法键按模式自动映射；教练型默认方法改为「诊断提问」；面板目录/推荐/校验/上下文指令全部按 task_mode 取对应方法集。
- **底部控件重做（web v7.28）**：按 React Flow ZoomSlider / Radix Slider 结构拆分为独立间距面板与缩放面板，使用自定义滑块（Root/Track/Range/Thumb），修复两端裁切与右侧溢出。

### 调整
- **legacy 旧面板下线**：删除 `src/askme/web/index.html`、`app.js`、`style.css` 与 `/legacy` 路由及测试/CI/文档引用；工作台为唯一 Web 入口。
- **契约解耦与整理**：`policy-manifest.v1.schema.json` 从历史基线包迁入 `schemas/`，`policy/loader.py`、`pyproject.toml` 与契约测试同步；`schemas/README.md` 说明各契约；MCP 工具数保持 33 契约 / 20 对外。
- **文档与门禁**：新增 `docs/getting-started/`、`docs/user-guide/`（双语）、`docs/architecture/`、`docs/contracts/`、`docs/contributing/`；重写 README（英文）+ `README.zh-CN.md`、CONTRIBUTING、SECURITY、AGENTS、`docs/README.md`、ADR 索引与 Errata、`config.example.toml`；新增 `scripts/docs_check.py`、`scripts/check_i18n.py`、`scripts/sync_integrations.py`；CI 增加工作台 JS 语法检查（`runtime.js` 与 5 个 `workbench*.js`）、i18n 检查、文档检查与集成副本一致性检查。
- **测试夹具中性化**：移除测试夹具与公开文档中的本机 Hermes profile 名，统一改为通用 profile 名（同步断言）。
- **许可证变更**：项目许可由 MIT 改为 PolyForm Noncommercial License 1.0.0（非商业用途允许、保留版权与 Required Notice：`Copyright (c) 2026 mozhongzhou`；不是 OSI 认可的开源许可证）。第三方组件（KaTeX、KaTeX-Agent-Skill 等）仍保留各自的 MIT 许可（见 `THIRD_PARTY_NOTICES.md`）。
- **显式 key 语言界面（方案 B）**：移除运行期 DOM 扫描（`workbench-i18n.js` 与 MutationObserver），改为显式 `t()/tn()/data-i18n*` + `src/askme/web/i18n/runtime.js` + `en.json` / `zh-CN.json` 词典（800+ 条 key）；`workbench.html`/`workbench*.js` 源码不保留用户可见中英文硬编码。语言检测顺序 `?lang=` > `localStorage["askme.lang"]` > `navigator.language` > `en`（`zh*`→`zh-CN`，其余→`en`），顶栏语言切换；覆盖工作台、学习/结果/追问方法弹窗、后端内置标签、错误 `message_key`、时间/时长格式化。宿主 Agent 输出语言继续由 Context Packet 的 `output_language`/`language_directive` 跟随用户主导语言。新增 `scripts/check_i18n.py`、`tests/contracts/test_i18n.py`（含 Node runtime 行为测试）与前端资产契约检查；CI 不运行无头浏览器冒烟，可选本地脚本记录在 `docs/contributing/ui-guide.md`（`tests/ui/run_i18n_smoke.py`）。
- **历史文档移出公开仓库**：旧规格/待办/阶段性总结、Phase 0 过程稿、v1.1 基线包、旧 `docs/ARCHITECTURE.md`/`UPDATES.md` 与旧指南移入本地忽略的历史目录（不随仓库分发）；`.gitignore` 覆盖内部记录，`docs/README.md`、README 与 ADR 引用同步更新。
- **文档与仓库整理**：根 `AGENTS.md` 指向 `docs/getting-started/deployment.md`（中文版 `deployment.zh-CN.md`）；`docs/` 重组为 getting-started / user-guide / architecture / contracts / contributing / adr（英文门面 + 用户指南双语，ASCII 文件名），新增 `scripts/docs_check.py` 防回流；历史过程稿与旧指南移入本地忽略目录；README / CLI / 文档同步为 MCP 工具 33 契约 / 20 对外与迁移 0001–0013；`.gitignore` 注释修正。
- **语言自适应（LLM 侧，插件 0.5.32）**：Context Packet 新增 `output_language`/`language_directive` 并追加到 opening、active_question、pending_analysis 与 learning_strategy 指令；SKILL 三副本同步「输出语言」规则（生成内容跟随用户主导语言，不翻译用户原文）；`questioning.py` 的谋定型/教练型指令与 `plugin/askme_host` 推荐提示词不再强制「中文理由」；插件推荐理由长度改为「字符」。工作台 UI 文案使用显式 key 词典（见上）。
- **版权人**：许可证 Required Notice、README 与 pyproject 的版权人/作者定为 `mozhongzhou`。
- **静态资源版本 7.60 / 7.61 注记**：`web v7.60` 曾引入运行期动态语言脚本 `workbench-i18n.js`（全部静态资源 7.59→7.60）；该方案后来被本版显式 key i18n（方案 B）取代并移除。`web v7.61` 为本版最终静态资源版本（`workbench.html` 全部 `?v=7.61`，配合显式 key i18n 与 legacy 旧面板下线）。
- **发布前隐私收尾（web v7.59）**：清理 UI 占位示例中的个人化场景与资料库路径（新建任务标题、教练材料路径/标题、工作区名称），内置学习策略文案去掉「考研」「kaoyan」等个人背景措辞；代码注释去掉 Zotero/Obsidian 等本地工具名；公开文档与接入示例中的本机仓库路径改用 `<ASKME_REPO>` 占位符，Hermes profile 名改为通用 profile 描述，记忆工具描述改为通用「记忆检索 recall/reflect」；`workbench.html` 静态资源版本 7.58→7.59。
- **AI 推荐追问方式（按钮触发，插件 0.5.14）**：根问题弹窗新增「AI 推荐追问方式」按钮，默认不调用 LLM；点击后后端登记 `recommendation.method.request`，插件轮询并由 Hermes 宿主 `ctx.llm.complete_structured` 依据原问题+方法目录返回推荐方法 id 与不超过 80 字理由；面板显示「AI 推荐：…」与「采用推荐并设为默认」按钮；失败显示原因可重试。不新增 API Key 配置，复用当前 Hermes 模型；调用一次成本仅按钮触发时发生。
- **推荐选项硬校验**：后端强制 OPENING 与后续候选每个问题必须有 2–5 条非空 `options`，不满足返回 `ValidationError` / `ANALYSIS_DOMAIN_INVALID`（带 `candidates[i].options` 路径），Agent 必须修正后重试；旧测试夹具通过 `ASKME_RELAX_OPTIONS_VALIDATION=1` 仅测试期放宽，生产默认严格；新增严格模式单测。
- **无状态执行架构（插件 0.5.13）**：`/askme` 主 Hermes 会话只做控制面：轮询器发现 outbox 工作项后只注入 `[AskMe Wake]` 通用唤醒消息，`pre_llm_call` 启动后台调度线程并 block 主会话 LLM；**所有 Work Item（OPENING/ANALYSIS/RESULT）由全新 history=0 子代理执行**，子代理只拿 Work Item 信封并自己读 AskMe DB 的任务 Context Packet；主会话不再读取任务内容，任务切换零历史污染；会话退出时取消未完成子代理。并发上限 `ASKME_MAX_WORKERS` 默认 3。
- **知识缺口保存规则（区分不会 vs 没听懂）**：`SKIP` 不建节点；`UNSURE`（按钮「不会/不确定」）表示看懂了但不会/不确定 → 要求 1 个 `UNKNOWN` 知识缺口节点（引用当前 answer，禁 relations/conflicts），后续问“为什么不会”；`DONT_UNDERSTAND`（没听懂）表示需要解释/举例/补充旧上下文，不记为不会、不建知识缺口节点，Agent 必须在 `answer_feedback` 里给出解释并由面板问题详情展示，候选给解释后的重述问题。前端确认文案、Skill、UNKNOWN 标签「知识缺口」同步。
- **收敛识别 / 公因式**：Context Packet 新增 `question_history`（最近 40 个问题的文本/状态/原因/回答摘要）与 `repeated_themes`（跨问题高频主题词）；Skill 要求发现反复绕同一主题或连续不确定时停止换皮追问，提炼公因式生成 1 个基础问题或 UNKNOWN 节点。
- **推荐选项修复**：CHOICE 仅选选项未输入文字时，后端用所选选项文本作为 `raw_text` 并判定 SUBSTANTIVE，不再误记为空回复。
- **图谱间距滑条**：缩放控件新增「间距」滑块（90%–200%），缩放布局坐标并持久化到 localStorage。
- **问题悬停解释**：鼠标悬停/键盘聚焦问题节点时，在旁边弹出「为什么问这个问题？」卡片（目的/想了解/帮助）。
- **并行执行修复（插件 0.5.12）**：`ctx.spawn_task` 在 Hermes 插件 hook 线程里没有运行中的 asyncio loop，导致 dispatcher 启动抛 `RuntimeError`、并发退回串行。改为 `threading.Thread` + `contextvars.copy_context()` 携带父 Agent 上下文启动 dispatcher；子代理启动后补发 started ack，面板能显示「分析中」。
- **图谱高对比语义色**：核心问题黑底白边白字；待回答橙色；已回答绿色；信息节点蓝色；思考中红色；底部图例同步更新。
- **非回答选项与空回复说明**：跳过/不确定/没听懂记录为 Answer（exit_kind）且不产生信息节点，仍会进入分析以生成下一批候选；空回复由 content_quality（EMPTY/PUNCTUATION_ONLY → 非实质性）判定，面板自由回答禁止空提交。
- **后续方向自动展开**：面板发现候选集后自动选择全部候选生成新问题节点（不再弹出「待选方向」抽屉、不再手动勾选）；后续问题直接连接到被回答的原问题节点，信息节点保持侧枝。
- **信息节点纳入/排除后续分析**：点击信息节点或右栏信息卡切换 `context_visible`（后端持久化到 `task_info_references`），右栏新增说明；未纳入的节点仍留在图谱但不进入后续 Context Packet。
- **前端去技术化**：信息节点只显示「一句话总结/事实/偏好…」等用户标签，不再暴露 `derived_summary`、`未分组`、`active` 等内部枚举。
- **推荐回答选项回归**：Skill 要求 OPENING 与后续候选题尽量生成 2–5 条 `options`（用户口吻、可直接点选）；面板在选项上方标注「推荐回答（可直接点选，也可自己写）」。
- Skill 同步到 profile。

### 修复
- **修复模块拆分后图谱整页渲染失败（web v7.57）**：`workbench-graph-core.js` 的 `svgEl` / `relaxCollisions` 引用了只在 `workbench.js` 闭包里的 `SVG_NS` / `NODE_GAP`，v7.52 拆分后在浏览器里抛 `ReferenceError: SVG_NS is not defined`，导致 `renderAll` 每次失败、整页停在「界面刷新遇到问题」、开始追问按钮不出现；现把常量声明到 graph-core 模块内。新增 Node 运行时冒烟测试直接加载 graph-core 调 `svgEl` / `measureNode` / `relaxCollisions`，防静态检查漏掉此类闭包引用回归。
- **修复 `/agent-status` 500（面板读取与宿主上报均失败）**：`app.py` 的 panel agent-status 与 `routes_host.py` 的 `/internal/host/agent-status` 对 `sqlite3.Row` 调用 `.get()` 触发 `AttributeError`，导致面板每次刷新 500、协作 Agent 模型/思考信息无法显示；改为下标读取并用 `binding_view` 从 `metadata_json` 解析 `host_kind`；新增集成测试覆盖面板读取与宿主上报。
- **修复只改组合增强点击应用不生效（web v7.57）**：学习模式弹窗在主学习策略未变时点击「应用学习模式」直接关闭并丢弃已选组合增强；改为比较主策略 + modifiers 集合（`learningSelectionDiffers`），完全一致才跳过保存；新增 Node 冒烟测试。教练型任务已有默认追问方式时，任务栏空态提示改为「已设置默认追问方式，点『开始追问』」。

## [0.2.0] — 2026-12-19

### 新增
- 独立网页工作台：宿主无关的 Panel UI，本地会话免配对码；系统浏览器单步打开。
- 追问方法：内置观点评价 / 概念学习 / 决策选择 / 方案设计 / 个人探索 / 通用访谈 + **用户自定义追问说明**（≤ 2000 字），随 Context Packet 注入宿主 Agent。
- 核心问题节点可点击统一设置默认追问方法；内置方法提供只读默认指令预览后再确认应用；问题节点可逐题切换。
- 多分支并行：多个 ACTIVE 问题可并行等待回答与分析；独立 Work Item。
- 根节点设置默认追问方式；单题调整作为覆盖保留，不被默认值覆盖。
- 任务删除：面板任务列表与首页均支持软删除，并取消待处理 Work Item / Outbox、撤销宿主绑定。
- 知识图谱式节点动效：节点按各自轨道漂移（连线跟随）、靠近节点冻结、悬停灰黑蒙版聚焦选中节点与邻接关系，可切换动态 / 静态（根节点始终静止）。
- 预置五种工作区类型（学习成长 / 工作项目 / 生活决策 / 创作研究 / 其他）；左侧任务栏按工作区文件夹折叠分组，新建任务直接选择；支持拖拽任务跨工作区归类，支持删除空工作区分类。
- **清理废弃斜杠命令（0.5.10）**：插件只注册 `/askme` 与 `/askme-exit`；移除历史遗留 `/askme-connect` 命令注册（自动绑定已由 `/askme` 完成；`_askme_connect` 仅保留为内部函数，不再暴露为斜杠命令）。
- **并行答题执行层（0.5.9）**：插件在首个 Work Item 的 `pre_llm_call` 启动受控 dispatcher（`ctx.spawn_task`），通过 Hermes 公开 `subagent_lifecycle.launch` 为剩余 ANALYSIS Work Item 启动并行子代理（`ASKME_PARALLEL_SIBLINGS`，默认 2，总并发 3）。子代理继承宿主工具/记忆/MCP，但仍过只读守卫与 AskMe 提交校验；每个子代理处理一条并直接提交。Poll 每轮每绑定只注入 1 条主会话 Work Item，其余由 dispatcher 领取；子代理不可用/失败时释放 claim，回退原串行注入。Skill 中事实错误/矛盾/模式提示精简为一句提醒，允许模型自行判断。
- **`/askme-exit` 全量保存并关闭服务**：最后一个面板租约注销后，面板托管 daemon 自动触发优雅关闭（uvicorn 正常退出 → SQLite `wal_checkpoint(TRUNCATE)` + `close()` → 释放 daemon 锁）；Hermes 崩溃导致租约 20 秒过期后，后台 watcher 也会自动关闭；`askme stop` 改为优先调用 `/internal/shutdown` 优雅退出，失败才回退 taskkill。前端连续两次读不到面板状态时显示锁定遮罩（服务已停止），不假装仍激活。Context Packet `task.interview_mode` 暴露当前模式；Skill 增加事实错误/矛盾/潜在推断检查与模式规则。
- **面板模式会话永久只读（0.5.8）**：宿主会话在 `/askme` 期间整体只读（不再只依赖 Work Item 回合标记）；写文件/终端/代码执行/记忆写入/子代理等全部拦截，只保留宿主只读与记忆检索工具；AskMe MCP 工具按 Work Item kind 收窄（OPENING→commit_initial_candidates、ANALYSIS→commit_analysis、RESULT→commit_result），`askme_submit_answer`/`askme_select_candidates`/`askme_create_task`/pause/resume/abandon/export/get_panel_launch 均禁止 Agent 调用；后端在面板租约活跃时对内部 MCP 工具同样返回 `PANEL_MODE_READ_ONLY`（双重防护，旧插件也受保护）。`mcp__hindsight__*` 仅允许名称含 recall/search/reflect/query/get/list/read/status 的只读工具。
- **修复轮询线程 profile 名漂移与绑定同步（0.5.7）**：`ctx.profile_name` 也是按调用时 `HERMES_HOME` 推导的属性，轮询线程里会从实际 profile 名变成 `default`，导致同步绑定查询为空；改为从插件文件路径推导稳定 profile 名；内部 `GET /internal/host/bindings` 现在返回 `session_id`，并在后端按 `profile_home_hash` 为主匹配（容忍旧插件轮询线程上报 `default`），因此即使网关仍加载 0.5.6 也能取到绑定并投递 Work Item。
- **修复命令与轮询器状态分裂（0.5.6）**：`/askme` 命令线程与后台轮询线程的 `ctx.state.data_dir` 不同（profile 路径 vs 默认路径），导致锁/`mode_id` 写入一处、轮询器读另一处：心跳没续、Work Item 没投递、20 秒后租约过期面板锁死。改为把面板会话锁存放在 AskMe Home 固定文件 `runtime/panel_mode_sessions.json`（跨线程/跨进程共享），`_profile_home_hash` 改为从插件文件位置推导（不随线程 `HERMES_HOME` 变化）；`/askme` 激活租约时带 `session_id`，后端记录并在心跳返回 `valid_mode_ids`，插件自动清理失效锁；心跳只续租不复生已注销的租约；新增 `GET /internal/panel-mode/status` 供主机查询活跃会话。插件 0.5.6 注册时记录版本/profile/hash 日志，便于确认 gateway 已重载。
- **面板会话租约（防止无 Agent 时可交互）**：新增 `PanelModeRegistry`（20 秒 TTL 租约）与内部接口 `/internal/panel-mode/activate|heartbeat|deactivate`，插件 `/askme` 激活租约、轮询器每 2 秒续心跳、`/askme-exit` 立即注销；无活跃租约时后端对所有 `POST/PUT/PATCH/DELETE /api/v1/panel/*` 返回 `423 ASKME_SESSION_INACTIVE`，前端显示「工作台未激活」锁定遮罩并 `inert` 隔离页面；插件只向处于面板模式的会话投递 Work Item，退出后的迟到信封被拦截。`/askme-exit` 会解除会话锁、注销租约、停止该会话投递；若进程异常，租约过期自动锁定。面板 GET 只读仍可查看。
- **`/askme` 单入口与面板模式**：只有精确的 `/askme` 命令启动 AskMe（自然语言“打开 AskMe 工作台”等不再拦截）；成功启动后当前 Hermes 会话锁定为面板模式，普通终端消息不会到达 LLM，只能通过工作台操作；输入 `/askme-exit` 恢复终端对话。处理 Work Item 的 AskMe 回合允许宿主只读/记忆工具（read_file、search_files、web_search、web_extract、vision_analyze、hindsight_recall/reflect 及 `mcp__hindsight__*`，可用 `ASKME_HOST_TOOLS` 扩展），写文件/shell/外发仍拦截。插件升至 0.5.4。
- **工作台直达**：打开 `http://127.0.0.1:18741/` 自动创建 localhost 会话并直接进入最近/上次任务图谱面板，移除欢迎页点击与独立任务首页两步；无任务时显示空面板，从左侧「新建」开始（欢迎页仅保留为本地会话失败/退出后的兜底）。
- 两段式开题流程：新建任务只显示核心问题，先设置默认追问方式，再点「开始追问」排队生成首批问题；后端拒绝未设默认方法就生成。
- **首批问题改由宿主 Agent 生成**：新增 OPENING Work Item 类型与 `OPENING_REQUESTED` Outbox 事件（迁移 0006）；`askme_get_turn_context` 返回 `opening` 指令对象；`askme_commit_initial_candidates` 支持 `work_item_id`，提交后服务端自动激活首批问题并完成工作项；不再用本地模板冒充 Agent 出题。插件升至 0.5.3，新增 OPENING 专用信封页脚；旧空任务点击「开始追问」同样排队给 Agent。
- **候选方向自动弹出抽屉**：新的待选候选集出现时自动打开右侧待选方向抽屉（每个候选集一次；高优先级模态打开时等待关闭后弹出；弹出前收起 Focus 避免双层遮挡）。
- **每个实质回答强制生成一句话总结信息节点**：AnalysisDelta 必须且只能包含一个 `DERIVED_SUMMARY`，要求单句、≤120 字、无换行且 source_refs 引用当前回答；后端新增校验、Schema 限制长度与单行、Skill 增加写法规范、前端标签改为「一句话总结」。
- 图谱蜂巢布局、节点尺寸/字号随文本长度变化、信息节点挂载修复。
- 旧空任务不再自动补本地模板题；点击「开始追问」后排队 OPENING 工作项由协作 Agent 生成（幂等，生成中断可重试）。
- 发布准备：MIT License、README、CONTRIBUTING、SECURITY、CI、Issue/PR 模板、发布扫描脚本。

### 调整
- Panel UI 去除 Hermes 硬编码文案，统一为“协作 Agent / 宿主 Agent”。
- 精简界面：移除无意义引导条、图例、侧栏说明与回答防呆提示。
- 图谱思考过程节点：回答提交后显示真实分析状态（排队/接单/送达/正在思考/重试等）与实时耗时，分析提交后思考节点消失、新信息节点带出生动画出现。
- 崩溃恢复：打开/刷新面板时自动清理过期的 Agent 租约与送达超时，把中断的分析转成“重试中”或“需处理”；回答原话与已提交信息节点不丢，重开面板如实显示状态。
- 已回答的问题（含分析已放弃/失败/已完成）可点「重新回答」再次作答：新回答通过 supersedes_answer_id 替代旧回答，旧回答原话仍保留在历史中；分析进行中会先确认放弃再进入重答；重答模式下同样可调整该问题的追问方法。
- 跳过 / 不确定 / 没听懂改为“先选类型，再点确认提交”，非回答选项不保存草稿文本；提交回答按钮移到右侧，与确认提交按钮右对齐。
- 修复预置工作区 ID（`ws_default_*`）不符合 MCP Workspace Schema 导致新任务提交回答报 `request does not match the submit_answer schema` 的问题。
- 不支持同一道题在分析 PENDING 时重复提交；任务写操作使用 `expected_revision` 乐观锁。

### 修复
- **并发稳定与断线提示修正**：`UnitOfWork` 的读写改走 `Database` 的锁，避免浏览器轮询与宿主/面板写入共用同一 SQLite 连接时偶发冲突；前端不再把渲染异常或单次轮询失败误报成「AskMe 后端暂时不可用」，连接提示改为连续两次失败才出现，渲染错误单独记录并提示。
- 图谱投影信息节点挂载错误（`ref_id`）。
- 缩放/平移在轮询后被重置的问题。
- 空任务提示长期占据画布中央的问题。
- Hermes 插件误判普通对话为 AskMe 回合的问题（改为确定性命令与信封驱动）。

## [0.1.0] — 2026-12-18

- 多分支、Host Bridge、Work Item/Outbox、Graph Workbench、Result Artifact、Panel-first 工作流。
- Phase 1 MCP 工具与 Phase 0 契约/迁移/测试基线。
