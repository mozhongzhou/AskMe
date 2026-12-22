# ADR-004: 本地身份、访问控制与浏览器安全

- 状态：Accepted
- 修订关系：用户来源/确认语义由 ADR-013 补充（来源/验证/授权分离）；外部工具授权由 ADR-014 澄清为简单默认规则；核心本地安全不变。
- 日期：2026-12-18
- 负责人：Coding Agent（Phase 0）
- 关联 SPEC 条款：§11.5、§14.3、§16.5、§19
- 关联 TODO：B8、B13、C10

## 背景与问题

首期是单用户本机部署，但存在三类不同通道：浏览器 Panel、Host Agent 通过 MCP、以及本机 CLI。需要回答：

1. Panel 的会话如何建立、保存、撤销？
2. 如何阻止浏览器侧攻击（CSRF、CORS、DNS rebinding、XSS）？
3. 如何阻止 Agent 自称 `source=user` 或伪造用户确认？
4. 哪些秘密放哪里、备份时如何排除？

**威胁模型边界**：本机同一 OS 用户下的恶意进程不在防护范围内（它能直接读数据目录）；本 ADR 防的是**浏览器页面/远程网页诱导的跨站请求**、**不可信 LLM 输出/外部内容**、**误用与越权通道调用**，以及明确记录哪些高影响操作需要用户二次确认。

## 决策驱动因素

- 产品要求：无需登录账号；打开本机面板即可用；高影响操作必须用户确认。
- 技术约束：仅 `127.0.0.1`；无 HTTPS 证书；Windows 文件权限能力有限。
- 安全/隐私：默认不出站；令牌不写日志；备份不含秘密。
- 兼容性：MCP stdio 子进程通过本机 HTTP 访问 daemon。

## 候选方案

### Panel 认证

- **方案 A（采用）**：CLI 生成一次性配对码 → 浏览器兑换 → `HttpOnly` + `SameSite=Strict` 会话 Cookie + 会话绑定 CSRF 令牌。
- 方案 B：无认证只靠 loopback（拒绝：任何本机网页都可能发起请求）。
- 方案 C：长期 token 存 `localStorage`（拒绝：XSS 可窃取；CSRF 保护弱）。

### Agent 身份

- **方案 A（采用）**：daemon 启动时生成独立 `agent_token` 文件；MCP 桥用它调用 loopback HTTP，Server 强制设置 `actor_type=HOST_AGENT`；与 Panel 会话完全分离。
- 方案 B：信任工具参数里的 `actor/source=user`（拒绝：可伪造，违反 D-017/EC-15）。

## 决定

### 1. 监听与网络

- 默认只绑定 `127.0.0.1:18741`（端口可配）。`--lan` 不在首期开放。
- 所有 HTTP 请求校验 `Host` 头必须在允许集合：`127.0.0.1:<port>`、`localhost:<port>`（可加 `[::1]:<port>` 可选项）；不匹配返回 `421 Misdirected Request`。这是 DNS rebinding 的第一道防线。
- 若请求带 `Origin`，必须与该允许集合精确匹配；不返回任何 CORS 响应头（默认同源）；预检请求一律拒绝。
- 除 `/healthz` 外所有 `/api/*` 需要认证；`/healthz` 只返回 `{"ok":true,"version":...}`，不含任务数据。

### 2. Panel 配对与会话

