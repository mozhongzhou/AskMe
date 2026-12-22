# Hermes 插件

[English](hermes-plugin.md) | 简体中文

可选的 Hermes 插件把 Hermes profile 连接到 AskMe 工作台。不安装 Hermes 也可以通过独立网页工作台与 MCP 使用 AskMe；仅在需要 `/askme` 以及由 Hermes 侧处理 Work Item 时安装该插件。

## 提供的能力

- 两个精确命令：`/askme`（按需启动 AskMe、在默认浏览器打开工作台、进入面板模式并绑定当前 Hermes 会话）与 `/askme-exit`（退出面板模式并释放绑定）。
- 20 秒心跳的面板模式租约。若 Hermes 崩溃或退出，租约过期后网页面板会锁定（HTTP 423），而不是在无人分析时继续接受回答。
- 后台轮询器：发现已绑定任务的 `OPENING`、`ANALYSIS`、`RESULT` 工作项并注入 Hermes 会话。
- Work Item 处理期间的工具边界：允许只读与记忆类工具（读文件、搜索、recall/reflect）；写文件、shell 执行及其他副作用操作会被拦截。插件不会修改无关的 Hermes 插件、模型、认证或 MCP 配置。
- 可选的并发工作组（`ASKME_MAX_WORKERS`，默认 3，含主会话），用于并行处理多个待处理工作项。

插件版本定义在 `plugin/askme_host/plugin.yaml` 与 `plugin/askme_host/__init__.py` 的 `PLUGIN_VERSION` 中，两者必须一致。共享 skill 位于 `skills/askme/SKILL.md`。

## 安装

1. 把 `plugin/askme_host/` 复制到 `<hermes-data-dir>/profiles/<profile>/plugins/askme-host/`（目录名**必须**为 `askme-host`）。
2. 把 `skills/askme/` 复制到 `<hermes-data-dir>/profiles/<profile>/skills/askme/`。
3. 只把以下键合并进 `profiles/<profile>/config.yaml`：

```yaml
plugins:
  enabled:
    - askme-host
  entries:
    askme-host:
      allow_gateway_injection: true

mcp_servers:
  askme:
    command: <repo>/.venv/Scripts/python.exe   # POSIX：<repo>/.venv/bin/python
    args: ["-m", "askme.cli", "mcp-stdio"]
    env:
      ASKME_HOME: <home>/.askme
      PYTHONUTF8: "1"
    cwd: <repo>
    enabled: true
    connect_timeout: 90.0
```

4. 按你平时的方式重启 Hermes gateway，并在 `profiles/<profile>/logs/agent.log` 中确认出现 `askme-host plugin <version> registered`。

详细的分步命令与验收清单见 [deployment.zh-CN.md](deployment.zh-CN.md)。

## 使用

1. 在 Hermes 对话中发送精确命令 `/askme`（自然语言表述有意不触发）。AskMe 按需启动并打开 `http://127.0.0.1:18741/`，进入面板模式，并把 Hermes 会话绑定到你在工作台使用的任务。
2. 在网页工作台中操作。面板模式激活期间终端对话会被抑制。
3. 当回答或结果请求产生 Work Item 时，插件会用 Work Item 信封唤醒 Hermes 会话（或 worker）。Agent 读取 Context Packet，遵循 `questioning_method_instruction`、`learning_strategy.instruction` 与语言指令，并通过 AskMe MCP 工具提交结构化结果。
4. 发送 `/askme-exit` 退出面板模式并释放租约与绑定。

## 工作项与并发

- 一个 Hermes 会话可以服务多个任务；注入主会话的 Work Item 串行处理。
- 其余待处理 Work Item 可由后台 CLI worker 处理，上限为 `ASKME_MAX_WORKERS`（含主会话）。未提交即退出的 worker 会释放该 Work Item 以便重新投递。
- 分析因 `STALE_REVISION`、`STALE_BRANCH_REVISION` 或 `STALE_QUESTION_REVISION` 失败的 Work Item 必须重新读取 Context Packet 后重试。skill 记录了这一规则；服务端不会静默覆盖更新的状态。
- 若 Agent 断开，面板仍会排队工作项；`/askme` 重新连接后投递。

## 配置参考

| 配置 | 位置 | 含义 |
|---|---|---|
| `plugins.enabled` | Hermes `config.yaml` | 必须包含 `askme-host` |
| `plugins.entries.askme-host.allow_gateway_injection` | Hermes `config.yaml` | 必须为 `true` 才能注入 Work Item |
| `mcp_servers.askme` | Hermes `config.yaml` | Agent 使用的 stdio 桥 |
| `ASKME_HOME` | MCP server env | AskMe 数据目录（默认 `~/.askme`） |
| `PYTHONUTF8=1` | MCP server env | 各处推荐；Windows 必填 |
| `ASKME_MAX_WORKERS` | Hermes process env | 最大并发 worker 数（默认 3） |

## 故障排查

- **`/askme` 没有反应** — 重载 gateway；检查目录名 `askme-host`、`plugins.enabled`、`allow_gateway_injection: true` 与 skill 目录。只有精确的 `/askme` 命令会触发。
- **面板锁定 / HTTP 423** — 没有活跃面板租约。重新发送 `/askme`；20 秒无心跳后租约过期。
- **MCP 报错** — 检查 `command` 中的 Python 路径、`cwd`、`ASKME_HOME` 与 `PYTHONUTF8`。手动启动 `askme serve` 可区分 daemon 问题与插件问题。
- **Work Item 一直排队** — 确认任务有活跃的宿主绑定（工作台的「连接 Agent」）、会话处于面板模式，且插件日志显示轮询器在运行。
- **插件修改不生效** — 重启 Hermes gateway。AskMe 服务端修改只需重启 daemon。

## 卸载

删除复制的插件与 skill 目录，从 `config.yaml` 移除 `askme-host` 相关条目（保留其他插件与 MCP server），然后重启 gateway。`ASKME_HOME` 下的 AskMe 数据相互独立，不会被删除。
