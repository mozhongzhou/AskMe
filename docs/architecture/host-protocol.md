# Host protocol: MCP tools, Host Bridge, work items, and bindings

AskMe works with any host Agent through three layers: a machine-readable MCP tool catalog, a thin stdio bridge, and the Host Bridge HTTP protocol that delivers work items and tracks bindings.

## MCP tool catalog and bridge

- `schemas/mcp-tools.v1.json` catalogs **33 contract tools** (`catalog_version` 1.1). Exactly **20** are marked `phase1_exposed: true` and registered at runtime.
- `askme mcp-stdio` starts the stdio bridge (`src/askme/adapters/mcp/`); it translates JSON-RPC tool calls into loopback HTTP calls against `/internal/mcp/tools/{tool_name}` with the runtime agent token.
- Responses use the envelope in `schemas/mcp-envelope.v1.schema.json`: `envelope_version`, `ok`, `request_id`, `replayed`, then either `workspace_id`/`task_id`/`new_revision`/`result` (plus optional `notice`) for success or `error` (`code`, `path`, `message`, `retryable`, `details`) for failure. The `result` field is the tool-specific payload; there is no separate `data` field.
- The 20 exposed tools cover workspaces/tasks, Context Packet, initial candidates, answers, analysis commit/abandon, candidate select/defer, pause/resume, export, result context/commit, panel launch, and three generic host tools (`askme_host_open_panel`, `askme_host_next_work_item`, `askme_host_close_panel`).

See [contracts/mcp-tools.md](../contracts/mcp-tools.md) for the tool list and [getting-started/other-agents.md](../getting-started/other-agents.md) for client configuration.

## Generic host workflow

1. `askme_host_open_panel` registers an auto-connect offer, activates a generic panel lease (12 hours), creates a one-time launch ticket, and optionally opens the browser. It returns `session_key` and launch URL.
2. The workbench automatically binds the selected/created task to that host session.
3. When work is pending, `askme_host_next_work_item` claims, marks delivered, and starts an item (pull mode), returning the envelope. The host must call `askme_get_turn_context` and follow the shared skill.
4. `askme_host_close_panel` deactivates the lease and revokes the session's ACTIVE bindings.

Hermes uses the same backend concepts but receives work items through plugin injection instead of pull calls.

## Work items

Work items are the unit of host work. Kinds:

- **`OPENING`** — generate the opening question batch for a task (after the user sets the default questioning method and clicks Start asking). Completion activates the opening questions.
- **`ANALYSIS`** — analyze a submitted answer.
- **`RESULT`** — generate a result artifact from a frozen snapshot.

Statuses: `OPEN`, `CLAIMED`, `DELIVERED`, `RETRYABLE`, `COMPLETED`, `NEEDS_ATTENTION`, `CANCELLED`.

Delivery and recovery:

- `work_items` is the sole authority; `host_outbox` is written in the same transaction as a projection.
- Claim lease: 30 seconds (`CLAIM_LEASE_SECONDS`), claim token stored hashed. Redelivery after 180 seconds; started items can be redelivered after 900 seconds.
- Counters: `claim_attempt_count`, `claim_recovery_count` (max 5), `delivery_attempt_count` / `delivery_failure_count` (max 5) with backoff (30/60/120/300 seconds). Exhaustion sets `NEEDS_ATTENTION` with `attention_reason` (`DELIVERY_EXHAUSTED`, `DELIVERY_ATTEMPTS_EXHAUSTED`, `CLAIM_STALLED`, `STALE_RESULT_BASE`).
- Recovery sweeps run when the panel fetches the graph and when hosts request work, so crashed hosts do not leave stale “thinking” nodes indefinitely.
- A work item is completed in the same transaction as the analysis/result/opening commit; replayed idempotent commits do not create duplicate work.

## Host bindings

`host_bindings` link a task to a host profile/session (`profile_name`, `profile_home_hash`, `session_key`, `session_id`, `surface`, `role`, `status`, `binding_epoch`). Statuses: `ACTIVE`, `STALE`, `REVOKED`, `EXPIRED`.

- Hermes bindings use a 90-second heartbeat and become stale without it; generic `claude_code` / `codex` / `generic` bindings skip that expiration and rely on the 12-hour panel lease.
- A generic host session can bind multiple tasks; work items are claimed exclusively.
- Revoking a binding or deleting a task cancels pending work and stops delivery.
- Bindings are exposed to the panel with `friendly_name` (legacy) and `friendly_name_key`/`surface` (localized UI).

## Panel mode and leases

- The generic/panel-mode service tracks active leases for browser sessions. Hermes activates a lease with `/askme` and renews it every 20 seconds; generic hosts use a 12-hour lease.
- When no lease is active, panel mutation endpoints return HTTP 423 with `details.message_key = "panelInactive"`, and the UI shows a locked state. This prevents users from submitting answers that no Agent will analyze.
- Launch tickets are one-time, stored hashed, exchanged via `POST /api/v1/auth/launch` (never query strings), and bound to the selected task and host offer.

## Internal HTTP endpoints

The HTTP API is split into:

- `src/askme/adapters/http/app.py` — health, static workbench, auth/session, tasks, workspaces, answers, confirmations, exports, panel bootstrap.
- `routes_graph.py` — graph projection, branches, compatibility reconcile.
- `routes_host.py` — host bindings, auto-connect, panel open/shutdown, panel-mode leases, work item/outbox/binding endpoints, agent trace/status.
- `routes_learning.py` — strategies, learning plan, strategy switch/recommendation.
- `routes_results.py` — result requests, artifacts, download.

Internal host endpoints require the agent token (`/internal/...`); panel endpoints require a panel session (and CSRF for mutations).

## Integration packages

- Hermes: `plugin/askme_host/` + `skills/askme/` (optional).
- Claude Code: `integrations/claude-code/askme/` (MCP config, shared skill copy, hooks, monitor).
- Codex: `integrations/codex/askme/` (MCP config, shared skill copy).
- `skills/askme/SKILL.md` is the single source; `scripts/sync_integrations.py --check` (run in CI) verifies both integration copies and KaTeX references match.

See [schemas/host-work-item.v1.schema.json](../../schemas/host-work-item.v1.schema.json), [schemas/host-outbox.v1.schema.json](../../schemas/host-outbox.v1.schema.json), and [schemas/host-binding.v1.schema.json](../../schemas/host-binding.v1.schema.json).