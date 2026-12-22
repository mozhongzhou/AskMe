-- AskMe database schema — migration 0001 (Phase 1 initial scope, revised per Phase 0 Final Review)
-- Target: SQLite >= 3.37 (STRICT tables, partial indexes, json_valid)
--
-- Scope decision (ADR-016 / docs/phase-0/SCHEMA_INVENTORY.md):
--   * 28 tables required by the Phase 1 vertical slice.
--   * 8 later-phase tables live in migrations/planned/0002_phase2.sql (not applied by Phase 1 runner).
--   * `meta` was removed (schema_migrations already owns schema version metadata).
--
-- Conventions:
--   * IDs: "<prefix>_<32 lowercase hex>" (UUIDv7 hex).
--   * Timestamps: UTC ISO-8601 text.
--   * JSON: TEXT with CHECK (json_valid(...)).
--   * Provenance is split into independent fields:
--       answers.origin_type              IN ('PANEL_USER','HOST_REPORTED_USER_INPUT')
--       info_node_versions.origin_type   IN ('PANEL_USER','HOST_REPORTED_USER_INPUT','HOST_REPORTED_CONSENT','AGENT_INFERENCE','TOOL_EVIDENCE')
--       info_node_versions.content_form  IN ('VERBATIM_QUOTE','STRUCTURED_SUMMARY','INFERENCE','EXTERNAL_EXCERPT')
--       verification is a separate dimension; authorization is recorded via actors/challenges/events.
--   * Events are append-only. Event payloads never copy raw user text or InfoNode content.
--   * Events intentionally have no FK on workspace_id/task_id so hard-purged tasks can keep
--     non-sensitive ID-only tombstone events.

PRAGMA foreign_keys = ON;

CREATE TABLE schema_migrations (
    version     INTEGER PRIMARY KEY,
    name        TEXT NOT NULL,
    applied_at  TEXT NOT NULL,
    checksum    TEXT NOT NULL
) STRICT;

-- ---------------------------------------------------------------------------
-- Workspace / task / policy
-- ---------------------------------------------------------------------------

CREATE TABLE workspaces (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    description TEXT,
    revision    INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL,
    deleted_at  TEXT
) STRICT;

CREATE TABLE tasks (
    id                       TEXT PRIMARY KEY,
    workspace_id             TEXT NOT NULL REFERENCES workspaces(id),
    head_question            TEXT NOT NULL,
    description              TEXT,
    task_kind                TEXT,
    task_kind_source         TEXT CHECK (task_kind_source IS NULL OR task_kind_source IN ('USER_SPECIFIED', 'LLM_INITIAL', 'USER_CORRECTED')),
    main_axis                TEXT,
    policy_binding_id        TEXT REFERENCES policy_bindings(id),
    status                   TEXT NOT NULL CHECK (status IN ('CREATED', 'ACTIVE', 'PAUSED', 'STAGE_CONVERGED', 'COMPLETED', 'ARCHIVED')),
    revision                 INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    current_question_id      TEXT REFERENCES question_nodes(id) ON DELETE SET NULL,
    active_candidate_set_id  TEXT REFERENCES candidate_sets(id) ON DELETE SET NULL,
    pending_answer_id        TEXT REFERENCES answers(id) ON DELETE SET NULL,
    pending_analysis_id      TEXT REFERENCES analyses(id) ON DELETE SET NULL,
    last_event_seq           INTEGER NOT NULL DEFAULT 0 CHECK (last_event_seq >= 0),
    created_at               TEXT NOT NULL,
    updated_at               TEXT NOT NULL,
    completed_at             TEXT,
    archived_at              TEXT,
    deleted_at               TEXT
) STRICT;

CREATE INDEX ix_tasks_workspace_status ON tasks(workspace_id, status, updated_at);

CREATE TABLE task_settings (
    task_id    TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    key        TEXT NOT NULL,
    value_json TEXT NOT NULL CHECK (json_valid(value_json)),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (task_id, key)
) STRICT;

