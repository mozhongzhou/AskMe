# Context Packet and analysis

This document explains how AskMe assembles the Context Packet for host Agents and validates the structured `AnalysisDelta` they return.

## Context Packet

The Context Packet is assembled by `src/askme/application/context_assembler.py` and validated by `schemas/context-packet.v1.schema.json`. It is deterministic for the same state except for generated IDs and timestamps.

### Contents

- **Identity and purpose**: `schema_version`, `context_revision`, `generated_at`, `purpose` (turn, analysis, initial, candidate_selection, convergence, stage_summary, export, branch, question, work_item, result), `context_policy_version`, `task_revision`, `graph_revision`, `graph_hash`.
- **Language contract**: `output_language` (`zh` or `en`) and `language_directive`. The language is detected from the core question and the five most recent answers (CJK vs. Latin characters; ties favor Chinese). The directive is appended to every Agent-facing instruction block (opening, active question, pending analysis, learning strategy) and exposed at the top level. It tells the Agent to write user-facing output in the user's dominant language even though instructions are in Chinese, and never to translate or rewrite user text.
- **Task and branch**: task metadata, mode, coverage, current branch, work item (when applicable), opening method and instruction (for `OPENING` work items).
- **Turn**: derived state/next action, active question, queued question IDs, and pending analysis (raw answer text, method, instruction, last error).
- **Candidates and history**: active candidate set, enabled info versions, conflicts, question history (up to 200), repeated themes, recent answer summaries, evidence, recent events, todos, and source references.
- **Learning strategy**: strategy metadata, instruction (including composite enhancer sections), deterministic `context_state`, and modifier info.
- **Responsibilities**: budgets/truncations and `data_handling` flags (`contains_raw_user_text`, exclusion notes).

### Budgets and filtering

- `context.char_budget` (default 12000) bounds size; remaining space is filled deterministically and omissions are recorded in `budgets.truncations`.
- `HIGHLY_SENSITIVE` info versions are excluded.
- `context.learning_strategy_instruction_budget` (default 1600) and `context.learning_context_state_budget` (default 1400) limit learning content; instructions are truncated last (`…`) after the language directive is appended, and state is trimmed deterministically.
- `context.max_recent_answer_summaries`, `context.max_evidence`, and `context.max_recent_events` bound list sizes.
- For coach tasks with long material, an excerpt (default 12000 characters) is selected around current-question keywords.

## AnalysisDelta v1.1

Hosts submit `AnalysisDelta` through `askme_commit_analysis`. The authoritative schema is `schemas/analysis-delta.v1.1.schema.json` (`additionalProperties: false`).

### Required fields

`schema_version` (`"1.1"`), `op_id`, `task_id`, `answer_id`, `based_on_task_revision`, `answer_feedback`, `info_node_proposals`, `relations`, `premise_checks`, `conflict_proposals`, `coverage_update`, `candidate_set`, `evidence_refs`.

Optional fields include `based_on_branch_revision`, `based_on_question_revision`, `work_item_id`, `analysis_notes`, and `question_relations` (up to 4 per turn, task limit 60).

### Main sections

- **`answer_feedback`**: `summary` (one-sentence summary for the answer), `strategy_signal` (`verdict`, `next_move`, `note`, optional `error_tag`), and optional clarification text.
- **`info_node_proposals`** (≤50): proposals with `proposal_id`, `kind`, `content`, `source_refs`, `sensitivity`, optional `verification`, `volatility`, `applicable_scope`, `task_activation_proposal`.
- **`relations`** (≤100): Supports/Refutes/Supplements/DependsOn/ConflictsWith/DerivedFrom edges between proposal or existing node refs, with support levels and rationale.
- **`premise_checks`** (≤50): claim, status (`SUPPORTED_BY_EVIDENCE`, `REFUTED_BY_EVIDENCE`, `DISPUTED_OR_CONDITIONAL`, `INSUFFICIENT_INFO`, `USER_ASSUMPTION_NOT_FACT`), source refs, explanation.
- **`conflict_proposals`** (≤20): node refs, kind (`LOGICAL_INCONSISTENCY`, `SCOPE_MISMATCH`, `TEMPORAL_CHANGE`, `VAGUE_EXPRESSION`, `VALUE_TENSION`), description, conditions.
- **`coverage_update`**: `touched_areas`, `open_questions`.
- **`candidate_set`**: `generation_mode` (`brainstorm` or `deliberation`) and a bounded candidate list (schema maximum 8). Defaults come from `product.candidates.brainstorm_min` / `brainstorm_max` (1–4) in brainstorm mode and `product.candidates.deliberation_min` / `deliberation_max` (3–4) in deliberation mode; Coach tasks allow at most 2 next questions. Each candidate has text, angle tag, why fields, options 2–5, source refs, and recommended order.
- **`question_relations`**: optional semantic edges (`REFINES`, `DEPENDS_ON`, `CONTRADICTS`, `PARALLEL`, `DUPLICATES`) with rationale.
- **`evidence_refs`**: external evidence references (when available).

### Validation and commit

Validation runs before any write and rejects without partial persistence:

1. JSON Schema validation (extra fields rejected; sizes bounded).
2. Revision checks against current task/branch/question revisions.
3. Reference resolution: every `answer:`, `info_version:`, `proposal:` reference must exist and be visible in the current task/snapshot.
4. Domain rules: exactly one `DERIVED_SUMMARY` info node for substantive answers (FREE/CHOICE) — one sentence, ≤120 characters, no line breaks, sourced from the current answer; `SKIP` creates no info node; `UNSURE` creates exactly one `UNKNOWN` knowledge-gap node and no relations/conflicts; `DONT_UNDERSTAND` creates no gap node and requires feedback explanation.
5. Provenance derivation and activation clamping.
6. Idempotency fingerprint check; a commit writes projections, events, checkpoint, and completes the work item atomically.

## Questioning and learning instructions

- Questioning method instruction (`handoff`/`coach`/`custom`) is resolved per question and injected into `opening`, `turn.active_question`, and `turn.pending_analysis`, followed by the language directive. Custom instructions cannot override schemas or safety rules.
- Learning strategy instruction is injected with deterministic `context_state`; see [learning-engine.md](learning-engine.md).

## Results context

`askme_get_result_context` returns the frozen snapshot, required content sections, source reference catalog, and the same `output_language`/`language_directive` (both top-level and under `instructions`) so result content is generated in the user's language.

## Related documents

- [Contracts: analysis-delta](../contracts/analysis-delta.md)
- [Contracts: domain model](../contracts/domain-model.md)
- [Learning engine](learning-engine.md)
- [Security model](security-model.md)