# ADR-006: 进程拓扑（本地 daemon + 薄 MCP stdio 桥）

- 状态：Accepted
- 日期：2026-12-18
- 负责人：Coding Agent（Phase 0）
- 关联 SPEC 条款：§2.1、§2.3、§2.6、§14.1
- 关联 TODO：B3、B7、B15

## 背景与问题

AskMe Core 必须独立于某个 Host 会话。Host 通过 stdio 启动 MCP 子进程，但 Panel 需要独立访问，任务也不能因为 Host 退出而无法管理。需要决定权威状态由哪个进程持有，以及 MCP、Web、CLI 如何共享它。

## 候选方案

### 方案 A：本地权威 daemon + 薄适配器（采用）

```text
askme serve  (127.0.0.1:18741, 唯一权威状态)
  ├── HTTP API /api/v1/*  ← Panel（Cookie 会话 + CSRF）
  ├── HTTP /internal/mcp/* ← askme mcp-stdio（agent token）
  ├── 静态 Web Panel（同源）
  ├── 可选 /mcp（Streamable HTTP，后续）
  └── SQLite + 附件 + 导出/备份目录
askme mcp-stdio  (由 Host 作为子进程启动)
  └── 标准输入输出 MCP ↔ loopback HTTP（无状态、薄转发）
askme CLI
  └── loopback HTTP（cli_token）或本机维护命令
```

收益：唯一权威；MCP 会话/进程崩溃不影响任务；Panel 在 Host 关闭时仍可用；MCP 无会话模型天然匹配；HTTP API 可独立测试。
代价：多一个常驻进程；需要 Windows 上可靠的单实例与自动拉起。
风险：daemon 启动竞态、端口占用、孤儿进程 —— 用锁文件 + 健康检查 + 退避重试缓解。

### 方案 B：stdio 进程即 Server

MCP 子进程直接持有 SQLite，并另开一个 HTTP 端口给 Panel。

收益：单进程简单。
代价：Panel 只能在 Host 运行时使用；Host 退出后 daemon 消失；同一数据可能被多个 Host 各自 spawn 的进程同时打开；身份边界混乱。**不采用。**

### 方案 C：仅 Streamable HTTP MCP

让 Host 直接连 `http://127.0.0.1:18741/mcp`。

收益：无 stdio 桥。
代价：Hermes 当前配置以 stdio 为主，HTTP 需要手动加 URL；跨宿主配置差异更大；仍需要 daemon。**不作为首期主路径**，保留为后续可选。

## 决定

采用 **方案 A**：

1. **单实例 daemon**：`askme serve` 启动时获取 `%USERPROFILE%\.askme\runtime\daemon.lock`（Windows `msvcrt.locking` / 文件独占）；锁内写 `runtime.json`（pid、port、started_at、agent token 路径、cli token 路径）。发现已有实例时先健康检查；存活则复用，不启动第二个。
2. **启动与自动拉起**：
   - 用户可手动 `askme serve`；MCP 桥或 Panel CLI 发现 daemon 未运行时尝试自动拉起：`subprocess.Popen([python, "-m", "askme", "serve", "--detach"], creationflags=DETACHED_PROCESS|CREATE_NEW_PROCESS_GROUP, stdin=DEVNULL, stdout/stderr 指向 logs/daemon.log)`；使用锁避免并发拉起；等待 `/healthz` 就绪（上限 10s，退避 100ms）。
   - 拉起失败返回错误信封 `RUNTIME_UNAVAILABLE`（附日志路径），不静默失败。
3. **优雅退出**：`askme stop` 发送本地管理请求；等待写事务结束、关闭 DB、写日志。强制终止后依靠 SQLite WAL 恢复，重启时执行迁移检查与一致性校验（检查点/事件）。
4. **端口**：默认 `127.0.0.1:18741`；`config.toml` 可改；启动前检测端口占用并给出清晰错误。
5. **MCP 桥**：`askme mcp-stdio` 从 `runtime.json` 读取 port 与 agent token 文件路径；每次工具调用向 daemon 发请求，带 `request_id`、`X-AskMe-Channel: mcp`、`Authorization: Bearer <agent_token>`；不缓存权威状态；daemon 不可达时按第 2 条自动拉起一次后重试。
6. **Panel**：daemon 直接提供静态文件与 `/api/v1/*`；SSE `/api/v1/events/stream`（按 workspace/task 过滤）用于增量刷新；不要求 Host 在线。
7. **CLI**：`askme serve|stop|status|pair|auth revoke|backup|restore|doctor|export`；任务读写可走 HTTP（`cli_token`），维护命令可本地执行但需先取得 daemon 锁或通知 daemon。
8. **数据目录**：

```text
%USERPROFILE%\.askme\
  config.toml
  data\askme.db
  attachments\<sha256 前缀>\<sha256>
  exports\
  backups\
  runtime\daemon.lock, runtime.json, agent_token, cli_token
  logs\daemon.log
```

## 影响

- 代码模块：`cli.py`、`adapters/http/app.py`、`adapters/mcp/bridge_client.py`、`application/lifecycle.py`。
- 数据模型：无新增表；`panel_sessions` 存 DB。
- API/协议：所有客户端共享同一应用服务；HTTP 与 MCP 只做传输与认证差异。
- 用户体验：首次启动一次配对；之后打开浏览器即可；Host 关闭后 Panel 仍能查看/处理任务。
- 安全/隐私：loopback 绑定；`runtime/` 秘密文件不进备份/日志。
- 迁移/兼容：未来 Streamable HTTP 直接挂到 daemon，无需改领域层。

## 测试与验收

- 启动/停止/单实例测试：第二个 `serve` 不重复监听；锁文件残留但进程已死的恢复；
- 模拟 Host 退出后 Answer 仍在、Panel 可读；
- MCP 桥在 daemon 未启动时自动拉起并完成一次工具调用；
- `EC-09` 重启后从投影/检查点恢复；
- 端口占用错误清晰。

## 后续行动

- Phase 1：实现 daemon、stdio 桥、健康检查、锁与自动拉起、最小 Panel。
- Phase 3：可选 Streamable HTTP `/mcp`。

## Errata

- Current runtime layout uses `runtime/daemon.lock` (JSON containing `pid`, `port`, `started_at`) and `runtime/agent.token` / `runtime/cli.token`; there is no separate `runtime.json`. Port and tokens are loaded from `<data-dir>/config.toml` and `ASKME_HOME`.
- `askme mcp-stdio` auto-starts the daemon via `python -m askme.cli serve` (no `--detach` flag; Windows uses detached creation flags) and waits for `/healthz`. `askme serve` writes `runtime/install.json` for integration startup scripts.
- See `docs/architecture/overview.md`, `docs/architecture/host-protocol.md`, and `docs/architecture/storage-and-recovery.md` for the current process topology and recovery behavior.