CREATE TABLE task_revisions (
    id               TEXT PRIMARY KEY,
    task_id          TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    revision_no      INTEGER NOT NULL CHECK (revision_no >= 1),
    head_question    TEXT NOT NULL,
    description      TEXT,
    main_axis        TEXT,
    task_kind        TEXT,
    task_kind_source TEXT,
    change_reason    TEXT,
    actor_type       TEXT NOT NULL,
    actor_id         TEXT,
    source_event_id  TEXT,
    created_at       TEXT NOT NULL,
    UNIQUE (task_id, revision_no)
) STRICT;

CREATE TABLE task_coverage (
    task_id             TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
    touched_areas_json  TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(touched_areas_json)),
    open_questions_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(open_questions_json)),
    last_analysis_id    TEXT REFERENCES analyses(id) ON DELETE SET NULL,
    updated_at          TEXT NOT NULL
) STRICT;

CREATE TABLE policy_bindings (
    id                        TEXT PRIMARY KEY,
    task_id                   TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    policy_id                 TEXT NOT NULL,
    policy_version            TEXT NOT NULL,
    config_json               TEXT NOT NULL CHECK (json_valid(config_json)),
    config_hash               TEXT NOT NULL CHECK (length(config_hash) = 64),
    bound_at                  TEXT NOT NULL,
    superseded_at             TEXT,
    bound_by_event_id         TEXT,
    confirmation_challenge_id TEXT
) STRICT;

CREATE UNIQUE INDEX ux_policy_bindings_current
    ON policy_bindings(task_id) WHERE superseded_at IS NULL;

-- ---------------------------------------------------------------------------
-- Candidate sets / candidates / questions
-- ---------------------------------------------------------------------------

CREATE TABLE candidate_sets (
    id                 TEXT PRIMARY KEY,
    task_id            TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    trigger_answer_id  TEXT REFERENCES answers(id) ON DELETE SET NULL,
    source_analysis_id TEXT REFERENCES analyses(id) ON DELETE SET NULL,
    generation_mode    TEXT NOT NULL CHECK (generation_mode IN ('initial', 'brainstorm', 'deliberation')),
    status             TEXT NOT NULL CHECK (status IN ('PROPOSED', 'PARTIALLY_SELECTED', 'SELECTED', 'DEFERRED', 'DISMISSED', 'EXPIRED')),
    created_at         TEXT NOT NULL,
    resolved_at        TEXT,
    expires_at         TEXT
) STRICT;

CREATE INDEX ix_candidate_sets_task ON candidate_sets(task_id, status, created_at);

CREATE TABLE question_candidates (
    id                   TEXT PRIMARY KEY,
    candidate_set_id     TEXT NOT NULL REFERENCES candidate_sets(id) ON DELETE CASCADE,
    task_id              TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    text                 TEXT NOT NULL,
    angle_tag            TEXT NOT NULL,
    why_purpose          TEXT NOT NULL,
    why_wanted_info      TEXT NOT NULL,
    why_helps_with       TEXT NOT NULL,
    options_json         TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(options_json)),
    source_refs_json     TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(source_refs_json)),
    recommended_order    INTEGER,
    status               TEXT NOT NULL CHECK (status IN ('PROPOSED', 'SELECTED', 'DEFERRED', 'DISMISSED', 'EXPIRED')),
    created_question_id  TEXT REFERENCES question_nodes(id) ON DELETE SET NULL,
    created_at           TEXT NOT NULL,
    resolved_at          TEXT
) STRICT;

CREATE INDEX ix_question_candidates_set ON question_candidates(candidate_set_id, status);

CREATE TABLE question_nodes (
    id                  TEXT PRIMARY KEY,
    task_id             TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    parent_question_id  TEXT REFERENCES question_nodes(id) ON DELETE SET NULL,
    candidate_set_id    TEXT REFERENCES candidate_sets(id) ON DELETE SET NULL,
    source_candidate_id TEXT REFERENCES question_candidates(id) ON DELETE SET NULL,
    generation_mode     TEXT NOT NULL CHECK (generation_mode IN ('initial', 'brainstorm', 'deliberation')),
    queue_position      INTEGER,
    text                TEXT NOT NULL,
    why_purpose         TEXT NOT NULL,
    why_wanted_info     TEXT NOT NULL,
    why_helps_with      TEXT NOT NULL,
    options_json        TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(options_json)),
    status              TEXT NOT NULL CHECK (status IN ('QUEUED', 'ACTIVE', 'ANSWERED', 'CLOSED')),
    latest_answer_id    TEXT REFERENCES answers(id) ON DELETE SET NULL,
    created_at          TEXT NOT NULL,
    activated_at        TEXT,
    answered_at         TEXT,
    closed_at           TEXT
) STRICT;

