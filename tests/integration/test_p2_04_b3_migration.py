"""P2-04 B3: Branch phase-1 migration and legacy backfill tests."""
from __future__ import annotations

import shutil
import sqlite3

import pytest

from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import run_migrations
from askme.config import PROJECT_ROOT
from askme.errors import MigrationError

NOW = "2026-12-18T00:00:00Z"
TASK_ID = "task_" + "a" * 32
LEGACY_BRANCH_ID = "br_" + "a" * 32


def _seed_phase1_task(db: Database) -> None:
    db.execute(
        "INSERT INTO workspaces(id,name,revision,created_at,updated_at) VALUES (?,?,?,?,?)",
        ("ws_b3", "B3", 1, NOW, NOW),
    )
    db.execute(
        "INSERT INTO tasks(id,workspace_id,head_question,status,revision,last_event_seq,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        (TASK_ID, "ws_b3", "Legacy task", "ACTIVE", 3, 0, NOW, NOW),
    )
    db.execute(
        "INSERT INTO candidate_sets(id,task_id,generation_mode,status,created_at) VALUES (?,?,?,?,?)",
        ("cs_initial", TASK_ID, "initial", "PROPOSED", NOW),
    )
    db.execute(
        "INSERT INTO question_candidates(id,candidate_set_id,task_id,text,angle_tag,why_purpose,why_wanted_info,why_helps_with,status,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("qc_initial", "cs_initial", TASK_ID, "Initial Q?", "general", "p", "w", "h", "SELECTED", NOW),
    )
    db.execute(
        "INSERT INTO question_nodes(id,task_id,candidate_set_id,source_candidate_id,generation_mode,text,why_purpose,why_wanted_info,why_helps_with,status,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("q_initial", TASK_ID, "cs_initial", "qc_initial", "initial", "Initial Q?", "p", "w", "h", "QUEUED", NOW),
    )
    db.execute(
        "INSERT INTO candidate_sets(id,task_id,generation_mode,status,created_at) VALUES (?,?,?,?,?)",
        ("cs_second", TASK_ID, "brainstorm", "PROPOSED", NOW),
    )
    db.execute(
        "INSERT INTO question_candidates(id,candidate_set_id,task_id,text,angle_tag,why_purpose,why_wanted_info,why_helps_with,status,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("qc_derived", "cs_second", TASK_ID, "Derived Q?", "general", "p", "w", "h", "SELECTED", NOW),
    )
    db.execute(
        "INSERT INTO question_nodes(id,task_id,candidate_set_id,source_candidate_id,generation_mode,text,why_purpose,why_wanted_info,why_helps_with,status,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        ("q_derived", TASK_ID, "cs_second", "qc_derived", "brainstorm", "Derived Q?", "p", "w", "h", "QUEUED", NOW),
    )
    db.execute(
        "INSERT INTO answers(id,task_id,question_id,exit_kind,raw_text,structured_json,content_quality,channel,actor_type,origin_type,analysis_status,answered_at,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("ans_b3", TASK_ID, "q_initial", "FREE", "", "{}", "EMPTY", "mcp", "HOST_AGENT", "HOST_REPORTED_USER_INPUT", "ANALYSIS_COMMITTED", NOW, NOW),
    )
    db.execute(
        "INSERT INTO analyses(id,task_id,answer_id,status,based_on_task_revision,attempt_count,created_at) VALUES (?,?,?,?,?,?,?)",
        ("ana_b3", TASK_ID, "ans_b3", "COMMITTED", 1, 1, NOW),
    )
    # Source analysis -> answer -> question chain for the derived question.
    db.execute("UPDATE candidate_sets SET source_analysis_id=? WHERE id=?", ("ana_b3", "cs_second"))
    db.execute(
        "INSERT INTO task_coverage(task_id,touched_areas_json,open_questions_json,last_analysis_id,updated_at) VALUES (?,?,?,?,?)",
        (TASK_ID, '["area"]', '["open"]', "ana_b3", NOW),
    )


