# 快速开始

[English](quickstart.md) | 简体中文

本指南帮助你在本机运行 AskMe 并完成第一个任务。需要部署 Hermes 插件时见 [deployment.zh-CN.md](deployment.zh-CN.md)。

## 环境要求

- Python ≥ 3.12
- [uv](https://docs.astral.sh/uv/)
- 可选：Node.js ≥ 20（仅开发检查需要：JS 语法检查与 i18n runtime 测试）；可选的真实浏览器 UI 冒烟（`tests/ui/run_i18n_smoke.py`）需要 Node.js ≥ 22
- 可选：宿主 Agent（Hermes、Claude Code、Codex 或任意 MCP 客户端）。没有宿主 Agent 也可以建任务和提交回答，但首批问题、分析与结果需要 Agent 生成。

## 安装并启动

```bash
git clone <repo-url> AskMe
cd AskMe
uv sync --extra dev

uv run askme init     # 初始化数据目录、SQLite 数据库与运行时 token
uv run askme serve    # 前台启动本地 daemon，监听 127.0.0.1:18741
```

在另一个终端验证：

```bash
curl http://127.0.0.1:18741/healthz
```

返回中应包含 `"status": "ok"` 与当前版本号。

数据默认保存在 `~/.askme`，可用 `--home <dir>`、`ASKME_HOME` 或 `config.toml` 的 `[storage] data_dir` 覆盖。全部配置键见 `config.example.toml`。

### 通过 wheel 安装

```bash
uv build
uv pip install dist/askme-0.3.0rc1-py3-none-any.whl
askme init
askme serve
```

wheel 内置 `schemas/`、`migrations/`、`policies/`（位于 `askme/_data/`），包含全部运行时依赖（含 FastAPI 与 uvicorn）与静态 Web 资源，安装后不依赖源码目录即可运行 `askme serve` 与 `askme mcp-stdio`。在全新机器上没有虚拟环境时，请先用 `uv venv`（或 `python -m venv .venv`）创建虚拟环境再安装。`skills/`、`plugin/` 与 `integrations/` 不在 wheel 中，需要时请从源码仓库复制。

## 在工作台完成第一个任务

1. 打开 <http://127.0.0.1:18741/>。面板会自动建立本地会话并进入最近任务（没有任务时显示空工作区列表）。
2. 点击「新建」，选择任务模式：
   - **谋定型**：适合方案、决策、文案与设计；产出执行交接包。
   - **教练型**：适合围绕材料学习；需要提供材料，可粘贴文本、上传 `.pdf`、填写本地 `.pdf`/`.txt`/`.md` 路径或填写链接。
   - 选择工作区（预置分类：谋定项目、学习教练、创作与写作、生活决策、其他），也可以新建工作区。
3. 新建后图谱里只有核心问题。点击核心问题设置默认追问方式：
   - 当前模式的内置方法（`handoff` 或 `coach`），或「自定义」并填写说明（≤2000 字符）。
   - 点击「开始追问」，服务端排队一个 `OPENING` 工作项。
4. 连接宿主 Agent 后，Agent 读取 Context Packet 生成首批问题，服务端自动激活；未连接 Agent 时图谱显示等待状态，可在「连接 Agent」中绑定。
5. 点击当前问题节点作答：
   - 可点选推荐回答（再次点击取消）或直接输入文字；输入文字会自动切换为自由回答。
   - 可提交回答、跳过、选择不会/不确定或没听懂。草稿按问题保存在当前页面会话中。
6. 待分析期间图谱显示「思考 · 协作 Agent」节点；Agent 提交 `AnalysisDelta` 后思考节点消失并出现信息节点。
7. 后续候选会自动展开为问题节点（受开放问题上限约束），也可以按需选择或延后候选方向。
8. 点击「生成最终结果」。AskMe 会等待未完成分析、固定快照并排队 `RESULT` 工作项；生成后可查看 10 个分区、切换历史版本并下载 Markdown/JSON。

界面语言：使用顶栏语言按钮，或在地址后加 `?lang=en` / `?lang=zh-CN`。选择会写入 `localStorage["askme.lang"]`；未选择时跟随浏览器语言，无法识别时回退英文。

## 接入宿主 Agent

- **MCP stdio**：在 MCP 客户端配置 `uv run askme mcp-stdio`（或安装后的 `askme mcp-stdio`），见 [other-agents.zh-CN.md](other-agents.zh-CN.md)。
- **Hermes**：安装可选插件与 skill，见 [hermes-plugin.zh-CN.md](hermes-plugin.zh-CN.md)。
- **Claude Code / Codex**：使用 `integrations/` 下的插件包。

## 常用命令

```bash
uv run askme status
uv run askme stop
uv run askme doctor
uv run askme pair                 # 为另一个本地浏览器生成一次性配对码
uv run askme auth revoke          # 撤销所有面板会话
uv run askme context show --help
uv run askme export --help
```

## 下一步

- [工作台指南](../user-guide/workbench.zh-CN.md)
- [任务模式](../user-guide/modes.zh-CN.md)
- [学习策略](../user-guide/learning-strategies.zh-CN.md)
- [结果与导出](../user-guide/results-and-exports.zh-CN.md)
- [常见问题](../user-guide/faq.zh-CN.md)