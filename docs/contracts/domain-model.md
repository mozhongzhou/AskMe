# Domain model

This guide describes the current entities, relationships, and invariants. DDL lives in `migrations/`; enums live in `src/askme/domain/enums.py`.

## Core aggregate

```text
Workspace 1 ── * Task 1 ── * Branch
                         │
                         ├── * CandidateSet 1 ── * QuestionCandidate
                         ├── * QuestionNode (tree via parent_question_id; branch_id; question_relations)
                         │      ├── * Answer (latest_answer_id; answer revisions)
                         │      └── * Analysis (attempts, runtime records, feedback, delta, checkpoints)
                         ├── * InfoNodeVersion / TaskInfoReference / InfoNodeRelation
                         ├── * Conflict / PremiseCheck
                         ├── * WorkItem ── * DeliveryAttempt / HostOutbox
                         ├── * ResultRequest ── ResultSnapshot ── * ResultArtifact ── * ResultClaim
                         ├── * QuestionLearningState / TaskLearningState / QuestionPrerequisite / ReviewQueue
                         └── * Event (append-only) / Checkpoint
```

### Workspace and Task

- Workspace groups tasks; default workspaces are seeded once (`ws_default_work`, `ws_default_learn`, `ws_default_create`, `ws_default_life`, `ws_default_other`) and are not recreated after deletion.
- Task holds `head_question`, `description`, `task_kind`, `status`, `revision`, `graph_revision`, current question/candidate-set/pending-analysis pointers, `compat_mode`, and policy binding.
- Task settings (`task_settings`) store `task.mode` (`handoff`/`coach`), `interview.mode` (`brainstorm`/`deliberation`), questioning method keys, `learning.strategy`, `learning.strategy_modifiers`, coach material, and provisional product overrides.

### Branch

- A task has a root branch (`TASK_ROOT`) and optionally child branches for parallel exploration.
- Branch carries `origin_kind`, origin question/analysis/candidate, label, status, revision, and coverage.
- At most one ACTIVE question per branch in multi-branch mode.

### QuestionNode, CandidateSet, Answer

- Questions are tree nodes linked by `parent_question_id` and `branch_id`; optional semantic `question_relations` (`REFINES`, `DEPENDS_ON`, `CONTRADICTS`, `PARALLEL`, `DUPLICATES`) and prerequisite edges (`question_prerequisites`, prerequisite → goal).
- Questions carry text, why fields (`why_purpose`, `why_wanted_info`, `why_helps_with`), options, status, queue position, and questioning method (task default or per-question override).
- Candidate sets have a generation mode (`initial`, `brainstorm`, `deliberation`) and candidate statuses. Activation creates question nodes; auto-expansion and open-question caps apply.
- Answers store raw text, exit kind (`CHOICE`, `FREE`, `UNSURE`, `DONT_UNDERSTAND`, `SKIP`), content quality (`SUBSTANTIVE`, `EMPTY`, `PUNCTUATION_ONLY`), origin type (`PANEL_USER`, `HOST_REPORTED_USER_INPUT`, `TOOL_EVIDENCE`, etc.), and an analysis status. Answer revisions preserve history; re-answering supersedes the previous answer for analysis.

### Analysis and InfoNode

- Analyses belong to an answer and task/branch; statuses `PENDING`, `COMMITTED`, `FAILED`; store feedback JSON, committed delta, error info, and runtime records (`HOST_AGENT` metadata).
- InfoNodes are task-local or workspace-reusable (`TASK_LOCAL`, `WORKSPACE_REUSABLE`), versioned (`info_node_versions`), and referenced by tasks at a specific version (`task_info_references`). A node’s `current_version_id` points to the latest version; versions are immutable.
- Version fields: content, kind, sensitivity, verification (`VERIFIED`/`SUPPORTED`/`DISPUTED`/`REFUTED`/`UNVERIFIED`/`NOT_APPLICABLE`), volatility, applicable scope, origin type, content form (`VERBATIM_QUOTE`, `STRUCTURED_SUMMARY`, `INFERENCE`, `EXTERNAL_EXCERPT`), source refs.
- Info relations (`SUPPORTS`, `REFUTES`, `SUPPLEMENTS`, `DEPENDS_ON`, `CONFLICTS_WITH`, `DERIVED_FROM`) and support levels (`KEY`, `IMPORTANT`, `AUXILIARY`).
- Info node kinds: `FACT_CLAIM`, `BELIEF`, `VALUE`, `PREFERENCE`, `CONSTRAINT`, `CAPABILITY`, `ASSUMPTION`, `PREDICTION`, `UNKNOWN`, `IDENTITY_STABLE`, `DERIVED_SUMMARY`. Speculative kinds (belief/value/assumption/prediction) derive to `AGENT_INFERENCE`/`INFERENCE`; belief/value/assumption never auto-activate.

