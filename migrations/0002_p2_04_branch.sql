-- AskMe P2-04 B3 — Branch phase 1 add-only migration + legacy backfill
-- Scope: add new tables/columns and backfill legacy Task -> Branch.
-- Not in scope: deleting ux_question_one_active_per_task, branch-level ACTIVE uniqueness,
--             enabling multi-ACTIVE, or rewriting old read/write paths.

-- ---------------------------------------------------------------------------
-- New branch foundation
-- ---------------------------------------------------------------------------

CREATE TABLE interview_branches (
    id                   TEXT PRIMARY KEY,
    workspace_id         TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    task_id              TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    parent_branch_id     TEXT REFERENCES interview_branches(id) ON DELETE SET NULL,
    origin_kind          TEXT NOT NULL CHECK (origin_kind IN ('TASK_ROOT', 'QUESTION')),
    origin_question_id   TEXT REFERENCES question_nodes(id) ON DELETE SET NULL,
    origin_analysis_id   TEXT REFERENCES analyses(id) ON DELETE SET NULL,
    origin_candidate_id  TEXT REFERENCES question_candidates(id) ON DELETE SET NULL,
    label                TEXT,
    angle_tag            TEXT,
    status               TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN ('OPEN', 'PAUSED', 'CLOSED')),
    revision             INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    created_at           TEXT NOT NULL,
    updated_at           TEXT NOT NULL,
    closed_at            TEXT,
    CHECK (
        (origin_kind = 'TASK_ROOT' AND origin_question_id IS NULL AND origin_analysis_id IS NULL AND parent_branch_id IS NULL)
        OR (origin_kind = 'QUESTION' AND origin_question_id IS NOT NULL)
    )
) STRICT;

CREATE INDEX ix_interview_branches_task ON interview_branches(task_id, status, created_at);
CREATE INDEX ix_interview_branches_parent ON interview_branches(parent_branch_id);

CREATE TABLE branch_coverage (
    branch_id            TEXT PRIMARY KEY REFERENCES interview_branches(id) ON DELETE CASCADE,
    task_id              TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    touched_areas_json   TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(touched_areas_json)),
    open_questions_json  TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(open_questions_json)),
    last_analysis_id     TEXT REFERENCES analyses(id) ON DELETE SET NULL,
    revision             INTEGER NOT NULL DEFAULT 1 CHECK (revision >= 1),
    updated_at           TEXT NOT NULL
) STRICT;

-- ---------------------------------------------------------------------------
-- Host bridge tables (durable contract; runtime behavior arrives in B5)
-- ---------------------------------------------------------------------------

CREATE TABLE host_bindings (
    id                   TEXT PRIMARY KEY,
    workspace_id         TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    task_id              TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    profile_name         TEXT NOT NULL,
    profile_home_hash    TEXT NOT NULL CHECK (length(profile_home_hash) = 64),
    session_key          TEXT NOT NULL,
    session_id           TEXT,
    surface              TEXT NOT NULL CHECK (surface IN ('local', 'desktop', 'tui', 'cli', 'api', 'messaging')),
    role                 TEXT NOT NULL CHECK (role IN ('PRIMARY', 'ANALYST', 'OBSERVER')),
    status               TEXT NOT NULL CHECK (status IN ('ACTIVE', 'STALE', 'REVOKED', 'EXPIRED')),
    binding_epoch        INTEGER NOT NULL DEFAULT 1 CHECK (binding_epoch >= 1),
    created_at           TEXT NOT NULL,
    last_seen_at         TEXT NOT NULL,
    revoked_at           TEXT,
    revoked_reason       TEXT,
    metadata_json        TEXT NOT NULL DEFAULT '{}' CHECK (json_valid(metadata_json))
) STRICT;

CREATE UNIQUE INDEX ux_host_bindings_one_active_primary_per_task
    ON host_bindings(task_id) WHERE role = 'PRIMARY' AND status = 'ACTIVE';
