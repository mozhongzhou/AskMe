-- Question-to-question semantic relations (short fixed labels for canvas display;
-- rationale kept for hover/detail only). One relation per unordered question pair.
CREATE TABLE question_relations (
    id                 TEXT PRIMARY KEY,
    workspace_id       TEXT NOT NULL REFERENCES workspaces(id),
    task_id            TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    from_question_id   TEXT NOT NULL REFERENCES question_nodes(id) ON DELETE CASCADE,
    to_question_id     TEXT NOT NULL REFERENCES question_nodes(id) ON DELETE CASCADE,
    relation           TEXT NOT NULL CHECK (relation IN ('REFINES','DEPENDS_ON','CONTRADICTS','PARALLEL','DUPLICATES')),
    short_label        TEXT NOT NULL CHECK (length(short_label) <= 6),
    rationale          TEXT CHECK (rationale IS NULL OR length(rationale) <= 120),
    source_analysis_id TEXT REFERENCES analyses(id) ON DELETE SET NULL,
    created_at         TEXT NOT NULL,
    UNIQUE (task_id, from_question_id, to_question_id)
) STRICT;

CREATE INDEX ix_question_relations_task ON question_relations(task_id);