CREATE UNIQUE INDEX ux_question_one_active_per_task
    ON question_nodes(task_id) WHERE status = 'ACTIVE';
CREATE INDEX ix_question_nodes_task ON question_nodes(task_id, status);

-- ---------------------------------------------------------------------------
-- Answers / revisions / analyses / runtime
-- ---------------------------------------------------------------------------

CREATE TABLE answers (
    id                    TEXT PRIMARY KEY,
    task_id               TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    question_id           TEXT NOT NULL REFERENCES question_nodes(id),
    exit_kind             TEXT NOT NULL CHECK (exit_kind IN ('CHOICE', 'FREE', 'UNSURE', 'DONT_UNDERSTAND', 'SKIP')),
    raw_text              TEXT NOT NULL DEFAULT '',
    selected_option_index INTEGER,
    structured_json       TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(structured_json)),
    content_quality       TEXT NOT NULL CHECK (content_quality IN ('SUBSTANTIVE', 'EMPTY', 'PUNCTUATION_ONLY')),
    channel               TEXT NOT NULL CHECK (channel IN ('mcp', 'panel')),
    actor_type            TEXT NOT NULL CHECK (actor_type IN ('HOST_AGENT', 'PANEL_USER', 'CLI_USER')),
    origin_type           TEXT NOT NULL CHECK (origin_type IN ('PANEL_USER', 'HOST_REPORTED_USER_INPUT')),
    actor_id              TEXT,
    analysis_status       TEXT NOT NULL CHECK (analysis_status IN ('ANALYSIS_PENDING', 'ANALYSIS_COMMITTED', 'ANALYSIS_FAILED')),
    latest_analysis_id    TEXT REFERENCES analyses(id) ON DELETE SET NULL,
    latest_revision_id    TEXT REFERENCES answer_revisions(id) ON DELETE SET NULL,
    supersedes_answer_id  TEXT REFERENCES answers(id) ON DELETE SET NULL,
    answered_at           TEXT NOT NULL,
    created_at            TEXT NOT NULL
) STRICT;

CREATE INDEX ix_answers_question ON answers(question_id, answered_at);
CREATE INDEX ix_answers_task ON answers(task_id, answered_at);

CREATE TABLE answer_revisions (
    id               TEXT PRIMARY KEY,
    answer_id        TEXT NOT NULL REFERENCES answers(id) ON DELETE CASCADE,
    revision_no      INTEGER NOT NULL CHECK (revision_no >= 1),
    prev_revision_id TEXT REFERENCES answer_revisions(id),
    raw_text         TEXT NOT NULL,
    exit_kind        TEXT NOT NULL CHECK (exit_kind IN ('CHOICE', 'FREE', 'UNSURE', 'DONT_UNDERSTAND', 'SKIP')),
    structured_json  TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(structured_json)),
    change_reason    TEXT,
    channel          TEXT NOT NULL CHECK (channel IN ('mcp', 'panel')),
    actor_type       TEXT NOT NULL,
    actor_id         TEXT,
    created_at       TEXT NOT NULL,
    UNIQUE (answer_id, revision_no)
) STRICT;

CREATE TABLE analyses (
    id                     TEXT PRIMARY KEY,
    task_id                TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    answer_id              TEXT NOT NULL UNIQUE REFERENCES answers(id) ON DELETE CASCADE,
    status                 TEXT NOT NULL CHECK (status IN ('PENDING', 'COMMITTED', 'FAILED')),
    based_on_task_revision INTEGER NOT NULL CHECK (based_on_task_revision >= 0),
    attempt_count          INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
    last_error_json        TEXT CHECK (last_error_json IS NULL OR json_valid(last_error_json)),
    delta_schema_version   TEXT,
    delta_json             TEXT CHECK (delta_json IS NULL OR json_valid(delta_json)),
    feedback_json          TEXT CHECK (feedback_json IS NULL OR json_valid(feedback_json)),
    coverage_json          TEXT CHECK (coverage_json IS NULL OR json_valid(coverage_json)),
    runtime_record_id      TEXT REFERENCES runtime_records(id) ON DELETE SET NULL,
    candidate_set_id       TEXT REFERENCES candidate_sets(id) ON DELETE SET NULL,
    committed_at           TEXT,
    created_at             TEXT NOT NULL
) STRICT;