CREATE UNIQUE INDEX ux_host_bindings_one_active_task_per_session
    ON host_bindings(profile_name, session_key) WHERE status = 'ACTIVE';
CREATE INDEX ix_host_bindings_task ON host_bindings(task_id, status);

-- ---------------------------------------------------------------------------
-- Result request / snapshot tables (runtime behavior arrives in B8)
-- ---------------------------------------------------------------------------

CREATE TABLE result_requests (
    id                       TEXT PRIMARY KEY,
    task_id                  TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    requested_by_actor_type  TEXT NOT NULL CHECK (requested_by_actor_type IN ('PANEL_USER', 'HOST_REPORTED_USER_INPUT', 'SYSTEM')),
    requested_by_actor_id    TEXT,
    status                   TEXT NOT NULL CHECK (status IN (
        'WAITING_FOR_ANALYSIS', 'QUEUED', 'CLAIMED', 'GENERATING', 'READY', 'FAILED', 'STALE', 'CANCELLED'
    )),
    base_graph_revision      INTEGER CHECK (base_graph_revision IS NULL OR base_graph_revision >= 0),
    base_graph_hash          TEXT CHECK (base_graph_hash IS NULL OR length(base_graph_hash) = 64),
    base_task_revision       INTEGER CHECK (base_task_revision IS NULL OR base_task_revision >= 0),
    snapshot_id              TEXT,
    base_branch_count        INTEGER CHECK (base_branch_count IS NULL OR base_branch_count >= 0),
    base_question_count      INTEGER CHECK (base_question_count IS NULL OR base_question_count >= 0),
    base_answer_count        INTEGER CHECK (base_answer_count IS NULL OR base_answer_count >= 0),
    base_analysis_count      INTEGER CHECK (base_analysis_count IS NULL OR base_analysis_count >= 0),
    work_item_id             TEXT,
    error_code               TEXT,
    error_message            TEXT,
    barrier_created_at       TEXT NOT NULL,
    barrier_resolved_at      TEXT,
    created_at               TEXT NOT NULL,
    updated_at               TEXT NOT NULL,
    completed_at             TEXT
) STRICT;

CREATE INDEX ix_result_requests_task ON result_requests(task_id, status, created_at);