def _apply_0001_only(tmp_path):
    mig_dir = tmp_path / "mig-0001"
    mig_dir.mkdir()
    shutil.copy2(PROJECT_ROOT / "migrations" / "0001_init.sql", mig_dir / "0001_init.sql")
    db = Database(tmp_path / "askme.db")
    assert run_migrations(db, mig_dir) == [1]
    return db


def _run_0002(db, tmp_path):
    mig_dir = tmp_path / "mig-0002"
    if not mig_dir.exists():
        mig_dir.mkdir()
        shutil.copy2(PROJECT_ROOT / "migrations" / "0002_p2_04_branch.sql", mig_dir / "0002_p2_04_branch.sql")
    return run_migrations(db, mig_dir)


def test_b3_upgrade_backfills_legacy_branch_and_parent(tmp_path):
    db = _apply_0001_only(tmp_path)
    _seed_phase1_task(db)
    assert _run_0002(db, tmp_path) == [2]

    branch = db.query_one("SELECT * FROM interview_branches WHERE task_id=?", (TASK_ID,))
    assert branch is not None
    assert branch["id"] == LEGACY_BRANCH_ID
    assert branch["origin_kind"] == "TASK_ROOT"
    assert branch["origin_question_id"] is None
    assert branch["origin_analysis_id"] is None
    assert branch["status"] == "OPEN"
    assert branch["revision"] == 1

    questions = {r["id"]: r for r in db.query("SELECT * FROM question_nodes WHERE task_id=?", (TASK_ID,))}
    assert all(r["branch_id"] == LEGACY_BRANCH_ID for r in questions.values())
    assert questions["q_initial"]["parent_question_id"] is None
    assert questions["q_derived"]["parent_question_id"] == "q_initial"

    for table in ("candidate_sets", "answers", "analyses"):
        rows = db.query(f"SELECT branch_id FROM {table} WHERE task_id=?", (TASK_ID,))
        assert rows and all(r["branch_id"] == LEGACY_BRANCH_ID for r in rows)

    coverage = db.query_one("SELECT * FROM branch_coverage WHERE branch_id=?", (LEGACY_BRANCH_ID,))
    assert coverage is not None and coverage["last_analysis_id"] == "ana_b3"

    task = db.query_one("SELECT * FROM tasks WHERE id=?", (TASK_ID,))
    assert task["graph_revision"] == 3
    assert task["compat_mode"] == "NORMAL"
    assert task["current_question_id"] is None  # old pointer columns remain usable

    # Re-running is a no-op; legacy index is still present at the 0002 stage.
    assert _run_0002(db, tmp_path) == []
    index = db.query_one(
        "SELECT name FROM sqlite_master WHERE type='index' AND name='ux_question_one_active_per_task'"
    )
    assert index is not None
    db.close()


def test_b3_old_index_still_blocks_multiple_active_questions(tmp_path):
    db = _apply_0001_only(tmp_path)
    _seed_phase1_task(db)
    assert _run_0002(db, tmp_path) == [2]
    sql = (
        "INSERT INTO question_nodes(id,task_id,branch_id,generation_mode,text,why_purpose,why_wanted_info,why_helps_with,status,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)"
    )
    db.execute(sql, ("q_active_a", TASK_ID, LEGACY_BRANCH_ID, "initial", "A", "p", "w", "h", "ACTIVE", NOW))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(sql, ("q_active_b", TASK_ID, LEGACY_BRANCH_ID, "initial", "B", "p", "w", "h", "ACTIVE", NOW))
    db.close()


