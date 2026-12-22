import sqlite3
import json

import pytest

from askme.adapters.persistence.sqlite.db import Database
from askme.adapters.persistence.sqlite.migrations import run_migrations
from askme.application.recovery import CheckpointWriter, doctor_verify, verify_checkpoint_consistency
from askme.application.tx import UnitOfWork, request_fingerprint
from askme.config import PROJECT_ROOT
from askme.domain.events import EventWriter, EventValidationError, validate_event_payload
from askme.errors import IdempotencyConflictError, StaleRevisionError


@pytest.fixture()
def db(tmp_path):
    d = Database(tmp_path / "askme.db")
    run_migrations(d, PROJECT_ROOT / "migrations")
    with d.transaction() as conn:
        conn.execute(
            "INSERT INTO workspaces(id,name,revision,created_at,updated_at) VALUES (?,?,?,?,?)",
            ("ws_" + "a" * 32, "default", 1, "2026-01-01T00:00:00.000Z", "2026-01-01T00:00:00.000Z"),
        )
        conn.execute(
            "INSERT INTO tasks(id,workspace_id,head_question,task_kind,task_kind_source,status,revision,created_at,updated_at,last_event_seq) "
            "VALUES (?,?,?,?,?,?,?,?,?,0)",
            ("task_" + "b" * 32, "ws_" + "a" * 32, "Q?", "mixed", "LLM_INITIAL", "CREATED", 1,
             "2026-01-01T00:00:00.000Z", "2026-01-01T00:00:00.000Z"),
        )
    yield d
    d.close()


def test_event_payload_whitelist_rejects_content():
    with pytest.raises(EventValidationError):
        validate_event_payload("TaskPaused", {})
    with pytest.raises(EventValidationError):
        validate_event_payload("TaskPaused", {"reason_code": "x", "raw_text": "secret"})
    with pytest.raises(EventValidationError):
        validate_event_payload("InfoNodeCreated", {
            "info_node_id": "node_x", "version_id": "nver_x", "kind": "FACT_CLAIM",
            "scope": "TASK_LOCAL", "sensitivity": "NORMAL", "origin_type": "AGENT_INFERENCE",
            "content_form": "INFERENCE", "content": "secret text",
        })
    validate_event_payload("TaskPaused", {"reason_code": "USER_PAUSED"})


def test_event_append_allocates_task_seq_and_is_immutable(db):
    uow = UnitOfWork(db)
    writer = EventWriter(uow)
    with uow.transaction():
        e1 = writer.append(
            event_type="TaskPaused", workspace_id="ws_" + "a" * 32, task_id="task_" + "b" * 32,
            payload={"reason_code": "USER_PAUSED"}, actor_type="HOST_AGENT", source_channel="mcp",
            aggregate_revision=1,
        )
    assert e1["task_seq"] == 1
    assert uow.get_task("task_" + "b" * 32)["last_event_seq"] == 1
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE events SET payload_json='{}' WHERE id=?", (e1["event_id"],))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("DELETE FROM events WHERE id=?", (e1["event_id"],))


def test_event_and_projection_rollback_together(db):
    uow = UnitOfWork(db)
    writer = EventWriter(uow)
    with pytest.raises(RuntimeError):
        with uow.transaction():
            writer.append(
                event_type="TaskPaused", workspace_id="ws_" + "a" * 32, task_id="task_" + "b" * 32,
                payload={"reason_code": "USER_PAUSED"}, actor_type="HOST_AGENT", source_channel="mcp",
                aggregate_revision=1,
            )
            raise RuntimeError("boom")
    assert uow.query_one("SELECT COUNT(*) AS c FROM events")["c"] == 0
    assert uow.get_task("task_" + "b" * 32)["last_event_seq"] == 0


def test_revision_update_conflict(db):
    uow = UnitOfWork(db)
    with uow.transaction():
        rev = uow.update_task("task_" + "b" * 32, expected_revision=1, fields={"status": "PAUSED"})
    assert rev == 2
    with pytest.raises(StaleRevisionError) as ei:
        with uow.transaction():
            uow.update_task("task_" + "b" * 32, expected_revision=1, fields={"status": "ACTIVE"})
    assert ei.value.details["current_revision"] == 2
    assert uow.get_task("task_" + "b" * 32)["status"] == "PAUSED"


def test_idempotency_replay_and_conflict(db):
    uow = UnitOfWork(db)
    fp = request_fingerprint("askme_pause_task", {"task_id": "task_x", "reason_code": "a"})
    with uow.transaction():
        assert uow.get_idempotent("askme_pause_task", "idem-1", fp) is None
        uow.put_idempotent("askme_pause_task", "idem-1", fp, {"ok": True}, workspace_id="ws_x", task_id="task_x")
    with uow.transaction():
        assert uow.get_idempotent("askme_pause_task", "idem-1", fp) == {"ok": True}
        fp2 = request_fingerprint("askme_pause_task", {"task_id": "task_x", "reason_code": "b"})
        with pytest.raises(IdempotencyConflictError):
            uow.get_idempotent("askme_pause_task", "idem-1", fp2)


def test_checkpoint_and_doctor_detect_inconsistency(db):
    uow = UnitOfWork(db)
    with uow.transaction():
        EventWriter(uow).append(
            event_type="TaskPaused", workspace_id="ws_" + "a" * 32, task_id="task_" + "b" * 32,
            payload={"reason_code": "USER_PAUSED"}, actor_type="HOST_AGENT", source_channel="mcp",
            aggregate_revision=1,
        )
        uow.update_task("task_" + "b" * 32, expected_revision=1, fields={"status": "PAUSED"})
        ckpt = CheckpointWriter(uow).write("task_" + "b" * 32, trigger="MANUAL")
    assert ckpt["checkpoint_id"].startswith("ckpt_")
    assert verify_checkpoint_consistency(uow, "task_" + "b" * 32) == []
    report = doctor_verify(uow)
    assert report["ok"] is True and report["tasks"] == 1
    # tamper state_json without touching hash -> hash mismatch
    db.execute("UPDATE checkpoints SET state_json='{}' WHERE id=?", (ckpt["checkpoint_id"],))
    issues = verify_checkpoint_consistency(uow, "task_" + "b" * 32)
    assert any(i["code"] == "CHECKPOINT_HASH_MISMATCH" for i in issues)
    assert doctor_verify(uow)["ok"] is False
