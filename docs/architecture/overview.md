# Architecture overview

This document describes the current AskMe architecture. For historical decisions, see [ADR index](../adr/README.md). Machine-readable contracts live in `schemas/`.

## Design invariants

1. **The server does not call an LLM.** It validates, persists, projects, versions, and enforces boundaries. Host Agents perform reasoning through MCP or the Host Bridge.
2. **Answers are saved before analysis.** Submitting an answer advances the task to `ANALYSIS_PENDING` regardless of host availability.
3. **Only validated deltas change the domain.** `AnalysisDelta` is validated against JSON Schema, references, domain rules, and revisions before an atomic commit.
4. **Provenance is derived server-side.** Origin, content form, activation state, and verification are computed from answer text and source references rather than trusted from model self-reports.
5. **State is optimistic and append-only in history.** Writes compare revisions, events are append-only, and periodic checkpoints allow consistency verification.
6. **Local-first by default.** Loopback binding, SQLite single file, runtime tokens in the data directory, no external network calls by default.
7. **UI and content language are decoupled.** The web UI uses explicit key-based dictionaries; generated content follows the user's dominant language via Context Packet directives.

## Module layers

| Layer | Location | Responsibilities |
|---|---|---|
| Domain | `src/askme/domain/` | Enums, state transition predicates, turn derivation, provenance derivation, reference parsing, event payload validation, tool authorization policy |
| Application | `src/askme/application/` | Services for tasks, candidates, answers, analysis, opening, questioning, branches, results, exports, host bindings, work items, launch, panel mode, recovery, review queue, material reader, context assembler, learning strategies |
| Adapters | `src/askme/adapters/` | HTTP (FastAPI app + route modules), MCP stdio bridge and dispatch, SQLite database/migrations, Markdown/JSON export renderers |
| Entry points | `src/askme/cli.py` | CLI (`init`, `serve`, `stop`, `status`, `pair`, `auth`, `doctor`, `context`, `export`, `mcp-stdio`) |
| Frontend | `src/askme/web/` | Zero-build workbench HTML/CSS/JS and i18n dictionaries |
| Data/contracts | `schemas/`, `migrations/`, `policies/`, `examples/` | Schemas and MCP catalog, append-only SQLite migrations, policy packs, fixtures |

Supporting modules: `config.py` (validated configuration with provisional product defaults), `errors.py` (stable error codes and UI `message_key` details), `i18n.py` (minimal server-side locale for generated Markdown), `timeutil.py`, `ids.py`.

## Process topology

- **Local daemon**: FastAPI/uvicorn process bound to `127.0.0.1:18741` by default. It owns the SQLite database, serves the static workbench and HTTP API, and records the runtime installation metadata (`runtime/install.json`).
- **MCP stdio bridge**: `askme mcp-stdio` is a thin process started by a host Agent. It forwards tool calls to the daemon over loopback HTTP with the runtime agent token. It holds no domain state.
- **Host Agent**: Hermes (via plugin), Claude Code, Codex, or another MCP client. It receives work items, reads the Context Packet, and submits structured results.
- **Browser**: loads the workbench from the daemon, creates a local session (or exchanges a pairing code/launch ticket), and interacts with HTTP endpoints.

```text
Host Agent  --(MCP stdio)-->  askme mcp-stdio  --(loopback HTTP + token)-->  AskMe daemon
     ^                                                                          |
     | work item / context / submit                          SQLite WAL, exports, backups
     |                                                                          |
Browser  <------------------ static workbench + Panel API ---------------------+
```

## Main request flows

### Task creation and opening

1. The panel or MCP creates a task in a workspace, binds a policy, and seeds default settings.
2. Initial candidates are normally produced by the host Agent from an `OPENING` work item; the workbench two-stage flow queues an `OPENING` work item only after the user sets the default questioning method and clicks Start asking.
3. `askme_commit_initial_candidates` (or the work item handler) validates candidates and either leaves them `PROPOSED` or activates them when completing the opening work item.
4. Candidates that are activated become `question_nodes` (`ACTIVE` or `QUEUED`).

### Answer → analysis → projection

1. `submit_answer` stores the raw answer, revision-checks the task, marks the answer `ANALYSIS_PENDING`, creates a pending analysis, and creates an `ANALYSIS` work item plus outbox record in one transaction.
2. The host receives the work item, calls `askme_get_turn_context`, and submits an `AnalysisDelta` via `askme_commit_analysis`.
3. Validation checks schema, revision, references, provenance, domain rules, and idempotency. A successful commit atomically updates projections, writes events, appends a checkpoint, resolves the work item, and may materialize review questions.
4. The graph endpoint projects question nodes, info nodes, candidate sets, analysis nodes, conflicts, relations, and statuses for the workbench.

### Result generation

1. A result request creates a barrier if analyses are pending; once resolved it freezes an immutable snapshot and queues a `RESULT` work item.
2. The host reads `askme_get_result_context` and submits ten structured sections via `askme_commit_result`.
3. The server validates source references, stores a versioned immutable artifact (old versions become `SUPERSEDED`), and exposes Markdown/JSON download.

## Data stores and contracts

- **SQLite**: migrations `0001` through `0013` cover core domain, branches, host bridge/work items/results, panel auto-connect, questioning methods, opening work item, agent trace, multi-task sessions, default workspaces, question relations, learning states, strategy engines, and review queue. See [storage-and-recovery.md](storage-and-recovery.md).
- **Schemas**: `schemas/` is authoritative; `docs/contracts/` provides guides. The MCP catalog lists 33 tools, 20 of which are exposed.
- **Concurrency**: optimistic revisions on tasks, branches, and questions; SQLite `BEGIN IMMEDIATE` write transactions; idempotency records keyed by `(tool_name, idempotency_key)` with request fingerprints.
- **Host bridge**: work items are the single authority for delivery state; `host_outbox` is a same-transaction projection; bindings link tasks to host sessions. See [host-protocol.md](host-protocol.md).

## Related documents

- [Storage and recovery](storage-and-recovery.md)
- [Security model](security-model.md)
- [Context and analysis](context-and-analysis.md)
- [Host protocol](host-protocol.md)
- [Learning engine](learning-engine.md)
- [Frontend](frontend.md)
- [Contracts guide](../contracts/README.md)