CREATE TABLE work_items (
    id                      TEXT PRIMARY KEY,
    task_id                 TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    branch_id               TEXT REFERENCES interview_branches(id) ON DELETE SET NULL,
    kind                    TEXT NOT NULL CHECK (kind IN ('ANALYSIS', 'RESULT')),
    answer_id               TEXT REFERENCES answers(id) ON DELETE SET NULL,
    analysis_id             TEXT REFERENCES analyses(id) ON DELETE SET NULL,
    result_request_id       TEXT REFERENCES result_requests(id) ON DELETE SET NULL,
    status                  TEXT NOT NULL DEFAULT 'OPEN' CHECK (status IN (
        'OPEN', 'CLAIMED', 'DELIVERED', 'RETRYABLE', 'COMPLETED', 'NEEDS_ATTENTION', 'CANCELLED'
    )),
    base_task_revision      INTEGER NOT NULL DEFAULT 0 CHECK (base_task_revision >= 0),
    base_graph_revision     INTEGER NOT NULL DEFAULT 0 CHECK (base_graph_revision >= 0),
    base_branch_revision    INTEGER CHECK (base_branch_revision IS NULL OR base_branch_revision >= 0),
    base_question_revision  INTEGER CHECK (base_question_revision IS NULL OR base_question_revision >= 0),
    idempotency_key         TEXT NOT NULL UNIQUE,
    claim_attempt_count     INTEGER NOT NULL DEFAULT 0 CHECK (claim_attempt_count >= 0),
    claim_recovery_count    INTEGER NOT NULL DEFAULT 0 CHECK (claim_recovery_count >= 0),
    max_claim_recoveries    INTEGER NOT NULL DEFAULT 5 CHECK (max_claim_recoveries >= 1),
    delivery_attempt_count  INTEGER NOT NULL DEFAULT 0 CHECK (delivery_attempt_count >= 0),
    delivery_failure_count  INTEGER NOT NULL DEFAULT 0 CHECK (delivery_failure_count >= 0),
    max_delivery_attempts   INTEGER NOT NULL DEFAULT 5 CHECK (max_delivery_attempts >= 1),
    max_delivery_failures   INTEGER NOT NULL DEFAULT 5 CHECK (max_delivery_failures >= 1),
    attention_reason        TEXT CHECK (attention_reason IS NULL OR attention_reason IN (
        'DELIVERY_EXHAUSTED', 'DELIVERY_ATTEMPTS_EXHAUSTED', 'CLAIM_STALLED', 'STALE_RESULT_BASE'
    )),
    claimed_by_binding_id   TEXT REFERENCES host_bindings(id) ON DELETE SET NULL,
    claim_token_hash        TEXT CHECK (claim_token_hash IS NULL OR length(claim_token_hash) = 64),
    claimed_at              TEXT,
    lease_expires_at        TEXT,
    delivered_at            TEXT,
    redelivery_after        TEXT,
    host_started_at         TEXT,
    available_at            TEXT,
    last_error_code         TEXT,
    last_error_message      TEXT,
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL,
    completed_at            TEXT,
    CHECK (
        (kind = 'ANALYSIS' AND answer_id IS NOT NULL AND analysis_id IS NOT NULL AND result_request_id IS NULL)
        OR (kind = 'RESULT' AND result_request_id IS NOT NULL AND answer_id IS NULL AND analysis_id IS NULL)
    )
) STRICT;

CREATE UNIQUE INDEX ux_work_items_analysis_answer
    ON work_items(kind, answer_id) WHERE answer_id IS NOT NULL;
CREATE UNIQUE INDEX ux_work_items_analysis_analysis
    ON work_items(kind, analysis_id) WHERE analysis_id IS NOT NULL;
CREATE UNIQUE INDEX ux_work_items_result_request
    ON work_items(kind, result_request_id) WHERE result_request_id IS NOT NULL;
CREATE INDEX ix_work_items_task_status ON work_items(task_id, status, available_at);

CREATE TABLE host_outbox (
    id                      TEXT PRIMARY KEY,
    event_id                TEXT NOT NULL UNIQUE,
    task_id                 TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    branch_id               TEXT REFERENCES interview_branches(id) ON DELETE SET NULL,
    work_item_id            TEXT NOT NULL REFERENCES work_items(id) ON DELETE CASCADE,
    binding_id              TEXT REFERENCES host_bindings(id) ON DELETE SET NULL,
    binding_epoch           INTEGER NOT NULL DEFAULT 1 CHECK (binding_epoch >= 1),
    event_type              TEXT NOT NULL CHECK (event_type IN ('ANALYSIS_REQUESTED', 'RESULT_REQUESTED')),
    payload_json            TEXT NOT NULL CHECK (json_valid(payload_json)),
    status                  TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN (
        'PENDING', 'DELIVERED', 'RETRYABLE', 'NEEDS_ATTENTION', 'COMPLETED', 'CANCELLED'
    )),
    delivery_attempt_count  INTEGER NOT NULL DEFAULT 0 CHECK (delivery_attempt_count >= 0),
    available_at            TEXT NOT NULL,
    delivered_at            TEXT,
    redelivery_after        TEXT,
    acked_at                TEXT,
    completed_at            TEXT,
    last_error_code         TEXT,
    last_error_message      TEXT,
    created_at              TEXT NOT NULL,
    updated_at              TEXT NOT NULL
) STRICT;