CREATE INDEX ix_analyses_task ON analyses(task_id, status);

CREATE TABLE analysis_attempts (
    id              TEXT PRIMARY KEY,
    analysis_id     TEXT NOT NULL REFERENCES analyses(id) ON DELETE CASCADE,
    attempt_no      INTEGER NOT NULL CHECK (attempt_no >= 1),
    outcome         TEXT NOT NULL CHECK (outcome IN ('REJECTED', 'COMMITTED')),
    error_code      TEXT,
    error_path      TEXT,
    error_message   TEXT,
    idempotency_key TEXT,
    received_at     TEXT NOT NULL,
    UNIQUE (analysis_id, attempt_no)
) STRICT;

CREATE TABLE runtime_records (
    id                  TEXT PRIMARY KEY,
    task_id             TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    analysis_id         TEXT REFERENCES analyses(id) ON DELETE SET NULL,
    runtime_type        TEXT NOT NULL CHECK (runtime_type IN ('host', 'managed')),
    host_name           TEXT,
    host_version        TEXT,
    model_provider      TEXT,
    model_id            TEXT,
    policy_id           TEXT,
    policy_version      TEXT,
    config_hash         TEXT,
    askme_version       TEXT NOT NULL,
    schema_version      TEXT NOT NULL,
    tool_call_refs_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(tool_call_refs_json)),
    created_at          TEXT NOT NULL
) STRICT;

-- ---------------------------------------------------------------------------
-- Info nodes / references / relations
-- ---------------------------------------------------------------------------

CREATE TABLE info_nodes (
    id                   TEXT PRIMARY KEY,
    workspace_id         TEXT NOT NULL REFERENCES workspaces(id),
    origin_task_id       TEXT REFERENCES tasks(id) ON DELETE SET NULL,
    scope                TEXT NOT NULL CHECK (scope IN ('TASK_LOCAL', 'WORKSPACE_REUSABLE')),
    kind                 TEXT NOT NULL CHECK (kind IN (
        'FACT_CLAIM', 'BELIEF', 'VALUE', 'PREFERENCE', 'CONSTRAINT',
        'CAPABILITY', 'ASSUMPTION', 'PREDICTION', 'UNKNOWN',
        'IDENTITY_STABLE', 'DERIVED_SUMMARY'
    )),
    sensitivity          TEXT NOT NULL CHECK (sensitivity IN ('NORMAL', 'SENSITIVE', 'HIGHLY_SENSITIVE')),
    current_version_id   TEXT REFERENCES info_node_versions(id),
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL,
    promoted_at          TEXT,
    promoted_by_event_id TEXT,
    archived_at          TEXT,
    deleted_at           TEXT
) STRICT;

CREATE INDEX ix_info_nodes_workspace ON info_nodes(workspace_id, scope, updated_at);

CREATE TABLE info_node_versions (
    id                     TEXT PRIMARY KEY,
    info_node_id           TEXT NOT NULL REFERENCES info_nodes(id) ON DELETE CASCADE,
    version_no             INTEGER NOT NULL CHECK (version_no >= 1),
    content                TEXT NOT NULL,
    verification           TEXT NOT NULL CHECK (verification IN ('VERIFIED', 'SUPPORTED', 'DISPUTED', 'REFUTED', 'UNVERIFIED', 'NOT_APPLICABLE')),
    volatility             TEXT NOT NULL CHECK (volatility IN ('STABLE', 'SEASONAL', 'EPHEMERAL', 'UNKNOWN')),
    applicable_scope       TEXT,
    origin_type            TEXT NOT NULL CHECK (origin_type IN ('PANEL_USER', 'HOST_REPORTED_USER_INPUT', 'HOST_REPORTED_CONSENT', 'AGENT_INFERENCE', 'TOOL_EVIDENCE')),
    content_form           TEXT NOT NULL CHECK (content_form IN ('VERBATIM_QUOTE', 'STRUCTURED_SUMMARY', 'INFERENCE', 'EXTERNAL_EXCERPT')),
    source_refs_json       TEXT NOT NULL CHECK (json_valid(source_refs_json)),
    created_by_analysis_id TEXT REFERENCES analyses(id) ON DELETE SET NULL,
    created_by_event_id    TEXT,
    created_at             TEXT NOT NULL,
    UNIQUE (info_node_id, version_no)
) STRICT;

