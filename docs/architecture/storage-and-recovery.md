# Storage, events, and recovery

This document summarizes the current persistence model. Decisions are recorded in ADR-002, ADR-007, ADR-011, ADR-015, and ADR-016, with errata reflecting later migrations.

## Database

- Single SQLite file at `<data-dir>/data/askme.db`.
- PRAGMAs: `foreign_keys=ON`, `journal_mode=WAL`, `synchronous=FULL`, `busy_timeout=5000`.
- Python standard library `sqlite3`; no ORM. Application services use `UnitOfWork` to manage transactions and queries.
- Writer transactions use `BEGIN IMMEDIATE`; concurrent writes serialize and revision checks reject stale writes.

### Migration history

| Migration | Main additions |
|---|---|
| `0001_init.sql` | Core workspaces, tasks, task settings/revisions/coverage, policy bindings, candidate sets/candidates, questions, answers/revisions, analyses/attempts, runtime records, info nodes/versions/references/relations, conflicts, premise checks, events, checkpoints, idempotency records, confirmations, panel sessions, export artifacts |
| `0002_p2_04_branch.sql` | Interview branches, branch coverage, host bindings, result requests/barriers/snapshots/artifacts/claims, work items, outbox, delivery attempts, launch tickets |
| `0003_p2_04_b6_index_switch.sql` | Rebuilds analyses with per-branch active-question uniqueness index |
| `0004_p2_04_panel_home_auto_connect.sql` | Auto-connect offers and launch ticket updates |
| `0005_p2_04_questioning_method.sql` | Questioning-method columns |
| `0006_p2_04_opening_work_item.sql` | Rebuilds work items/outbox for opening work items |
| `0007_agent_trace.sql` | Agent trace events |
| `0008_panel_session_multi_task.sql` | Panel session multi-task binding fields |
| `0009_default_workspaces_two_modes.sql` | Default workspace data for two task modes |
| `0010_question_relations.sql` | Question semantic relations |
| `0011_learning_modes.sql` | Per-question learning states |
| `0012_strategy_engines.sql` | Task learning states and question prerequisites |
| `0013_review_queue.sql` | Spaced review queue |

Migrations are append-only. `schema_migrations` records version, name, applied time, and checksum; a checksum mismatch prevents startup. Before applying pending migrations, AskMe writes a SQLite backup to `<data-dir>/backups/` and restores it if migration fails. `backup.keep_last` limits retained backups.

## Transactions, revisions, and idempotency

- Tasks, branches, and questions carry integer revisions. Write requests pass `expected_revision` (and branch/question revisions for branch-scoped writes); mismatch returns `STALE_REVISION`, `STALE_BRANCH_REVISION`, or `STALE_QUESTION_REVISION`.
- Domain projection updates and their events are committed in the same transaction.
- `idempotency_records` stores `(tool_name, idempotency_key)` → request fingerprint and response JSON. Same key + same fingerprint returns the original response; same key + different fingerprint returns `IDEMPOTENCY_CONFLICT`. Retention is configured by `idempotency.retention_days`.
- Multi-branch compatibility: if `product.branch.multi_branch_enabled` is disabled while a task already has multiple branches or ACTIVE questions, the task becomes `LEGACY_READ_ONLY`; writes raise `LEGACY_READ_ONLY` until reconciliation verifies consistency and the feature is re-enabled.

## Events

- `events` is append-only (database triggers block update/delete), with a per-task monotonic `task_seq` and `aggregate_revision`.
- The event schema and payload whitelist are in `schemas/domain-events.v1.json`; payloads never include raw user text, info content, or quotes. Workspace-level events use null task fields.
- Events record structural changes (task created, candidates committed, answer submitted, analysis committed, result committed, export created, work item transitions, and so on). Reconstruction compares the event fold against checkpoints and projections.

## Checkpoints and verification

- A checkpoint stores a deterministic structural snapshot (task, questions, candidate sets, info references, conflicts, analyses, info nodes), its SHA-256 hash, task revision, event sequence, and trigger.
- Analysis commits and other major transitions write a checkpoint in the same transaction.
- `askme doctor` / `doctor_verify` checks event sequence continuity, checkpoint hash consistency, projection consistency, and invariants such as one ACTIVE question per branch and valid branch references. Failures are reported as issues; `doctor` does not mutate data.
- Recovery does not rewrite history. If a projection is inconsistent, diagnose and restore from backup rather than patching silently.

## Host work-item and outbox durability

- `work_items` is the authority for status and counters; `host_outbox` is projected in the same transaction.
- Claims use a hashed claim token and a 30-second lease (`CLAIM_LEASE_SECONDS`), redelivery after 180 seconds, started redelivery after 900 seconds, and bounded attempts/failures/recoveries with backoff. Expired claims and deliveries are recovered when the panel loads the graph or when requested.
- `host_delivery_attempts` records delivery outcomes.
- Work-item statuses: `OPEN`, `CLAIMED`, `DELIVERED`, `RETRYABLE`, `COMPLETED`, `NEEDS_ATTENTION`, `CANCELLED`. `attention_reason` explains exhausted delivery/claim budgets, stalled claims, or stale result bases.

## Result snapshots

- A result request waits at a barrier until pending analyses are terminal, then stores a `result_snapshots` row containing the frozen graph/task basis.
- Artifacts are immutable; a new commit for the same request supersedes older artifacts (`SUPERSEDED`) instead of overwriting.
- If the graph hash changes after the snapshot, the request becomes `STALE` and new commits are rejected with `STALE_RESULT_BASE`/`STALE_REFERENCE`.

## Backups and deletion

- Backups use the SQLite backup API and include manifest metadata (application version, schema version, checksum); they exclude tokens.
- Soft-deleted tasks remain in the database with `deleted_at` set and status `ARCHIVED`; events remain append-only and minimal. Export files are not removed automatically.
- Full local deletion is a user operation on the data directory with the daemon stopped.

See [user-guide/data-and-privacy.md](../user-guide/data-and-privacy.md) for user-facing details and [ADR-015](../adr/ADR-015-storage-recovery-semantics.md) for the decision record.