### Conflicts and premise checks

- Conflict kinds: `LOGICAL_INCONSISTENCY`, `SCOPE_MISMATCH`, `TEMPORAL_CHANGE`, `VAGUE_EXPRESSION`, `VALUE_TENSION`; statuses `OPEN`, `EXPLAINED_UNRESOLVED`, `RESOLVED`, `DISMISSED`.
- Premise check statuses: `SUPPORTED_BY_EVIDENCE`, `REFUTED_BY_EVIDENCE`, `DISPUTED_OR_CONDITIONAL`, `INSUFFICIENT_INFO`, `USER_ASSUMPTION_NOT_FACT`.

### Host bridge entities

- `HostBinding`: profile/session/surface/role/status/binding epoch tied to a task.
- `WorkItem`: `OPENING`, `ANALYSIS`, or `RESULT` with base revisions, status, claim/delivery counters, attention reason; `HostOutbox` mirrors work items in the same transaction; `HostDeliveryAttempt` records delivery outcomes.
- `PanelLaunchTicket`: one-time hashed launch tickets; `HostAutoConnectOffer`: pending auto-connect offers; panel sessions and mode leases live in auth/panel-mode tables.

### Results

- `ResultRequest` tracks barrier/snapshot basis and status; `ResultSnapshot` stores the frozen graph/task basis and source catalog.
- `ResultArtifact` stores versioned immutable content (`content_json`, markdown, source refs, statuses `GENERATING`/`READY`/`FAILED`/`SUPERSEDED`); `ResultClaim` stores claims (EVIDENCE, PREFERENCE, ASSUMPTION, OPEN_QUESTION, RECOMMENDATION) with source refs.
- Ten content sections: `task_restatement`, `evidence_supported`, `user_preferences`, `user_constraints`, `assumptions`, `open_questions`, `conflicts_and_conditions`, `recommendations`, `next_steps`, `sources_and_versions`.

### Learning state

- `QuestionLearningState`: verdict, next move, note, per-strategy data (`strategy_data_json`).
- `TaskLearningState`: strategy id and state JSON per task.
- `QuestionPrerequisite`: prerequisite → goal edges.
- `ReviewQueue`: due reviews materialized as active questions and marked done on answer.

### Auth and audit

- `PanelSession` (hashed tokens, CSRF hash, TTL, revocation), pairing codes, launch tickets, panel mode leases.
- `Event` append-only envelope with task sequence and payload whitelist; `Checkpoint` structural snapshots; `IdempotencyRecord` for replay; `RuntimeRecord` for host runtime metadata; `ExportArtifact` for exports; `AgentTraceEvent`.

## Identifiers and references

- Server IDs use prefixed opaque forms (`<prefix>_<32 lowercase hex>`) defined in `schemas/askme-common.v1.schema.json`, for example `ws_...` (workspace), `task_...` (task), `trev_...` (task revision), `br_...` (branch), `cset_...` / `cand_...` (candidate set / candidate), `q_...` (question), `ans_...` / `arev_...` (answer / answer revision), `ana_...` (analysis), `node_...` / `nver_...` (info node / info node version), `conf_...` (conflict), `wi_...` (work item), `rreq_...` / `snap_...` / `rart_...` / `rclaim_...` (result request / snapshot / artifact / claim), `exp_...` (export), and `evt_...` (event).
- Source references use typed prefixes: `answer:<id>`, `analysis:<id>`, `info_node:<id>`, `info_version:<id>`, `proposal:<id>`, `question:<id>`.
- All timestamps are UTC ISO-8601 strings; tasks/branches/questions use integer revisions for optimistic concurrency.

## Invariants

- Answers exist before analysis; analysis commits are atomic and idempotent.
- Exactly one `DERIVED_SUMMARY` info node per substantive answer; `SKIP`/`UNSURE`/`DONT_UNDERSTAND` follow their specific rules.
- Events never contain raw answer text or info node content.
- One ACTIVE question per branch; legacy tasks may become `LEGACY_READ_ONLY` when multi-branch is disabled.
- Result artifacts are immutable; superseding never deletes old versions.
- `HIGHLY_SENSITIVE` info nodes are excluded from Context Packets.

## Related documents

- [State machines](state-machines.md)
- [AnalysisDelta guide](analysis-delta.md)
- [Storage and recovery](../architecture/storage-and-recovery.md)