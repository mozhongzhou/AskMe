-- Deterministic per-strategy state and explicit prerequisite DAG for learning modes.
CREATE TABLE task_learning_states (
    task_id     TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
    strategy_id TEXT NOT NULL,
    state_json  TEXT NOT NULL CHECK (json_valid(state_json)),
    updated_at  TEXT NOT NULL
) STRICT;

CREATE TABLE question_prerequisites (
    id                     TEXT PRIMARY KEY,
    workspace_id           TEXT NOT NULL REFERENCES workspaces(id),
    task_id                TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    goal_question_id       TEXT NOT NULL REFERENCES question_nodes(id) ON DELETE CASCADE,
    prerequisite_question_id TEXT NOT NULL REFERENCES question_nodes(id) ON DELETE CASCADE,
    rationale              TEXT,
    source_analysis_id     TEXT REFERENCES analyses(id) ON DELETE SET NULL,
    created_at             TEXT NOT NULL,
    UNIQUE (task_id, goal_question_id, prerequisite_question_id),
    CHECK (goal_question_id <> prerequisite_question_id)
) STRICT;

CREATE INDEX ix_question_prerequisites_task ON question_prerequisites(task_id);
CREATE INDEX ix_question_prerequisites_goal ON question_prerequisites(task_id, goal_question_id);

ALTER TABLE question_learning_states ADD COLUMN strategy_data_json TEXT;
