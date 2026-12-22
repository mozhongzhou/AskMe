-- AskMe planned migration 0002 — Phase 2+ tables (NOT applied by Phase 1 migration runner)
-- Apply after 0001_init.sql once the corresponding Phase 2 work packages are approved.
-- Tables deferred from initial migration per ADR-016 / docs/phase-0/SCHEMA_INVENTORY.md:
--   workspace_settings, evidences, stage_summaries, todos, external_calls, tool_grants,
--   attachments, purged_objects
-- `meta` is intentionally not recreated (schema_migrations owns schema version metadata).

PRAGMA foreign_keys = ON;

-- Phase 2: workspace-level product config overrides (Phase 1 precedence: task_settings > config.toml > defaults)
CREATE TABLE workspace_settings (
    workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    key          TEXT NOT NULL,
    value_json   TEXT NOT NULL CHECK (json_valid(value_json)),
    updated_at   TEXT NOT NULL,
    PRIMARY KEY (workspace_id, key)
) STRICT;

-- Phase 2: external tool evidence (Phase 1: external tools disabled; AnalysisDelta.evidence_refs must be empty)
CREATE TABLE evidences (
    id                 TEXT PRIMARY KEY,
    workspace_id       TEXT NOT NULL REFERENCES workspaces(id),
    task_id            TEXT REFERENCES tasks(id) ON DELETE CASCADE,
    tool_call_id       TEXT NOT NULL,
    tool_name          TEXT NOT NULL,
    url                TEXT,
    title              TEXT,
    quote              TEXT,
    retrieved_at       TEXT,
    applies_to         TEXT,
    retrieval_status   TEXT NOT NULL CHECK (retrieval_status IN ('NOT_REQUESTED', 'RETRIEVED', 'FAILED')),
    assessment_status  TEXT NOT NULL CHECK (assessment_status IN ('UNASSESSED', 'SUPPORTED', 'REFUTED', 'DISPUTED', 'INSUFFICIENT')),
    user_review_status TEXT NOT NULL CHECK (user_review_status IN ('NOT_REVIEWED', 'ACCEPTED', 'REJECTED', 'REQUEST_MORE')),
    freshness_status   TEXT NOT NULL CHECK (freshness_status IN ('UNKNOWN', 'CURRENT', 'STALE')),
    metadata_json      TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(metadata_json)),
    created_at         TEXT NOT NULL,
    deleted_at         TEXT
) STRICT;

-- Phase 2: stage summaries / convergence drafts and confirmed stages
CREATE TABLE stage_summaries (
    id           TEXT PRIMARY KEY,
    task_id      TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL CHECK (kind IN ('STAGE_SUMMARY', 'CONVERGENCE_DRAFT', 'CONVERGENCE_FINAL')),
    version_no   INTEGER NOT NULL CHECK (version_no >= 1),
    status       TEXT NOT NULL CHECK (status IN ('DRAFT', 'CONFIRMED', 'SUPERSEDED')),
    content_json TEXT NOT NULL CHECK (json_valid(content_json)),
    created_at   TEXT NOT NULL,
    confirmed_at TEXT,
    UNIQUE (task_id, kind, version_no)
) STRICT;

-- Phase 2: Todo center (idempotent; two-channel resolution; linked to confirmation challenge)
CREATE TABLE todos (
    id                     TEXT PRIMARY KEY,
    workspace_id           TEXT NOT NULL REFERENCES workspaces(id),
    task_id                TEXT REFERENCES tasks(id) ON DELETE CASCADE,
    kind                   TEXT NOT NULL,
    status                 TEXT NOT NULL CHECK (status IN ('PENDING', 'DONE', 'CANCELLED', 'EXPIRED')),
    idempotency_key        TEXT NOT NULL UNIQUE,
    target_type            TEXT NOT NULL,
    target_id              TEXT NOT NULL,
    prompt_summary         TEXT NOT NULL,
    payload_json           TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(payload_json)),
    result_json            TEXT CHECK (result_json IS NULL OR json_valid(result_json)),
    challenge_id           TEXT REFERENCES confirmation_challenges(id) ON DELETE SET NULL,
    created_at             TEXT NOT NULL,
    expires_at             TEXT,
    resolved_at            TEXT,
    resolved_by_actor_type TEXT,
    resolved_by_actor_id   TEXT,
    resolution_channel     TEXT CHECK (resolution_channel IS NULL OR resolution_channel IN ('panel', 'mcp', 'cli', 'system')),
    resolution_code        TEXT
) STRICT;

CREATE INDEX ix_todos_task ON todos(task_id, status);

-- Phase 2: external tool call audit + minimal authorization grants (see ADR-014 ToolAuthorizationPolicy)
CREATE TABLE external_calls (
    id                          TEXT PRIMARY KEY,
    workspace_id                TEXT NOT NULL REFERENCES workspaces(id),
    task_id                     TEXT REFERENCES tasks(id) ON DELETE CASCADE,
    tool_name                   TEXT NOT NULL,
    args_hash                   TEXT NOT NULL,
    args_summary_json           TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(args_summary_json)),
    auth_level                  TEXT NOT NULL CHECK (auth_level IN ('AUTO', 'TASK_GRANT', 'SINGLE_CONFIRM')),
    authorization_challenge_id  TEXT REFERENCES confirmation_challenges(id) ON DELETE SET NULL,
    status                      TEXT NOT NULL CHECK (status IN ('REQUESTED', 'SUCCEEDED', 'FAILED', 'DENIED')),
    result_ref                  TEXT,
    error_code                  TEXT,
    error_message               TEXT,
    requested_at                TEXT NOT NULL,
    completed_at                TEXT
) STRICT;

CREATE TABLE tool_grants (
    id                    TEXT PRIMARY KEY,
    workspace_id          TEXT NOT NULL REFERENCES workspaces(id),
    task_id               TEXT REFERENCES tasks(id) ON DELETE CASCADE,
    tool_name             TEXT NOT NULL,
    effect                TEXT NOT NULL CHECK (effect IN ('ALLOW', 'DENY')),
    scope                 TEXT NOT NULL CHECK (scope IN ('GLOBAL', 'TASK')),
    created_by_actor_type TEXT NOT NULL,
    created_at            TEXT NOT NULL,
    revoked_at            TEXT
) STRICT;

-- Phase 2: attachments (content-addressed)
CREATE TABLE attachments (
    id           TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL REFERENCES workspaces(id),
    task_id      TEXT REFERENCES tasks(id) ON DELETE CASCADE,
    sha256       TEXT NOT NULL CHECK (length(sha256) = 64),
    mime         TEXT,
    size_bytes   INTEGER NOT NULL CHECK (size_bytes >= 0),
    rel_path     TEXT NOT NULL,
    ref_type     TEXT,
    ref_id       TEXT,
    created_at   TEXT NOT NULL,
    deleted_at   TEXT
) STRICT;

-- Phase 2: hard-delete tombstones (no content hashes)
CREATE TABLE purged_objects (
    id           TEXT PRIMARY KEY,
    workspace_id TEXT NOT NULL,
    object_type  TEXT NOT NULL CHECK (object_type IN ('TASK', 'ANSWER', 'INFO_NODE', 'ATTACHMENT', 'EXPORT')),
    object_id    TEXT NOT NULL,
    purged_at    TEXT NOT NULL,
    method       TEXT NOT NULL CHECK (method IN ('HARD_DELETE'))
) STRICT;
