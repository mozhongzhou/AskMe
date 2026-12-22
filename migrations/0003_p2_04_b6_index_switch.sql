-- AskMe 2.0 / P2-04 B6: switch ACTIVE-question uniqueness from Task to Branch.
-- Also (B8 prerequisite) add CANCELLED terminal status to analyses by rebuilding
-- the table with deferred foreign-key checks inside the migration transaction.

PRAGMA defer_foreign_keys = ON;

DROP INDEX IF EXISTS ux_question_one_active_per_task;

CREATE UNIQUE INDEX IF NOT EXISTS ux_question_one_active_per_branch
    ON question_nodes(branch_id)
    WHERE status = 'ACTIVE' AND branch_id IS NOT NULL;

-- Rebuild analyses with CANCELLED status + cancelled_at audit column.
CREATE TABLE analyses_new (
    id                     TEXT PRIMARY KEY,
    task_id                TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    answer_id              TEXT NOT NULL UNIQUE REFERENCES answers(id) ON DELETE CASCADE,
    status                 TEXT NOT NULL CHECK (status IN ('PENDING', 'COMMITTED', 'FAILED', 'CANCELLED')),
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
    created_at             TEXT NOT NULL,
    branch_id              TEXT REFERENCES interview_branches(id) ON DELETE SET NULL,
    based_on_branch_revision INTEGER,
    based_on_question_revision INTEGER,
    work_item_id           TEXT REFERENCES work_items(id) ON DELETE SET NULL,
    cancelled_at           TEXT
) STRICT;

INSERT INTO analyses_new (
    id, task_id, answer_id, status, based_on_task_revision, attempt_count,
    last_error_json, delta_schema_version, delta_json, feedback_json, coverage_json,
    runtime_record_id, candidate_set_id, committed_at, created_at,
    branch_id, based_on_branch_revision, based_on_question_revision, work_item_id, cancelled_at
)
SELECT
    id, task_id, answer_id, status, based_on_task_revision, attempt_count,
    last_error_json, delta_schema_version, delta_json, feedback_json, coverage_json,
    runtime_record_id, candidate_set_id, committed_at, created_at,
    branch_id, based_on_branch_revision, based_on_question_revision, work_item_id, NULL
FROM analyses;

DROP TABLE analyses;
ALTER TABLE analyses_new RENAME TO analyses;
CREATE INDEX IF NOT EXISTS ix_analyses_task ON analyses(task_id, status);