CREATE TABLE task_info_references (
    id                     TEXT PRIMARY KEY,
    task_id                TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    info_node_id           TEXT NOT NULL REFERENCES info_nodes(id),
    info_node_version_id   TEXT NOT NULL REFERENCES info_node_versions(id),
    activation_state       TEXT NOT NULL CHECK (activation_state IN ('PENDING_CONFIRMATION', 'ACTIVE', 'DISABLED')),
    activation_reason      TEXT NOT NULL CHECK (activation_reason IN ('AUTO_POLICY', 'PANEL_CONFIRMED', 'HOST_REPORTED_CONSENT', 'ANALYSIS_REVISION', 'IMPORTED')),
    context_visible        INTEGER NOT NULL DEFAULT 1 CHECK (context_visible IN (0, 1)),
    created_by_analysis_id TEXT REFERENCES analyses(id) ON DELETE SET NULL,
    created_at             TEXT NOT NULL,
    updated_at             TEXT NOT NULL,
    UNIQUE (task_id, info_node_id)
) STRICT;

CREATE INDEX ix_task_info_refs_node ON task_info_references(info_node_id);

CREATE TABLE info_relations (
    id                 TEXT PRIMARY KEY,
    workspace_id       TEXT NOT NULL REFERENCES workspaces(id),
    task_id            TEXT REFERENCES tasks(id) ON DELETE CASCADE,
    from_type          TEXT NOT NULL CHECK (from_type IN ('INFO_NODE_VERSION', 'ANSWER', 'EVIDENCE')),
    from_id            TEXT NOT NULL,
    to_type            TEXT NOT NULL CHECK (to_type IN ('INFO_NODE_VERSION', 'ANSWER', 'EVIDENCE')),
    to_id              TEXT NOT NULL,
    relation           TEXT NOT NULL CHECK (relation IN ('SUPPORTS', 'REFUTES', 'SUPPLEMENTS', 'DEPENDS_ON', 'CONFLICTS_WITH', 'DERIVED_FROM')),
    support_level      TEXT CHECK (support_level IS NULL OR support_level IN ('KEY', 'IMPORTANT', 'AUXILIARY')),
    rationale          TEXT,
    source_analysis_id TEXT REFERENCES analyses(id) ON DELETE SET NULL,
    created_at         TEXT NOT NULL,
    created_by_event_id TEXT
) STRICT;

CREATE INDEX ix_info_relations_task ON info_relations(task_id);

-- ---------------------------------------------------------------------------
-- Conflicts / premise checks
-- ---------------------------------------------------------------------------

CREATE TABLE conflicts (
    id                     TEXT PRIMARY KEY,
    workspace_id           TEXT NOT NULL REFERENCES workspaces(id),
    task_id                TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    status                 TEXT NOT NULL CHECK (status IN ('OPEN', 'EXPLAINED_UNRESOLVED', 'RESOLVED', 'DISMISSED')),
    conflict_kind          TEXT NOT NULL CHECK (conflict_kind IN ('LOGICAL_INCONSISTENCY', 'SCOPE_MISMATCH', 'TEMPORAL_CHANGE', 'VAGUE_EXPRESSION', 'VALUE_TENSION')),
    description            TEXT NOT NULL,
    conditions             TEXT NOT NULL,
    node_refs_json         TEXT NOT NULL CHECK (json_valid(node_refs_json)),
    source_refs_json       TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(source_refs_json)),
    resolution_kind        TEXT CHECK (resolution_kind IS NULL OR resolution_kind IN ('DIFFERENT_CONTEXT', 'TEMPORAL_CHANGE', 'PREFERENCE_CHANGE', 'EXPRESSION_IMPRECISE', 'NOT_A_CONFLICT', 'OTHER')),
    resolution_note        TEXT,
    created_by_analysis_id TEXT REFERENCES analyses(id) ON DELETE SET NULL,
    created_at             TEXT NOT NULL,
    resolved_at            TEXT,
    resolved_by_actor_type TEXT
) STRICT;