CREATE INDEX ix_host_outbox_status ON host_outbox(status, available_at);
CREATE INDEX ix_host_outbox_task ON host_outbox(task_id, work_item_id);
CREATE UNIQUE INDEX ux_host_outbox_event_binding_epoch
    ON host_outbox(event_type, work_item_id, binding_epoch);

CREATE TABLE host_delivery_attempts (
    id                            TEXT PRIMARY KEY,
    work_item_id                  TEXT NOT NULL REFERENCES work_items(id) ON DELETE CASCADE,
    binding_id                    TEXT NOT NULL REFERENCES host_bindings(id) ON DELETE RESTRICT,
    binding_epoch                 INTEGER NOT NULL CHECK (binding_epoch >= 1),
    attempted_at                  TEXT NOT NULL,
    result                        TEXT NOT NULL CHECK (result IN ('ACCEPTED', 'REJECTED', 'ERROR')),
    error_code                    TEXT,
    error_message                 TEXT,
    delivery_attempt_count_after  INTEGER CHECK (delivery_attempt_count_after IS NULL OR delivery_attempt_count_after >= 0),
    delivery_failure_count_after  INTEGER CHECK (delivery_failure_count_after IS NULL OR delivery_failure_count_after >= 0),
    host_started_at               TEXT
) STRICT;

CREATE INDEX ix_host_delivery_attempts_work_item ON host_delivery_attempts(work_item_id, attempted_at);

CREATE TRIGGER trg_host_outbox_prevent_delete_active_work_item
BEFORE DELETE ON host_outbox
WHEN EXISTS (
    SELECT 1 FROM work_items w
    WHERE w.id = OLD.work_item_id
      AND w.status NOT IN ('COMPLETED', 'CANCELLED')
)
BEGIN
    SELECT RAISE(ABORT, 'HOST_OUTBOX_ACTIVE_WORK_ITEM');
END;

-- ---------------------------------------------------------------------------
-- Result barrier / immutable snapshot / artifacts
-- ---------------------------------------------------------------------------

CREATE TABLE result_request_barriers (
    result_request_id  TEXT NOT NULL REFERENCES result_requests(id) ON DELETE CASCADE,
    analysis_id        TEXT NOT NULL REFERENCES analyses(id) ON DELETE CASCADE,
    resolved_at        TEXT,
    resolution         TEXT CHECK (resolution IS NULL OR resolution IN ('COMMITTED', 'CANCELLED')),
    PRIMARY KEY (result_request_id, analysis_id)
) STRICT;

CREATE TABLE result_snapshots (
    snapshot_id        TEXT PRIMARY KEY,
    task_id            TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    result_request_id  TEXT NOT NULL UNIQUE REFERENCES result_requests(id) ON DELETE CASCADE,
    graph_revision     INTEGER NOT NULL CHECK (graph_revision >= 0),
    graph_hash         TEXT NOT NULL CHECK (length(graph_hash) = 64),
    payload_json       TEXT NOT NULL CHECK (json_valid(payload_json)),
    created_at         TEXT NOT NULL
) STRICT;

CREATE TABLE result_artifacts (
    id                     TEXT PRIMARY KEY,
    task_id                TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    result_request_id      TEXT NOT NULL REFERENCES result_requests(id) ON DELETE CASCADE,
    snapshot_id            TEXT NOT NULL REFERENCES result_snapshots(snapshot_id) ON DELETE CASCADE,
    version_no             INTEGER NOT NULL CHECK (version_no >= 1),
    status                 TEXT NOT NULL CHECK (status IN ('GENERATING', 'READY', 'FAILED', 'SUPERSEDED')),
    graph_revision         INTEGER NOT NULL CHECK (graph_revision >= 0),
    graph_hash             TEXT NOT NULL CHECK (length(graph_hash) = 64),
    task_revision          INTEGER NOT NULL CHECK (task_revision >= 0),
    content_json           TEXT NOT NULL CHECK (json_valid(content_json)),
    content_markdown       TEXT,
    source_refs_json       TEXT NOT NULL DEFAULT '[]' CHECK (json_valid(source_refs_json)),
    created_by_analysis_id TEXT REFERENCES analyses(id) ON DELETE SET NULL,
    created_at             TEXT NOT NULL,
    superseded_at          TEXT,
    UNIQUE (task_id, version_no)
) STRICT;