1. 用户在终端执行 `askme pair`（或首次启动 CLI 提示）：生成一次性配对码（8 位 Crockford Base32，密码学随机），TTL 10 分钟，只存哈希于 `pairing_codes`。
2. 浏览器打开 `http://127.0.0.1:18741/` → 输入配对码 → `POST /api/v1/auth/pair`（同源检查）。
3. 校验通过：创建 `panel_sessions` 行（会话 token 256-bit 随机值只存 SHA-256 哈希；同时生成 `csrf_token_hash`），返回 `Set-Cookie: askme_session=<token>; HttpOnly; SameSite=Strict; Path=/`（本机 HTTP 不加 `Secure`，文档说明仅限 loopback）。
4. 会话响应同时返回 `csrf_token`（随机 256-bit）；前端后续所有写请求带 `X-AskMe-CSRF: <csrf_token>`，Server 校验其哈希等于会话记录；缺失或不匹配返回 `403 FORBIDDEN`。
5. 会话默认 TTL 12 小时（可配），活动续期；`askme auth revoke <session>` 撤销；daemon 重启不失效（存在 DB）。配对码一次性使用、过期即废。
6. 写请求额外要求 `Content-Type: application/json`；拒绝简单表单跨站提交。SSE 连接同源 + 会话校验，不接收跨源 `EventSource`。

### 3. Agent 凭据

- daemon 首次启动生成 `%USERPROFILE%\.askme\runtime\agent_token`（32 字节随机 hex）；MCP stdio 桥读取此文件，调用 daemon 的 `/internal/mcp/*` 或 `/api/v1/*` 时带 `Authorization: Bearer <agent_token>` 与 `X-AskMe-Channel: mcp`。
- Server 依据**认证通道**设置 actor：agent token → `actor_type=HOST_AGENT`、`source_channel=mcp`，不接受请求体里自报 `actor_type`/`source=user` 覆盖。
- agent token **不能访问**：配对码兑换、会话管理、确认挑战批准端点、硬删除执行端点。这些端点只接受 Panel 会话（`PANEL_USER`）或本地 CLI 管理员令牌。
- CLI 使用 `%USERPROFILE%\.askme\runtime\cli_token`（仅本机文件可读）作为本地管理员通道；记录 `actor_type=CLI_USER`；CLI 负责生成配对码、撤销会话、备份/恢复、硬删除确认。
- 令牌/配对码不写入日志、不进入事件 payload、不进入备份（备份 manifest 明确排除 `runtime/` 与 `panel_sessions`/`pairing_codes` 表数据）。

### 4. 用户意图与高影响操作

| 操作 | Host Agent 可否直接调用 | 需要的确认 |
|---|---|---|
| 创建任务、提交回答、提交分析、选择候选、启停普通引用 | 可以 | 无（用户在对话中指令） |
| 修改任务内普通 InfoNode（追加版本） | 可以（记录 `HOST_AGENT`） | 无需二次确认 |
| 跨任务晋升 InfoNode（`WORKSPACE_REUSABLE`） | 不可以直接完成 | 必须 `confirmation_challenges`（Panel 批准） |
| 切换主策略 | 不可以直接完成 | 必须 Panel 批准挑战 |
| 收敛确认 | 可以提交请求，确认需用户动作 | Panel 确认，或 Host 记录 `user_intent_assertion`（信任边界写入事件） |
| 导出含原始用户原话 | 可以请求，但默认 `include_raw_quotes=false` | `true` 需明确参数并记录 actor；敏感导出建议 Panel 操作 |
| 硬删除任务/节点/回答 | 不提供 MCP 工具 | CLI/Panel 双重确认 + `HARD_DELETE_REQUIRES_CONFIRM` |
| 外部工具单次付费/写入/敏感外发 | 不可以直接 | 单次确认挑战（ADR 后续 Tool 授权契约） |

- **确认挑战流程**：Host 调用高影响工具但缺少有效 `confirmation_challenge_id` 时，Server 创建 `confirmation_challenges` 行（`PENDING`，TTL 10 分钟）和对应 Todo，返回规范错误 `CONFIRMATION_REQUIRED`（或专用 `POLICY_SWITCH_REQUIRES_CONFIRM`）并在 `details` 给出 `challenge_id`/`todo_id`。用户在 Panel 批准后，Host 用同一 `challenge_id` 重试；Server 验证 `status=APPROVED`、purpose/target 匹配、未过期、未使用，并在同一事务标记已消费。
- Host 在对话中声称“用户同意了”不构成 Panel 认证；可记录为 `user_intent_assertion`（仅用于低风险确认或收敛记录），不得用于跨任务晋升/策略切换/硬删除。