CREATE INDEX ix_conflicts_task ON conflicts(task_id, status);

CREATE TABLE premise_checks (
    id               TEXT PRIMARY KEY,
    task_id          TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    analysis_id      TEXT NOT NULL REFERENCES analyses(id) ON DELETE CASCADE,
    answer_id        TEXT NOT NULL REFERENCES answers(id) ON DELETE CASCADE,
    claim_text       TEXT NOT NULL,
    status           TEXT NOT NULL CHECK (status IN ('SUPPORTED_BY_EVIDENCE', 'REFUTED_BY_EVIDENCE', 'DISPUTED_OR_CONDITIONAL', 'INSUFFICIENT_INFO', 'USER_ASSUMPTION_NOT_FACT')),
    explanation      TEXT,
    source_refs_json TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(source_refs_json)),
    created_at       TEXT NOT NULL
) STRICT;

-- ---------------------------------------------------------------------------
-- Confirmation challenges / exports
-- ---------------------------------------------------------------------------

CREATE TABLE confirmation_challenges (
    id                     TEXT PRIMARY KEY,
    workspace_id           TEXT NOT NULL REFERENCES workspaces(id),
    task_id                TEXT REFERENCES tasks(id) ON DELETE CASCADE,
    purpose                TEXT NOT NULL CHECK (purpose IN (
        'PROMOTE_INFO_NODE', 'SWITCH_POLICY', 'HARD_DELETE_TASK', 'HARD_DELETE_INFO_NODE',
        'HARD_DELETE_ANSWER', 'CONFIRM_CONVERGENCE', 'ENABLE_INFO_REFERENCE', 'EXPORT_RAW_QUOTES'
    )),
    target_type            TEXT NOT NULL,
    target_id              TEXT NOT NULL,
    operation_fingerprint  TEXT NOT NULL CHECK (length(operation_fingerprint) = 64),
    required_scope         TEXT NOT NULL DEFAULT 'panel_user' CHECK (required_scope IN ('panel_user')),
    status                 TEXT NOT NULL CHECK (status IN ('PENDING', 'APPROVED', 'REJECTED', 'EXPIRED')),
    nonce_hash             TEXT NOT NULL,
    created_by_actor_type  TEXT NOT NULL,
    created_at             TEXT NOT NULL,
    expires_at             TEXT NOT NULL,
    resolved_at            TEXT,
    resolved_by_session_id TEXT,
    used_at                TEXT,
    used_by_actor_type     TEXT,
    CHECK (used_at IS NULL OR status = 'APPROVED')
) STRICT;

CREATE INDEX ix_confirmation_challenges_task ON confirmation_challenges(task_id, purpose, status);

CREATE TABLE export_artifacts (
    id                    TEXT PRIMARY KEY,
    task_id               TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    format                TEXT NOT NULL CHECK (format IN ('markdown', 'json', 'html')),
    preset                TEXT NOT NULL CHECK (preset IN ('conclusion', 'full', 'traceable')),
    scope_json            TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(scope_json)),
    include_raw_quotes    INTEGER NOT NULL CHECK (include_raw_quotes IN (0, 1)),
    task_revision         INTEGER NOT NULL CHECK (task_revision >= 1),
    event_seq_start       INTEGER,
    event_seq_end         INTEGER,
    file_name             TEXT NOT NULL,
    rel_path              TEXT NOT NULL,
    size_bytes            INTEGER NOT NULL CHECK (size_bytes >= 0),
    sha256                TEXT NOT NULL CHECK (length(sha256) = 64),
    created_at            TEXT NOT NULL,
    created_by_actor_type TEXT NOT NULL,
    created_by_actor_id   TEXT
) STRICT;