CREATE TABLE result_claims (
    id                      TEXT PRIMARY KEY,
    result_artifact_id      TEXT NOT NULL REFERENCES result_artifacts(id) ON DELETE CASCADE,
    result_request_id       TEXT NOT NULL REFERENCES result_requests(id) ON DELETE CASCADE,
    snapshot_id             TEXT NOT NULL REFERENCES result_snapshots(snapshot_id) ON DELETE CASCADE,
    section                 TEXT NOT NULL CHECK (section IN (
        'TASK_RESTATEMENT', 'EVIDENCE_SUPPORTED', 'USER_PREFERENCES',
        'USER_CONSTRAINTS', 'ASSUMPTIONS', 'OPEN_QUESTIONS',
        'CONFLICTS_AND_CONDITIONS', 'RECOMMENDATIONS', 'NEXT_STEPS',
        'SOURCES_AND_VERSIONS'
    )),
    claim_text              TEXT NOT NULL,
    claim_kind              TEXT NOT NULL CHECK (claim_kind IN (
        'EVIDENCE', 'PREFERENCE', 'ASSUMPTION', 'OPEN_QUESTION', 'RECOMMENDATION'
    )),
    source_refs_json        TEXT NOT NULL CHECK (json_valid(source_refs_json)),
    confidence_label        TEXT,
    verification_label      TEXT,
    created_at              TEXT NOT NULL
) STRICT;

CREATE INDEX ix_result_claims_artifact ON result_claims(result_artifact_id, section);

CREATE TABLE panel_launch_tickets (
    id                        TEXT PRIMARY KEY,
    task_id                   TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    ticket_hash               TEXT NOT NULL CHECK (length(ticket_hash) = 64),
    purpose                   TEXT NOT NULL DEFAULT 'OPEN_TASK' CHECK (purpose IN ('OPEN_TASK')),
    expires_at                TEXT NOT NULL,
    used_at                   TEXT,
    used_by_panel_session_id  TEXT REFERENCES panel_sessions(id) ON DELETE SET NULL,
    created_at                TEXT NOT NULL
) STRICT;

CREATE INDEX ix_panel_launch_tickets_task ON panel_launch_tickets(task_id, expires_at);

-- ---------------------------------------------------------------------------
-- Additive columns on existing tables (all old columns stay intact)
-- ---------------------------------------------------------------------------

ALTER TABLE tasks ADD COLUMN graph_revision INTEGER NOT NULL DEFAULT 1;
ALTER TABLE tasks ADD COLUMN compat_mode TEXT NOT NULL DEFAULT 'NORMAL' CHECK (compat_mode IN ('NORMAL', 'LEGACY_READ_ONLY'));

ALTER TABLE question_nodes ADD COLUMN branch_id TEXT REFERENCES interview_branches(id) ON DELETE SET NULL;
ALTER TABLE question_nodes ADD COLUMN revision INTEGER NOT NULL DEFAULT 1;

ALTER TABLE candidate_sets ADD COLUMN branch_id TEXT REFERENCES interview_branches(id) ON DELETE SET NULL;
ALTER TABLE answers ADD COLUMN branch_id TEXT REFERENCES interview_branches(id) ON DELETE SET NULL;
ALTER TABLE analyses ADD COLUMN branch_id TEXT REFERENCES interview_branches(id) ON DELETE SET NULL;
ALTER TABLE analyses ADD COLUMN based_on_branch_revision INTEGER;
ALTER TABLE analyses ADD COLUMN based_on_question_revision INTEGER;
ALTER TABLE analyses ADD COLUMN work_item_id TEXT REFERENCES work_items(id) ON DELETE SET NULL;

