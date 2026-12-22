import shutil

import pytest

from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import (
    list_migrations,
    migration_status,
    run_migrations,
)
from askme.errors import MigrationError
from askme.config import PROJECT_ROOT


def _migrate(db, backups_dir=None):
    return run_migrations(db, PROJECT_ROOT / "migrations", backups_dir=backups_dir)


def test_migrations_expected_tables_and_planned_ignored(tmp_path):
    db = Database(tmp_path / "askme.db")
    applied = _migrate(db, backups_dir=tmp_path / "backups")
    assert applied == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13]
    tables = set(db.table_names())
    assert len(tables) == 47
    assert "schema_migrations" in tables
    assert "meta" not in tables
    for required in ("interview_branches", "branch_coverage", "work_items", "host_bindings", "host_outbox", "result_requests", "question_relations"):
        assert required in tables
    for deferred in (
        "workspace_settings", "evidences", "stage_summaries", "todos",
        "external_calls", "tool_grants", "attachments", "purged_objects",
    ):
        assert deferred not in tables
    # backups created before each migration
    assert list((tmp_path / "backups").glob("pre-migration-0001-*.db"))
    assert list((tmp_path / "backups").glob("pre-migration-0002-*.db"))
    assert list((tmp_path / "backups").glob("pre-migration-0003-*.db"))
    # re-run skips
    assert _migrate(db) == []
    status = migration_status(db, PROJECT_ROOT / "migrations")
    assert status["applied"] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13] and status["pending"] == []
    db.close()


def test_plan_only_top_level_files():
    migrations = list_migrations(PROJECT_ROOT / "migrations")
    assert [v for v, _ in migrations] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13]


def test_migration_checksum_mismatch_rejected(tmp_path):
    mig_dir = tmp_path / "migrations"
    shutil.copytree(PROJECT_ROOT / "migrations", mig_dir)
    db = Database(tmp_path / "askme.db")
    run_migrations(db, mig_dir)
    db.close()
    sql_file = mig_dir / "0001_init.sql"
    sql_file.write_text(sql_file.read_text(encoding="utf-8") + "\n-- tampered\n", encoding="utf-8")
    db2 = Database(tmp_path / "askme.db")
    with pytest.raises(MigrationError):
        run_migrations(db2, mig_dir)
    db2.close()


def test_foreign_key_enforced(tmp_path):
    db = Database(tmp_path / "askme.db")
    _migrate(db)
    with pytest.raises(Exception):
        db.execute(
            "INSERT INTO tasks(id, workspace_id, head_question, status, revision, last_event_seq, created_at, updated_at) "
            "VALUES ('task_00000000000000000000000000000000','ws_missing','q','CREATED',1,0,'2026-01-01T00:00:00Z','2026-01-01T00:00:00Z')"
        )
    db.close()