-- ---------------------------------------------------------------------------
-- Event history / checkpoints / idempotency / auth
-- ---------------------------------------------------------------------------

CREATE TABLE events (
    id                 TEXT PRIMARY KEY,
    workspace_id       TEXT NOT NULL,
    task_id            TEXT,
    task_seq           INTEGER,
    event_type         TEXT NOT NULL,
    schema_version     INTEGER NOT NULL DEFAULT 1 CHECK (schema_version >= 1),
    aggregate_revision INTEGER NOT NULL CHECK (aggregate_revision >= 0),
    occurred_at        TEXT NOT NULL,
    actor_type         TEXT NOT NULL CHECK (actor_type IN ('PANEL_USER', 'CLI_USER', 'HOST_AGENT', 'TOOL_ADAPTER', 'SYSTEM')),
    actor_id           TEXT,
    source_channel     TEXT NOT NULL CHECK (source_channel IN ('panel', 'cli', 'mcp', 'tool_adapter', 'system')),
    source_ref         TEXT,
    correlation_id     TEXT,
    causation_id       TEXT,
    payload_json       TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    CHECK ((task_id IS NULL AND task_seq IS NULL) OR (task_id IS NOT NULL AND task_seq IS NOT NULL))
) STRICT;

CREATE UNIQUE INDEX ux_events_task_seq ON events(task_id, task_seq) WHERE task_id IS NOT NULL;
CREATE INDEX ix_events_workspace_time ON events(workspace_id, occurred_at);
CREATE INDEX ix_events_task_time ON events(task_id, occurred_at);

CREATE TRIGGER trg_events_no_update
BEFORE UPDATE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are append-only');
END;

CREATE TRIGGER trg_events_no_delete
BEFORE DELETE ON events
BEGIN
    SELECT RAISE(ABORT, 'events are append-only');
END;

CREATE TABLE checkpoints (
    id                TEXT PRIMARY KEY,
    task_id           TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    checkpoint_seq    INTEGER NOT NULL CHECK (checkpoint_seq >= 1),
    task_revision     INTEGER NOT NULL CHECK (task_revision >= 1),
    event_seq         INTEGER NOT NULL CHECK (event_seq >= 0),
    state_json        TEXT NOT NULL CHECK (json_valid(state_json)),
    state_hash        TEXT NOT NULL CHECK (length(state_hash) = 64),
    trigger           TEXT NOT NULL CHECK (trigger IN ('ANALYSIS_COMMITTED', 'MANUAL', 'PERIODIC')),
    runtime_record_id TEXT REFERENCES runtime_records(id) ON DELETE SET NULL,
    policy_binding_id TEXT REFERENCES policy_bindings(id) ON DELETE SET NULL,
    created_at        TEXT NOT NULL,
    UNIQUE (task_id, checkpoint_seq)
) STRICT;

CREATE TABLE idempotency_records (
    idempotency_key     TEXT NOT NULL,
    tool_name           TEXT NOT NULL,
    workspace_id        TEXT,
    task_id             TEXT,
    request_fingerprint TEXT NOT NULL CHECK (length(request_fingerprint) = 64),
    response_json       TEXT NOT NULL CHECK (json_valid(response_json)),
    created_at          TEXT NOT NULL,
    PRIMARY KEY (tool_name, idempotency_key)
) STRICT;

CREATE TABLE panel_sessions (
    id               TEXT PRIMARY KEY,
    token_hash       TEXT NOT NULL UNIQUE,
    csrf_token_hash  TEXT NOT NULL,
    label            TEXT,
    created_at       TEXT NOT NULL,
    expires_at       TEXT NOT NULL,
    last_seen_at     TEXT,
    revoked_at       TEXT
) STRICT;

CREATE TABLE pairing_codes (
    id                 TEXT PRIMARY KEY,
    code_hash          TEXT NOT NULL,
    created_at         TEXT NOT NULL,
    expires_at         TEXT NOT NULL,
    used_at            TEXT,
    used_by_session_id TEXT REFERENCES panel_sessions(id)
) STRICT;