-- ---------------------------------------------------------------------------
-- Backfill: one legacy TASK_ROOT branch per existing Task; attach old objects.
-- TaskRoot is the Task anchor, not a QuestionNode; initial Questions keep NULL parent.
-- ---------------------------------------------------------------------------

INSERT INTO interview_branches (
    id, workspace_id, task_id, parent_branch_id, origin_kind,
    origin_question_id, origin_analysis_id, origin_candidate_id,
    label, angle_tag, status, revision, created_at, updated_at, closed_at
)
SELECT
    'br_' || lower(substr(t.id, 6)), t.workspace_id, t.id, NULL, 'TASK_ROOT',
    NULL, NULL, NULL,
    'Legacy branch', NULL, 'OPEN', 1, t.created_at, t.updated_at, NULL
FROM tasks t;

INSERT INTO branch_coverage (
    branch_id, task_id, touched_areas_json, open_questions_json,
    last_analysis_id, revision, updated_at
)
SELECT
    b.id, tc.task_id, tc.touched_areas_json, tc.open_questions_json,
    tc.last_analysis_id, 1, tc.updated_at
FROM task_coverage tc
JOIN interview_branches b ON b.task_id = tc.task_id AND b.origin_kind = 'TASK_ROOT';

UPDATE question_nodes
SET branch_id = (
    SELECT b.id FROM interview_branches b
    WHERE b.task_id = question_nodes.task_id AND b.origin_kind = 'TASK_ROOT'
)
WHERE branch_id IS NULL;

UPDATE candidate_sets
SET branch_id = (
    SELECT b.id FROM interview_branches b
    WHERE b.task_id = candidate_sets.task_id AND b.origin_kind = 'TASK_ROOT'
)
WHERE branch_id IS NULL;

UPDATE answers
SET branch_id = (
    SELECT b.id FROM interview_branches b
    WHERE b.task_id = answers.task_id AND b.origin_kind = 'TASK_ROOT'
)
WHERE branch_id IS NULL;

UPDATE analyses
SET branch_id = (
    SELECT b.id FROM interview_branches b
    WHERE b.task_id = analyses.task_id AND b.origin_kind = 'TASK_ROOT'
)
WHERE branch_id IS NULL;

-- Initialize graph_revision from the existing Task revision (current semantic version).
UPDATE tasks SET graph_revision = revision;

-- Parent-question backfill only for derived Questions that have a source candidate and
-- a traceable source_analysis -> answer -> question chain within the same Task.
UPDATE question_nodes
SET parent_question_id = (
    SELECT aq.question_id
    FROM question_candidates qc
    JOIN candidate_sets cs ON cs.id = qc.candidate_set_id
    JOIN analyses an ON an.id = cs.source_analysis_id
    JOIN answers aq ON aq.id = an.answer_id
    WHERE qc.id = question_nodes.source_candidate_id
      AND cs.task_id = question_nodes.task_id
      AND an.task_id = question_nodes.task_id
      AND aq.task_id = question_nodes.task_id
      AND aq.question_id <> question_nodes.id
    LIMIT 1
)
WHERE parent_question_id IS NULL
  AND source_candidate_id IS NOT NULL
  AND EXISTS (
    SELECT 1
    FROM question_candidates qc
    JOIN candidate_sets cs ON cs.id = qc.candidate_set_id
    JOIN analyses an ON an.id = cs.source_analysis_id
    JOIN answers aq ON aq.id = an.answer_id
    WHERE qc.id = question_nodes.source_candidate_id
      AND cs.task_id = question_nodes.task_id
      AND an.task_id = question_nodes.task_id
      AND aq.task_id = question_nodes.task_id
      AND aq.question_id <> question_nodes.id
  );
