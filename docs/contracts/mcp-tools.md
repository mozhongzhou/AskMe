# MCP tools contract guide

Authoritative catalog: [`schemas/mcp-tools.v1.json`](../../schemas/mcp-tools.v1.json). Envelope schema: [`schemas/mcp-envelope.v1.schema.json`](../../schemas/mcp-envelope.v1.schema.json).

The catalog contains **33 tool contracts** (`catalog_version` 1.1). The runtime bridge exposes the **20** tools marked `phase1_exposed: true`. Each tool defines `kind` (`read`/`write`), `phase`, `runtime_status`, `input_schema`, `result_schema`, and a description.

## Exposed tools (20)

| Tool | Kind | Purpose |
|---|---|---|
| `askme_list_workspaces` | read | List workspaces |
| `askme_list_tasks` | read | List task summaries in a workspace |
| `askme_get_task` | read | Read task overview, turn state, and provisional settings |
| `askme_get_turn_context` | read | Assemble and return the Context Packet (budgeted, provenance-aware) |
| `askme_create_task` | write | Create a task (and workspace if needed), bind policy; then submit initial candidates |
| `askme_commit_initial_candidates` | write | Submit the opening candidate set; activates questions when completing an OPENING work item |
| `askme_submit_answer` | write | Store the raw answer first; returns `ANALYSIS_PENDING` and the new revision |
| `askme_commit_analysis` | write | Validate and atomically commit an AnalysisDelta |
| `askme_select_candidates` | write | Activate selected candidates as question nodes (respects branch/revision rules) |
| `askme_defer_candidates` | write | Defer selected or all proposed candidates |
| `askme_pause_task` | write | Pause future flow |
| `askme_resume_task` | write | Resume a paused task |
| `askme_abandon_analysis` | write | Abandon a pending analysis; keeps answer text, cancels work item, resolves result barrier |
| `askme_export_task` | write | Export Markdown/JSON with presets; raw quotes require explicit confirmation |
| `askme_get_result_context` | read | Read a frozen immutable result snapshot; stale base returns `STALE_RESULT_BASE` |
| `askme_commit_result` | write | Validate snapshot base and source refs; create a versioned immutable artifact and claims |
| `askme_get_panel_launch` | read | Get a one-time panel launch link (home or a specific task) without changing task state |
| `askme_host_open_panel` | read | Generic host: register offer, activate panel lease, create launch ticket |
| `askme_host_next_work_item` | read | Generic host: pull/claim/deliver/start pending work items |
| `askme_host_close_panel` | read | Generic host: revoke lease for `session_key` and ACTIVE bindings |

## Non-exposed contracts (13)

The remaining 13 catalog entries document planned or P2 capabilities and are not registered by the runtime bridge: info-node listing/reading/updating, todo listing/resolving, info reference toggling/addition, info promotion, evidence attachment, convergence request/confirm, stage summary creation, and policy switching. They remain in the catalog for compatibility and forward planning.

> Note: catalog descriptions are historical contract text. For current behavior (for example branch-scoped activation limits), trust the schemas' field definitions and the implementation; per-branch rules are described in [architecture/host-protocol.md](../architecture/host-protocol.md).

## Envelope and errors

Every MCP tool call returns one JSON response envelope defined by [`schemas/mcp-envelope.v1.schema.json`](../../schemas/mcp-envelope.v1.schema.json) (see also `examples/mcp-envelope.success.json` and `examples/mcp-envelope.error.json`).

Successful calls return `envelope_version` (`"1.0"`), `ok: true`, `request_id`, `replayed`, `workspace_id`, `task_id`, `new_revision`, and `result` (the tool-specific payload). `notice` is optional and is present on idempotent replays (`IDEMPOTENT_REPLAY`).

```json
{
  "envelope_version": "1.0",
  "ok": true,
  "request_id": "req_20261218_0001",
  "replayed": false,
  "workspace_id": "ws_dcee44c25bce5f7ab51444125ecf0071",
  "task_id": "task_217fb45f044f5252b3b9f841dd8ebeed",
  "new_revision": 5,
  "result": {
    "turn": {
      "state": "READY_FOR_SELECTION",
      "next_expected_action": "select_candidates"
    }
  }
}
```

Failed calls return `envelope_version`, `ok: false`, `request_id`, `replayed: false`, and an `error` object with `code`, `path`, `message`, `retryable`, and `details`:

```json
{
  "envelope_version": "1.0",
  "ok": false,
  "request_id": "req_20261218_0002",
  "replayed": false,
  "error": {
    "code": "STALE_REVISION",
    "path": "/expected_revision",
    "message": "任务 revision 已变化，请重新读取任务状态。",
    "retryable": true,
    "details": {"current_revision": 6}
  }
}
```

- `code` values come from `src/askme/errors.py` and are stable contract values.
- `path` is `null` or the field path of the failure; `retryable` is derived from the error code (`src/askme/adapters/mcp/envelopes.py`).
- `details` is an open object; when present, `details.message_key` and `details.params` allow localized UI messages without changing `message`.
- Common codes: `SCHEMA_VIOLATION`, `STALE_REVISION`, `STALE_BRANCH_REVISION`, `STALE_QUESTION_REVISION`, `ANALYSIS_PENDING`, `RESULT_BARRIER_PENDING`, `STALE_RESULT_BASE`, `STALE_REFERENCE`, `IDEMPOTENCY_CONFLICT`, `CONFIRMATION_REQUIRED`, `CONFIRMATION_INVALID`, `UNAUTHORIZED`, `CSRF_INVALID`, `FORBIDDEN`, `LEGACY_READ_ONLY`, `TASK_NOT_FOUND`, `WORKSPACE_NOT_FOUND`.

## Transport and authentication

- `askme mcp-stdio` is a thin bridge: it accepts MCP JSON-RPC over stdio and calls `POST /internal/mcp/tools/{tool_name}` on the local daemon with the runtime agent bearer token.
- The daemon rejects requests without a valid bearer token or with invalid host/origin headers.
- Write tools require idempotency keys and expected revisions as defined in each input schema.
- Long-running calls execute in a thread pool so the stdio bridge stays responsive.
- Tool invocation restrictions apply in panel-only mode: while AskMe panel mode is active, Hermes guards tool calls from the host side.

## Language contract

Hosts must follow the `output_language` and `language_directive` returned by `askme_get_turn_context` (and `askme_get_result_context`): generated user-facing content uses the user's dominant language, even though instructions and tool descriptions are written in Chinese. Never translate or rewrite user text.

## Related documents

- [Host protocol](../architecture/host-protocol.md)
- [Other agents setup](../getting-started/other-agents.md)
- [Skill source](../../skills/askme/SKILL.md)
- [`schemas/mcp-tools.v1.json`](../../schemas/mcp-tools.v1.json)