def test_b3_origin_kind_and_binding_constraints(tmp_path):
    db = _apply_0001_only(tmp_path)
    _seed_phase1_task(db)
    assert _run_0002(db, tmp_path) == [2]

    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO interview_branches(id,workspace_id,task_id,origin_kind,origin_question_id,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?)",
            ("br_bad_root", "ws_b3", TASK_ID, "TASK_ROOT", "q_initial", NOW, NOW),
        )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO interview_branches(id,workspace_id,task_id,origin_kind,created_at,updated_at) VALUES (?,?,?,?,?,?)",
            ("br_bad_question", "ws_b3", TASK_ID, "QUESTION", NOW, NOW),
        )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO interview_branches(id,workspace_id,task_id,parent_branch_id,origin_kind,created_at,updated_at) VALUES (?,?,?,?,?,?,?)",
            ("br_bad_root_parent", "ws_b3", TASK_ID, LEGACY_BRANCH_ID, "TASK_ROOT", NOW, NOW),
        )

    binding_sql = (
        "INSERT INTO host_bindings(id,workspace_id,task_id,profile_name,profile_home_hash,session_key,surface,role,status,created_at,last_seen_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)"
    )
    db.execute(binding_sql, ("bind_1", "ws_b3", TASK_ID, "demo", "a" * 64, "key-one", "local", "PRIMARY", "ACTIVE", NOW, NOW))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(binding_sql, ("bind_2", "ws_b3", TASK_ID, "demo", "a" * 64, "key-two", "local", "PRIMARY", "ACTIVE", NOW, NOW))
    db.close()


def test_b3_work_item_shape_and_outbox_delete_guard(tmp_path):
    db = _apply_0001_only(tmp_path)
    _seed_phase1_task(db)
    assert _run_0002(db, tmp_path) == [2]

    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO work_items(id,task_id,branch_id,kind,status,base_task_revision,base_graph_revision,idempotency_key,created_at,updated_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("wi_bad", TASK_ID, LEGACY_BRANCH_ID, "ANALYSIS", "OPEN", 1, 1, "idem_bad", NOW, NOW),
        )

    db.execute(
        "INSERT INTO work_items(id,task_id,branch_id,kind,analysis_id,answer_id,status,base_task_revision,base_graph_revision,idempotency_key,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        ("wi_b3", TASK_ID, LEGACY_BRANCH_ID, "ANALYSIS", "ana_b3", "ans_b3", "OPEN", 3, 3, "idem_wi_b3", NOW, NOW),
    )
    db.execute(
        "INSERT INTO host_outbox(id,event_id,task_id,branch_id,work_item_id,binding_id,binding_epoch,event_type,payload_json,status,available_at,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("outbox_b3", "evt_b3", TASK_ID, LEGACY_BRANCH_ID, "wi_b3", None, 1, "ANALYSIS_REQUESTED", "{}", "PENDING", NOW, NOW, NOW),
    )
    outbox_sql = (
        "INSERT INTO host_outbox(id,event_id,task_id,branch_id,work_item_id,binding_id,binding_epoch,event_type,payload_json,status,available_at,created_at,updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)"
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            outbox_sql,
            ("outbox_dup", "evt_dup", TASK_ID, LEGACY_BRANCH_ID, "wi_b3", None, 1, "ANALYSIS_REQUESTED", "{}", "PENDING", NOW, NOW, NOW),
        )
    db.execute(
        outbox_sql,
        ("outbox_new_epoch", "evt_new_epoch", TASK_ID, LEGACY_BRANCH_ID, "wi_b3", None, 2, "ANALYSIS_REQUESTED", "{}", "PENDING", NOW, NOW, NOW),
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("DELETE FROM host_outbox WHERE id=?", ("outbox_b3",))
    db.close()


def test_b3_failed_migration_rolls_back_without_partial_schema(tmp_path):
    db = _apply_0001_only(tmp_path)
    _seed_phase1_task(db)
    bad_dir = tmp_path / "mig-bad"
    bad_dir.mkdir()
    shutil.copy2(PROJECT_ROOT / "migrations" / "0001_init.sql", bad_dir / "0001_init.sql")
    (bad_dir / "0002_bad.sql").write_text(
        "CREATE TABLE should_rollback (id INTEGER PRIMARY KEY);\n"
        "ALTER TABLE table_that_does_not_exist ADD COLUMN oops TEXT;\n",
        encoding="utf-8",
    )
    with pytest.raises(MigrationError):
        run_migrations(db, bad_dir)
    assert "should_rollback" not in db.table_names()
    assert "interview_branches" not in db.table_names()
    assert [r[0] for r in db.query("SELECT version FROM schema_migrations ORDER BY version")] == [1]
    db.close()
