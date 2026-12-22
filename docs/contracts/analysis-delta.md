# AnalysisDelta v1.1 contract guide

Authoritative schema: [`schemas/analysis-delta.v1.1.schema.json`](../../schemas/analysis-delta.v1.1.schema.json). The legacy `analysis-delta.v1.schema.json` baseline has been retired. Examples live under `examples/`.

## Top-level shape

Required: `schema_version` (`"1.1"`), `op_id`, `task_id`, `answer_id`, `based_on_task_revision`, `answer_feedback`, `info_node_proposals`, `relations`, `premise_checks`, `conflict_proposals`, `coverage_update`, `candidate_set`, `evidence_refs`.

Optional: `based_on_branch_revision`, `based_on_question_revision`, `work_item_id`, `analysis_notes`, `question_relations` (≤4).

The schema sets `additionalProperties: false`; unknown fields are rejected. Self-reported `source`, `confirmed`, or `origin_type` on proposals are not allowed — the server derives them.

## Fields

### `answer_feedback`

- `summary` — one-sentence summary of the answer (required for substantive answers). Must be one line, ≤120 characters, derived from the current answer.
- `strategy_signal` — `{verdict, next_move, note, error_tag?}` for learning strategies. `verdict` ∈ `MASTERED`, `PARTIAL`, `NOT_YET`, `UNKNOWN`; `next_move` ∈ `CONTINUE`, `DEEPER`, `HINT`, `REVIEW`, `RETRY`, `COMPLETE`, `NONE`; `error_tag` ∈ `CONCEPT`, `CALC`, `READING`, `PREREQ`, `EXPRESSION`, `TIME`, `NONE`.
- Optional clarification/explanation fields are shown in the panel when applicable.

### `info_node_proposals` (≤50)

Each proposal includes `proposal_id`, `kind`, `content`, `source_refs`, `sensitivity`, optional `verification`, `volatility`, `applicable_scope`, and `task_activation_proposal`.

- `kind` ∈ `FACT_CLAIM`, `BELIEF`, `VALUE`, `PREFERENCE`, `CONSTRAINT`, `CAPABILITY`, `ASSUMPTION`, `PREDICTION`, `UNKNOWN`, `IDENTITY_STABLE`, `DERIVED_SUMMARY`.
- `sensitivity` ∈ `NORMAL`, `SENSITIVE`, `HIGHLY_SENSITIVE`.
- Exactly one `DERIVED_SUMMARY` node is required for substantive answers (FREE/CHOICE); it must be one sentence, ≤120 characters, no line breaks, and reference the current answer. Additional nodes are allowed only for distinct information.
- `SKIP`: no info nodes. `UNSURE`: exactly one `UNKNOWN` gap node, no relations/conflicts. `DONT_UNDERSTAND`: no gap node; feedback explains and candidates restate the question.

### `relations` (≤100)

Edges between `proposal:<id>`, `info_node:<id>`, or `info_version:<id>` refs using `SUPPORTS`, `REFUTES`, `SUPPLEMENTS`, `DEPENDS_ON`, `CONFLICTS_WITH`, `DERIVED_FROM`, with `support_level` (`KEY`, `IMPORTANT`, `AUXILIARY`) and `rationale`.

### `premise_checks` (≤50)

`claim_text`, `status` (`SUPPORTED_BY_EVIDENCE`, `REFUTED_BY_EVIDENCE`, `DISPUTED_OR_CONDITIONAL`, `INSUFFICIENT_INFO`, `USER_ASSUMPTION_NOT_FACT`), `source_refs`, `explanation`.

### `conflict_proposals` (≤20)

`node_refs` (≥2), `conflict_kind` (`LOGICAL_INCONSISTENCY`, `SCOPE_MISMATCH`, `TEMPORAL_CHANGE`, `VAGUE_EXPRESSION`, `VALUE_TENSION`), `description`, `conditions`. Conflicts are stored with `OPEN` status; resolution is not automated.

### `coverage_update`

`touched_areas` and `open_questions` (string arrays) update task or branch coverage.

### `candidate_set`

`generation_mode` (`brainstorm` or `deliberation`) and a bounded candidate list (the schema allows up to 8). Production domain validation enforces `product.candidates.brainstorm_min` / `brainstorm_max` in brainstorm mode (defaults 1 and 4), `product.candidates.deliberation_min` / `deliberation_max` in deliberation mode (defaults 3 and 4), and at most 2 next questions for Coach (`coach`) tasks. Each candidate has `candidate_id`, `text`, `angle_tag`, `why_asked` (`purpose`, `wanted_info`, `helps_with`), `source_refs`, `options` (2–5 non-empty strings), and `recommended_order`. Near-duplicate candidates are rejected (`SIM >= 0.68`), and open questions are capped (`product.candidates.max_open_questions`, default 6).

### `question_relations` (≤4)

Optional `{from_question_ref, to_question_ref, relation, rationale?}` edges among `question:<id>` endpoints; relations are `REFINES`, `DEPENDS_ON`, `CONTRADICTS`, `PARALLEL`, `DUPLICATES`; task limit 60; `rationale` ≤120 characters single line.

### `evidence_refs` (≤50)

External evidence references when tool evidence is available. Evidence is untrusted external data and never becomes user facts automatically.

## Validation pipeline

1. **Schema** — JSON Schema (draft 2020-12) validation.
2. **Revisions** — task revision (and branch/question revisions when supplied) must match; stale writes return `STALE_REVISION` / `STALE_BRANCH_REVISION` / `STALE_QUESTION_REVISION`.
3. **References** — all refs resolve to answers, analyses, info versions, or proposals in scope (`REFERENCE_RESOLUTION_FAILED`); unavailable evidence returns `EVIDENCE_NOT_AVAILABLE`.
4. **Domain rules** — provenance derivation, activation clamping, summary-node rules, option bounds, duplicate candidates, options validation (`ANALYSIS_DOMAIN_INVALID`).
5. **Atomic commit** — projections, events, checkpoint, learning signal state, candidate activation, review queue, and work-item completion commit together; failures roll back without partial writes.
6. **Idempotency** — replay of the same `(tool_name, idempotency_key)` with the same fingerprint returns the original response; a different fingerprint raises `IDEMPOTENCY_CONFLICT`.

## Provenance derivation

- Panel-authored content → `PANEL_USER` (`VERBATIM_QUOTE` if a substring of an answer, else `STRUCTURED_SUMMARY`).
- Content that is a verbatim substring of a referenced answer → that answer’s origin (`VERBATIM_QUOTE`).
- Content matching referenced evidence quotes → `TOOL_EVIDENCE` + `EXTERNAL_EXCERPT`.
- Speculative kinds (belief, value, assumption, prediction) → `AGENT_INFERENCE` + `INFERENCE`; otherwise `AGENT_INFERENCE` + `STRUCTURED_SUMMARY`.
- Belief, value, and assumption nodes are never auto-activated; activation follows policy (`recommended`, `confirm_all`, `type_based`) and confirmation state.

## Error codes commonly returned

`SCHEMA_VIOLATION`, `ANALYSIS_DOMAIN_INVALID`, `ANALYSIS_SCHEMA_INVALID`, `EVIDENCE_NOT_AVAILABLE`, `REFERENCE_RESOLUTION_FAILED`, `STALE_REVISION`, `STALE_BRANCH_REVISION`, `STALE_QUESTION_REVISION`, `ANALYSIS_PENDING`, `IDEMPOTENCY_CONFLICT`. See `src/askme/errors.py` for all codes.