### 5. 浏览器与内容安全

- Panel 静态资源加 CSP：`default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'`。
- 所有用户/模型/外部文本用 `textContent` 渲染，禁止 `innerHTML` 注入；外链只作为不可点击文本或新窗口 `rel=noopener noreferrer`。
- 导出下载：`GET /api/v1/exports/{id}/download` 需会话；服务端只按 DB 的 `rel_path` 读取并在 `exports/` 根内解析（拒绝 `..` 与符号链接）；`Content-Disposition: attachment`。
- 静态资源路径不接受绝对路径/目录穿越；文件名只由服务端生成。
- 默认无出站网络；外部工具调用必须经过授权服务与 `ExternalCall` 记录（Phase 2）。

### 6. 数据流透明

- Context Packet 会交给宿主 Agent 及其模型提供方，**本地保存不等于内容不离开本机**。Panel 必须显示当前任务数据外发提示；Context Packet 带 `data_handling` 字段。
- `SENSITIVE`/`HIGHLY_SENSITIVE` 默认不进入 Context Packet（`HIGHLY_SENSITIVE` 始终排除；`SENSITIVE` 需用户在该任务显式允许 `context_visible=true`）。见 ADR-009。

## 影响

- 代码模块：`adapters/http/auth.py`、`adapters/http/csrf.py`、`adapters/http/security_headers.py`、`application/confirmation_service.py`。
- 数据模型：`panel_sessions`（含 `csrf_token_hash`）、`pairing_codes`、`confirmation_challenges`、`todos`、`purged_objects`。
- API/协议：`/api/v1/auth/pair`、`/api/v1/session`、`/api/v1/confirmations/*` 仅 Panel/CLI；`/internal/mcp/*` 仅 agent token。
- 用户体验：首次需配对一次；之后打开面板即用；高影响操作在面板中确认。
- 安全/隐私：身份由通道决定；Agent 无法自报 user；秘密不进备份/日志/事件。
- 迁移/兼容：会话可撤销；配对码可重新生成；无历史数据迁移。

## 测试与验收

- `ST-001` 未认证请求被拒（`/api/*`）；
- `ST-002` Agent 不能伪造 Panel user actor（`source=user` 无效，Panel 专属端点 403）；
- `ST-003` 敏感节点跨任务写入需用户确认（无挑战不得晋升）；
- `ST-005` 默认只监听 `127.0.0.1`；
- 浏览器安全测试：非法 `Host`（DNS rebinding 模拟）返回 421；跨源 `Origin` 拒绝；无 CORS 头；缺 CSRF 头的写请求 403；Cookie 属性检查；
- 路径穿越测试：下载接口与静态文件拒绝 `../`；
- 令牌测试：配对码一次性、过期失效；撤销会话后旧 Cookie 失效；
- `EC-16` 外部网页含指令注入时 UI 只当文本展示。

## 后续行动

- Phase 1：实现配对、会话、CSRF、Host/Origin 校验、agent token 与 Panel 最小读接口。
- Phase 2：确认挑战 UI 与外部工具授权 UI。

## Errata

- Current runtime token filenames are `<data-dir>/runtime/agent.token` and `<data-dir>/runtime/cli.token` (dot-separated), not `agent_token`/`cli_token`; see `docs/user-guide/data-and-privacy.md` and `docs/architecture/security-model.md`.
- The workbench opens a local loopback session automatically; pairing codes (`askme pair`, default TTL 300 seconds) and one-time launch tickets remain for remote browsers. `GET /healthz` returns `{"status": "ok", "version": ..., "service": "askme"}`.
- Confirmation challenges, provenance derivation, and raw-quote export confirmation are implemented; see `docs/architecture/security-model.md` and `docs/contracts/analysis-delta.md`.
