# State machines

This guide summarizes the current enums and transitions. Enums live in `src/askme/domain/enums.py`; transition predicates are in `src/askme/domain/state_machines.py`.

## Task

`CREATED` → `ACTIVE` | `PAUSED` | `ARCHIVED`  
`ACTIVE` → `PAUSED` | `STAGE_CONVERGED` | `COMPLETED` | `ARCHIVED`  
`PAUSED` → `ACTIVE` | `ARCHIVED`  
`STAGE_CONVERGED` → `ACTIVE` | `COMPLETED` | `ARCHIVED`  
`COMPLETED` → `ARCHIVED`  
`ARCHIVED` → (terminal)

Deleting a task from the panel sets `deleted_at` and moves it to `ARCHIVED` (soft delete).

## Question

`QUEUED` → `ACTIVE` | `CLOSED`  
`ACTIVE` → `ANSWERED` | `CLOSED`  
`ANSWERED` → (terminal)  
`CLOSED` → (terminal)

Uniqueness: at most one `ACTIVE` question per branch (multi-branch mode). Legacy single-ACTIVE behavior applies only when multi-branch is disabled for legacy tasks.

## Answer / analysis status

- Answer analysis status: `ANALYSIS_PENDING` → `ANALYSIS_COMMITTED` | `ANALYSIS_FAILED`; `ANALYSIS_FAILED` may return to `ANALYSIS_PENDING` on retry.
- Analysis status: `PENDING` → `COMMITTED` | `FAILED`; `FAILED` may be retried to `COMMITTED`/`FAILED`.

## Candidate set and candidates

- Candidate set: `PROPOSED` → `PARTIALLY_SELECTED` | `SELECTED` | `DEFERRED` | `DISMISSED` | `EXPIRED`; `PARTIALLY_SELECTED` may repeat or move to `SELECTED`/`DEFERRED`/`DISMISSED`/`EXPIRED`; `DEFERRED` may move to `PARTIALLY_SELECTED`/`SELECTED`/`DISMISSED`/`EXPIRED`; `SELECTED`/`DISMISSED`/`EXPIRED` are terminal.
- Candidate: `PROPOSED` → `SELECTED` | `DEFERRED` | `DISMISSED` | `EXPIRED`; `DEFERRED` → `SELECTED` | `DISMISSED` | `EXPIRED`; terminal states are final.

## Info node references and conflicts

- Task info reference activation: `PENDING_CONFIRMATION` → `ACTIVE` | `DISABLED`; `ACTIVE` → `DISABLED`; `DISABLED` → `ACTIVE`.
- Conflict: `OPEN` → `EXPLAINED_UNRESOLVED` | `RESOLVED` | `DISMISSED`; `EXPLAINED_UNRESOLVED` → `RESOLVED` | `DISMISSED`; `RESOLVED`/`DISMISSED` terminal.

## Turn derivation

`derive_turn` computes `turn.state` and `turn.next_expected_action` in priority order:

1. Task status terminal/paused: `PAUSED` → `resume_task`; `ARCHIVED`/`COMPLETED`/`CONVERGED` → `none`.
2. Pending analysis: `ANALYSIS_PENDING`, `ANALYSIS_INVALID`, `ANALYSIS_STALE`, `ANALYSIS_FAILED` → `commit_analysis`; committed with an active candidate set → `READY_FOR_SELECTION` → `select_candidates`; committed without one → `ANALYSIS_COMMITTED` → `none`.
3. Active question → `QUESTION_ACTIVE` → `submit_answer`.
4. Active candidate set (`PROPOSED`/`PARTIALLY_SELECTED`/`DEFERRED`) → `READY_FOR_SELECTION` → `select_candidates`.
5. `CREATED`/`ACTIVE` with no candidate set and no current question → `NEEDS_INITIAL_CANDIDATES` → `commit_initial_candidates`.
6. Otherwise `NO_ACTIVE_QUESTION` / `none`.

## Work items

`OPEN` → `CLAIMED` → `DELIVERED` → `COMPLETED` or `RETRYABLE`/`NEEDS_ATTENTION`; releases/reset return to `OPEN` or `RETRYABLE`; cancellation → `CANCELLED`. Allowed UI/API terminal statuses are `COMPLETED` and `CANCELLED`.

| Status | Meaning |
|---|---|
| `OPEN` | Available for claim/delivery |
| `CLAIMED` | Claimed by a host binding; lease expires after 30 seconds |
| `DELIVERED` | Injected/delivered to the host; redelivery after 180 seconds, or 900 seconds once started |
| `RETRYABLE` | Failed transiently; eligible after backoff |
| `COMPLETED` | Committed successfully |
| `NEEDS_ATTENTION` | Budget exhausted or stale result base; reason recorded |
| `CANCELLED` | Cancelled (task deleted, analysis abandoned, barrier resolved) |

## Result request and artifact

- Result request: `WAITING_FOR_ANALYSIS` → `QUEUED` → `CLAIMED` → `GENERATING` → `READY`; transitions to `FAILED`, `STALE`, or `CANCELLED` as applicable. `STALE` occurs when the graph changes after the snapshot.
- Result artifact: `GENERATING` → `READY` | `FAILED`; a newer commit marks the old artifact `SUPERSEDED`. Artifacts are immutable.

## Host binding and panel lease

- Binding: `ACTIVE` → `STALE` / `REVOKED` / `EXPIRED`. Hermes bindings stale after 90 seconds without heartbeat; generic host bindings do not use that heartbeat expiry.
- Panel lease: active while heartbeats arrive (Hermes 20 seconds; generic host 12 hours); otherwise expired/locked (HTTP 423).

## Branch compatibility

With `product.branch.multi_branch_enabled = false`, tasks that already have multiple branches or multiple ACTIVE questions become `LEGACY_READ_ONLY`. Writes raise `LEGACY_READ_ONLY` until the flag is re-enabled and reconciliation confirms a consistent graph.

## Related documents

- [Domain model](domain-model.md)
- [Host protocol](../architecture/host-protocol.md)
- [Storage and recovery](../architecture/storage-and-recovery.md)