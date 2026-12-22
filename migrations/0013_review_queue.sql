-- Automatic spaced-review queue (retrieval_spaced learning strategy).
CREATE TABLE review_queue (
    id                   TEXT PRIMARY KEY,
    workspace_id         TEXT NOT NULL REFERENCES workspaces(id),
    task_id              TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    source_question_id   TEXT NOT NULL REFERENCES question_nodes(id) ON DELETE CASCADE,
    review_question_id   TEXT REFERENCES question_nodes(id) ON DELETE SET NULL,
    due_at               TEXT NOT NULL,
    status               TEXT NOT NULL CHECK (status IN ('PENDING','ENQUEUED','DONE','CANCELLED')),
    created_at           TEXT NOT NULL,
    enqueued_at          TEXT,
    done_at              TEXT,
    UNIQUE (task_id, source_question_id, due_at)
) STRICT;

CREATE INDEX ix_review_queue_task ON review_queue(task_id, status, due_at);
