# 从零部署指南（给 LLM / 自动化 Agent）

[English](deployment.md) | 简体中文

> 目标：让一个只会读仓库的 Agent，在不猜测、不乱改本机配置的前提下，把 AskMe 服务 + Hermes 插件（以及可选的 Claude Code/Codex 或通用 MCP 接入）从零部署并验证通过。
>
> 先读本文件，再按顺序执行。占位符：`<REPO>`（AskMe 仓库路径）、`<HOME>`（用户主目录）、`<HERMES_DATA_DIR>`（Hermes 数据目录）、`<PROFILE>`（Hermes profile 名）。执行时替换，不要把真实本机路径写进提交文件。

## 0. 先认识仓库

| 路径 | 作用 |
|---|---|
| `src/askme/` | AskMe 服务端：FastAPI HTTP、静态工作台、MCP stdio 桥、SQLite |
| `plugin/askme_host/` | 可选 Hermes 插件：`/askme`、面板模式、Work Item 注入与工具边界 |
| `skills/askme/SKILL.md` | 共享协作 skill（唯一源，自动同步到各集成包） |
| `integrations/claude-code/askme/` | 可选 Claude Code 插件包（MCP + skill + hooks + monitor） |
| `integrations/codex/askme/` | 可选 Codex 插件包（MCP + skill） |
| `schemas/`、`migrations/`、`policies/` | 契约、SQLite 迁移与策略包 |
| `docs/README.md` | 文档总索引 |
| `scripts/privacy_scan.py`、`scripts/check_i18n.py`、`scripts/docs_check.py` | 发布前与一致性门禁 |

