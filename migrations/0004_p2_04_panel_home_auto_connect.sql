-- P2-04 2.x: Panel home launch (no task required) + automatic Hermes session offer.
-- Auto-connect offers let the launching Hermes session be bound to whichever task
-- the user chooses inside the Panel without typing a matching code.

CREATE TABLE host_auto_connect_offers (
    id                 TEXT PRIMARY KEY,
    profile_name       TEXT NOT NULL,
    profile_home_hash  TEXT NOT NULL CHECK (length(profile_home_hash) = 64),
    session_key        TEXT NOT NULL,
    session_id         TEXT,
    surface            TEXT NOT NULL,
    host_kind          TEXT NOT NULL,
    expires_at         TEXT NOT NULL,
    used_at            TEXT,
    created_at         TEXT NOT NULL
) STRICT;

CREATE INDEX ix_host_auto_connect_offers_active
    ON host_auto_connect_offers(used_at, expires_at);

ALTER TABLE panel_sessions ADD COLUMN launch_host_offer_id TEXT;

-- Rebuild launch tickets: task_id may be NULL (open Panel home), purpose may be
-- OPEN_PANEL, and a ticket can carry the launching host's auto-connect offer.
ALTER TABLE panel_launch_tickets RENAME TO panel_launch_tickets_old;
DROP INDEX IF EXISTS ix_panel_launch_tickets_task;

CREATE TABLE panel_launch_tickets (
    id                        TEXT PRIMARY KEY,
    task_id                   TEXT REFERENCES tasks(id) ON DELETE CASCADE,
    ticket_hash               TEXT NOT NULL CHECK (length(ticket_hash) = 64),
    purpose                   TEXT NOT NULL DEFAULT 'OPEN_PANEL'
                              CHECK (purpose IN ('OPEN_TASK', 'OPEN_PANEL')),
    host_offer_id             TEXT REFERENCES host_auto_connect_offers(id) ON DELETE SET NULL,
    expires_at                TEXT NOT NULL,
    used_at                   TEXT,
    used_by_panel_session_id  TEXT REFERENCES panel_sessions(id) ON DELETE SET NULL,
    created_at                TEXT NOT NULL
) STRICT;

INSERT INTO panel_launch_tickets(
    id, task_id, ticket_hash, purpose, host_offer_id, expires_at, used_at,
    used_by_panel_session_id, created_at
)
SELECT id, task_id, ticket_hash, 'OPEN_TASK', NULL, expires_at, used_at,
       used_by_panel_session_id, created_at
FROM panel_launch_tickets_old;

DROP TABLE panel_launch_tickets_old;

CREATE INDEX ix_panel_launch_tickets_task ON panel_launch_tickets(task_id, expires_at);
CREATE INDEX ix_panel_launch_tickets_hash ON panel_launch_tickets(ticket_hash);
