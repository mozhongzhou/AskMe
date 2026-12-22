# Architecture Decision Records (ADRs)

ADRs record significant technical and product decisions. Accepted decisions are not rewritten; changes are recorded in a new ADR, a superseding decision, or an `## Errata` section pointing to current behavior. Original ADR texts may be in Chinese; new ADRs should include an English title and summary.

## Index

| ADR | Title | Status | Related / revised by |
|---|---|---|---|
| [ADR-001](ADR-001-runtime.md) | Host-first Runtime (reasoning runtime separated from core) | Accepted | Revised by ADR-006, ADR-013 |
| [ADR-002](ADR-002-storage-events.md) | Storage, event history, checkpoints, transactions, migrations | Accepted | Revised by ADR-015, ADR-016; see Errata for migrations 0002–0013 |
| [ADR-003](ADR-003-mcp-host.md) | MCP SDK, transport, Host compatibility | Accepted | See Errata for 33/20 tool counts and generic host protocol |
| [ADR-004](ADR-004-local-security.md) | Local identity, access control, browser security | Accepted | Supplemented by ADR-013, ADR-014; see Errata for token filenames and local sessions |
| [ADR-005](ADR-005-tech-stack.md) | Tech stack and repository layout | Accepted | See Errata for current docs layout |
| [ADR-006](ADR-006-process-topology.md) | Process topology (local daemon + thin MCP stdio bridge) | Accepted | See Errata for current runtime paths and autostart |
| [ADR-007](ADR-007-concurrency-idempotency.md) | Concurrency, optimistic revisions, idempotency | Accepted | See Errata for error codes and per-branch concurrency |
| [ADR-008](ADR-008-infonode-scope-version.md) | InfoNode scope, version chain, TaskInfoReference | Accepted | Revised by ADR-013, ADR-016; see Errata |
| [ADR-009](ADR-009-context-assembler.md) | Context Assembler selection order, budgets, sensitivity filter | Accepted | See Errata for language contract and learning strategy fields |
| [ADR-010](ADR-010-analysis-delta-validation.md) | AnalysisDelta validation, reference resolution, versioning | Accepted | Revised by ADR-013, ADR-016; see Errata for v1.1 fields |
| [ADR-011](ADR-011-privacy-deletion-events.md) | Event privacy, deletion, backup boundaries | Accepted | Revised by ADR-015, ADR-016; see Errata |
| [ADR-012](ADR-012-product-pending-config.md) | Configuration scheme for pending product choices | Accepted | Supplemented by ADR-013/014; see Errata for later provisional keys |
| [ADR-013](ADR-013-source-provenance-authorization.md) | Source provenance, host relay, confirmation, trust model | Accepted | Supplements/revises ADR-004/008/010; see Errata |
| [ADR-014](ADR-014-tool-authorization-policy.md) | External tool authorization policy | Accepted | Supplements ADR-004; extension points via ADR-012; see Errata |
| [ADR-015](ADR-015-storage-recovery-semantics.md) | Storage recovery semantics | Accepted | Revises ADR-002/011; see Errata |
| [ADR-016](ADR-016-initial-schema-scope.md) | Initial schema scope (28 initial + 8 deferred, remove meta) | Accepted | Revises ADR-002/008/010/011; see Errata |
| [ADR-017](ADR-017-learning-strategies.md) | Pluggable learning strategies and deterministic engines | Accepted | See Errata for composable enhancers and AI recommendation |

## Notes

- Earlier Phase 0 baseline documents, review reports, and old specifications are historical and are kept in a gitignored local directory; they are not part of the public tree. Current behavior is documented in `docs/architecture/`, `docs/contracts/`, and `docs/user-guide/`.
- For current schema details, start with [docs/contracts/README.md](../contracts/README.md) and `schemas/`.
- When a later change alters an accepted decision's numbers or scope, add an `## Errata` section to that ADR instead of editing its decision text.
