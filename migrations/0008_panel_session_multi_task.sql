-- One Hermes panel session can serve multiple AskMe tasks (panel-wide routing).
DROP INDEX IF EXISTS ux_host_bindings_one_active_task_per_session;
CREATE INDEX IF NOT EXISTS ix_host_bindings_active_session
    ON host_bindings(profile_name, session_key) WHERE status = 'ACTIVE';