前提：Python ≥ 3.12、[uv](https://docs.astral.sh/uv/)。前端零构建（原生 JS/CSS）。Hermes 是可选的；若本机有 Hermes 再执行第 3 节。

## 1. 安装依赖并确认版本

```bash
cd <REPO>
uv sync --extra dev
uv run askme --version
# 期望：与 pyproject.toml 一致（当前 0.3.0-rc.1）
```

可选自检：

```bash
uv run pytest -o addopts="" -q
uv run python scripts/privacy_scan.py
uv run python scripts/check_i18n.py
uv run python scripts/docs_check.py
```

## 2. 初始化并启动 AskMe

数据目录默认 `~/.askme`（Windows：`C:\Users\<you>\.askme`），可用 `--home` 或环境变量 `ASKME_HOME` 覆盖。默认只监听 `127.0.0.1:18741`。

```bash
uv run askme init
uv run askme serve        # 前台启动；也可由 Hermes 插件自动拉起
```

另开终端验证：

```bash
curl http://127.0.0.1:18741/healthz
# 期望：{"status":"ok","version":"<version>","service":"askme"}
```

常用命令：`uv run askme status`、`uv run askme stop`、`uv run askme doctor`、`uv run askme auth revoke`。端口与数据目录可在 `<ASKME_HOME>/config.toml` 修改（参考 `config.example.toml`）。

## 3. 部署 Hermes 插件（可选）

Hermes 数据目录在本机 Windows 通常为 `%LOCALAPPDATA%\hermes`；其他平台以实际安装目录为准，下文记作 `<HERMES_DATA_DIR>`。

### 3.1 复制插件与 Skill

```text
<REPO>/plugin/askme_host/   →  <HERMES_DATA_DIR>/profiles/<PROFILE>/plugins/askme-host/
<REPO>/skills/askme/        →  <HERMES_DATA_DIR>/profiles/<PROFILE>/skills/askme/
```

注意：插件目录名必须是 **`askme-host`**（带连字符，与 `plugin.yaml` 的 `name: askme-host` 一致）。入口是 `__init__.py` + `plugin.yaml`。

### 3.2 合并 `profiles/<PROFILE>/config.yaml`

只合并下面这些键；不要覆盖模型、认证、其他插件、其他 MCP，也不要改 `plugins.isolation`。

```yaml
plugins:
  enabled:
    - askme-host            # 加入已有列表，不要删掉其他项
  entries:
    askme-host:
      allow_gateway_injection: true   # 必填，否则 Work Item 无法注入

mcp_servers:
  askme:
    command: <REPO>/.venv/Scripts/python.exe     # POSIX：<REPO>/.venv/bin/python
    args:
      - -m
      - askme.cli
      - mcp-stdio
    env:
      ASKME_HOME: <HOME>/.askme
      PYTHONUTF8: "1"         # Windows 必填，否则非 ASCII 输出可能断连
    cwd: <REPO>
    enabled: true
    connect_timeout: 90.0
```

如果 `<REPO>` 路径含空格，按 Hermes 配置要求加引号。

### 3.3 重载 Hermes gateway 并确认注册

用你平时的 Hermes 方式重启 gateway（桌面端 System → Restart gateway，或 Hermes CLI）。不要改无关配置。

检查 `profiles/<PROFILE>/logs/agent.log`，应出现类似：

```text
askme-host plugin <plugin-version> registered profile=<PROFILE> profile_hash=...
```

插件版本定义在 `plugin/askme_host/plugin.yaml`，必须与 `plugin/askme_host/__init__.py` 的 `PLUGIN_VERSION` 一致（由 `scripts/docs_check.py` 检查）。若没有这行，先查目录名、`plugins.enabled`、`allow_gateway_injection` 与 skill 安装位置。

### 3.4 验证

在 Hermes 新会话中输入精确命令：

```text
/askme
```

期望：系统默认浏览器打开 `http://127.0.0.1:18741/`，当前会话进入面板模式，工作台自动绑定该会话。输入 `/askme-exit` 退出面板模式（面板锁定；20 秒无心跳后租约过期）。详见 [hermes-plugin.zh-CN.md](hermes-plugin.zh-CN.md)。

## 4. 可选：Codex / Claude Code / 通用 MCP

- **Codex**：使用 `integrations/codex/askme/`，或手动注册 MCP：

  ```bash
  codex mcp add askme -- python "<REPO>/integrations/codex/askme/scripts/askme_mcp.py"
  ```

- **Claude Code**：加载插件包：

  ```bash
  claude --plugin-dir "<REPO>/integrations/claude-code/askme"
  claude plugin validate "<REPO>/integrations/claude-code/askme"
  ```

- **任意 MCP 宿主**：配置 stdio server（20 个对外工具）：

  ```json
  {
    "mcpServers": {
      "askme": {
        "command": "<REPO>/.venv/Scripts/python.exe",
        "args": ["-m", "askme.cli", "mcp-stdio"],
        "cwd": "<REPO>",
        "env": {"ASKME_HOME": "<HOME>/.askme", "PYTHONUTF8": "1"}
      }
    }
  }
  ```

- **裸 MCP 快速自检**（daemon 运行时）：向 `askme mcp-stdio` 的 stdin 依次写 `initialize`、`notifications/initialized`、`tools/list` 三行 JSON-RPC，应返回 `askme_*` 工具列表且不报错。

通用 Host 协议（`askme_host_open_panel`、`askme_host_next_work_item`、`askme_host_close_panel`）见 [other-agents.zh-CN.md](other-agents.zh-CN.md)。

## 5. 30 秒验收清单

- [ ] `uv run askme --version` 与 `pyproject.toml` 一致（当前 `0.3.0-rc.1`）
- [ ] `GET /healthz` 返回 `status: ok` 且版本一致
- [ ] `profiles/<PROFILE>/logs/agent.log` 出现 `askme-host plugin <version> registered ...`
- [ ] Hermes 输入 `/askme` → 浏览器打开工作台并进入面板模式；`/askme-exit` 退出并恢复终端对话
- [ ] 面板新建任务 → 点核心问题设默认追问方式 → 点「开始追问」→ 协作 Agent 生成首批问题
- [ ] `uv run python scripts/privacy_scan.py`、`scripts/check_i18n.py`、`scripts/docs_check.py` 通过

## 6. 常见问题

1. **`/askme` 没有反应** — gateway 未重载；插件目录名不是 `askme-host`；缺 `plugins.enabled` 或 `allow_gateway_injection: true`；skill 没装到 `profiles/<PROFILE>/skills/askme/`。
2. **面板显示锁定 / HTTP 423** — 没有活跃面板租约。重新 `/askme` 激活；20 秒无心跳租约过期。通用宿主使用 12 小时租约并由 Agent 续期。
3. **MCP 连接失败** — 确认 Python 路径、`cwd`、`PYTHONUTF8=1`、daemon 已启动或允许插件自动拉起。
4. **端口被占用** — `uv run askme status` / `uv run askme stop`，或改 `<ASKME_HOME>/config.toml` 的 `[server] port`。
5. **改了插件/代码要生效** — AskMe 后端改动重启 daemon；Hermes 插件改动需重启 gateway 才会重载插件代码。
6. **安全红线** — 不要复制 `.env`、`auth.json` 或整个 profile；不要打印/提交 token、数据库、`~/.askme`；不要改 `plugins.isolation` 或其他无关插件/MCP/模型/认证设置。

## 7. 语言与贡献提示

- 工作台界面：显式 key 词典（`src/askme/web/i18n/en.json`、`zh-CN.json`）。语言检测顺序：`?lang=` > `localStorage["askme.lang"]` > `navigator.language` > `en`。不存在运行期 DOM 扫描；新增文案通过 `t()` 或 `data-i18n*` 引用，并运行 `uv run python scripts/check_i18n.py`。
- 宿主 Agent 输出语言：跟随 Context Packet 的 `output_language` 与 `language_directive` 以及 `skills/askme/SKILL.md`；不要默认中文，不要翻译用户原文。
- 改完代码请跑全量测试与隐私扫描；新增字段/事件/MCP 工具/Context Packet 需同步 `schemas/`、迁移与测试（见 `CONTRIBUTING.md`）。
- 文档入口：`docs/README.md`；变更日志：`CHANGELOG.md`。