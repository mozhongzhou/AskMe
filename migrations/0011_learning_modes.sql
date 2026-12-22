-- Per-question learning progress signal produced by the active learning strategy.
CREATE TABLE question_learning_states (
    question_id TEXT PRIMARY KEY REFERENCES question_nodes(id) ON DELETE CASCADE,
    task_id     TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    verdict     TEXT NOT NULL CHECK (verdict IN ('MASTERED','PARTIAL','NOT_YET','UNKNOWN')),
    next_move   TEXT NOT NULL CHECK (next_move IN ('CONTINUE','DEEPER','HINT','REVIEW','RETRY','COMPLETE','NONE')),
    note        TEXT CHECK (note IS NULL OR length(note) <= 120),
    updated_at  TEXT NOT NULL
) STRICT;

CREATE INDEX ix_question_learning_states_task ON question_learning_states(task_id);
