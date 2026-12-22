"""B4 Work Item state machine, outbox projection and delivery attempts.

`work_items` is the sole authority for status/counters. `host_outbox` is a
same-transaction projection; DeliveryAttempt rows record host delivery outcomes.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Sequence

from ..errors import StateTransitionError, WorkItemCancelledError, WorkItemError
from ..ids import new_id
from ..timeutil import iso, now_iso, parse_iso
from .tx import UnitOfWork

CLAIM_LEASE_SECONDS = 30
REDELIVERY_AFTER_SECONDS = 180
STARTED_REDELIVERY_SECONDS = 900
MAX_DELIVERY_ATTEMPTS = 5
MAX_DELIVERY_FAILURES = 5
MAX_CLAIM_RECOVERIES = 5
BACKOFF_SECONDS = (30, 60, 120, 300)

TERMINAL_STATUSES = ("COMPLETED", "CANCELLED")


def _as_dt(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _as_iso(value: datetime | str | None) -> str:
    if value is None:
        return now_iso()
    if isinstance(value, str):
        return value
    return iso(value)


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _backoff(attempt_count: int) -> int:
    idx = min(max(int(attempt_count), 1) - 1, len(BACKOFF_SECONDS) - 1)
    return BACKOFF_SECONDS[idx]


def work_item_view(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "work_item_id": row["id"],
        "task_id": row["task_id"],
        "branch_id": row["branch_id"],
        "kind": row["kind"],
        "answer_id": row["answer_id"],
        "analysis_id": row["analysis_id"],
        "result_request_id": row["result_request_id"],
        "status": row["status"],
        "base_task_revision": int(row["base_task_revision"]),
        "base_graph_revision": int(row["base_graph_revision"]),
        "base_branch_revision": row["base_branch_revision"],
        "base_question_revision": row["base_question_revision"],
        "idempotency_key": row["idempotency_key"],
        "claim_attempt_count": int(row["claim_attempt_count"]),
        "claim_recovery_count": int(row["claim_recovery_count"]),
        "max_claim_recoveries": int(row["max_claim_recoveries"]),
        "delivery_attempt_count": int(row["delivery_attempt_count"]),
        "delivery_failure_count": int(row["delivery_failure_count"]),
        "max_delivery_attempts": int(row["max_delivery_attempts"]),
        "max_delivery_failures": int(row["max_delivery_failures"]),
        "attention_reason": row["attention_reason"],
        "claimed_by_binding_id": row["claimed_by_binding_id"],
        "claimed_at": row["claimed_at"],
        "lease_expires_at": row["lease_expires_at"],
        "delivered_at": row["delivered_at"],
        "redelivery_after": row["redelivery_after"],
        "host_started_at": row["host_started_at"],
        "available_at": row["available_at"],
        "last_error_code": row["last_error_code"],
        "last_error_message": row["last_error_message"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "completed_at": row["completed_at"],
    }


class WorkItemService:
    def __init__(self, db: Any, config: Any = None) -> None:
        self.db = db
        self.config = config

    # ---- creation / reads ------------------------------------------------
    def create_analysis_work_item(
        self,
        uow: UnitOfWork,
        *,
        task_id: str,
        branch_id: str,
        answer_id: str,
        analysis_id: str,
        base_task_revision: int,
        base_graph_revision: int,
        base_branch_revision: int | None,
        base_question_revision: int | None,
        question_id: str | None = None,
        now: datetime | str | None = None,
    ) -> dict[str, Any]:
        existing = uow.query_one(
            "SELECT * FROM work_items WHERE kind='ANALYSIS' AND answer_id=?", (answer_id,)
        )
        if existing is not None:
            return work_item_view(existing)
        when = _as_iso(now)
        work_item_id = new_id("wi")
        idem = f"ANALYSIS:{answer_id}"
        uow.execute(
            "INSERT INTO work_items(id, task_id, branch_id, kind, answer_id, analysis_id, result_request_id, "
            "status, base_task_revision, base_graph_revision, base_branch_revision, base_question_revision, "
            "idempotency_key, claim_attempt_count, claim_recovery_count, max_claim_recoveries, "
            "delivery_attempt_count, delivery_failure_count, max_delivery_attempts, max_delivery_failures, "
            "available_at, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,NULL,'OPEN',?,?,?,?,?,0,0,?,0,0,?,?,?,?,?)",
            (
                work_item_id, task_id, branch_id, "ANALYSIS", answer_id, analysis_id,
                int(base_task_revision), int(base_graph_revision),
                (int(base_branch_revision) if base_branch_revision is not None else None),
                (int(base_question_revision) if base_question_revision is not None else None),
                idem, MAX_CLAIM_RECOVERIES, MAX_DELIVERY_ATTEMPTS, MAX_DELIVERY_FAILURES,
                when, when, when,
            ),
        )
        event_id = new_id("evt")
        payload = {
            "work_item_id": work_item_id,
            "work_item_kind": "ANALYSIS",
            "task_id": task_id,
            "branch_id": branch_id,
            "answer_id": answer_id,
            "analysis_id": analysis_id,
            "question_id": question_id,
        }
        active_binding = uow.query_one(
            "SELECT * FROM host_bindings WHERE task_id=? AND role='PRIMARY' AND status='ACTIVE' "
            "ORDER BY binding_epoch DESC, created_at DESC LIMIT 1",
            (task_id,),
        )
        outbox_binding_id = active_binding["id"] if active_binding is not None else None
        outbox_epoch = int(active_binding["binding_epoch"]) if active_binding is not None else 1
        uow.execute(
            "INSERT INTO host_outbox(id, event_id, task_id, branch_id, work_item_id, binding_id, binding_epoch, "
            "event_type, payload_json, status, delivery_attempt_count, available_at, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,'ANALYSIS_REQUESTED',?,'PENDING',0,?,?,?)",
            (new_id("outbox"), event_id, task_id, branch_id, work_item_id, outbox_binding_id, outbox_epoch,
             json.dumps(payload, ensure_ascii=False, sort_keys=True), when, when, when),
        )
        row = uow.query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
        return work_item_view(row)

    def create_opening_work_item(
        self,
        uow: UnitOfWork,
        *,
        task_id: str,
        branch_id: str | None,
        base_task_revision: int,
        base_graph_revision: int,
        base_branch_revision: int | None,
        now: datetime | str | None = None,
    ) -> dict[str, Any]:
        """Queue an OPENING work item asking the host Agent to generate first questions."""
        existing = uow.query_one(
            "SELECT * FROM work_items WHERE kind='OPENING' AND task_id=?", (task_id,)
        )
        if existing is not None:
            return work_item_view(existing)
        when = _as_iso(now)
        work_item_id = new_id("wi")
        idem = f"OPENING:{task_id}"
        uow.execute(
            "INSERT INTO work_items(id, task_id, branch_id, kind, answer_id, analysis_id, result_request_id, "
            "status, base_task_revision, base_graph_revision, base_branch_revision, base_question_revision, "
            "idempotency_key, claim_attempt_count, claim_recovery_count, max_claim_recoveries, "
            "delivery_attempt_count, delivery_failure_count, max_delivery_attempts, max_delivery_failures, "
            "available_at, created_at, updated_at) "
            "VALUES (?,?,?,'OPENING',NULL,NULL,NULL,'OPEN',?,?,?,NULL,?,0,0,?,0,0,?,?,?,?,?)",
            (
                work_item_id, task_id, branch_id,
                int(base_task_revision), int(base_graph_revision),
                (int(base_branch_revision) if base_branch_revision is not None else None),
                idem, MAX_CLAIM_RECOVERIES, MAX_DELIVERY_ATTEMPTS, MAX_DELIVERY_FAILURES,
                when, when, when,
            ),
        )
        event_id = new_id("evt")
        payload = {
            "work_item_id": work_item_id,
            "work_item_kind": "OPENING",
            "task_id": task_id,
            "branch_id": branch_id,
            "base_task_revision": int(base_task_revision),
            "base_graph_revision": int(base_graph_revision),
            "purpose": "generate_opening",
        }
        active_binding = uow.query_one(
            "SELECT * FROM host_bindings WHERE task_id=? AND role='PRIMARY' AND status='ACTIVE' "
            "ORDER BY binding_epoch DESC, created_at DESC LIMIT 1",
            (task_id,),
        )
        outbox_binding_id = active_binding["id"] if active_binding is not None else None
        outbox_epoch = int(active_binding["binding_epoch"]) if active_binding is not None else 1
        uow.execute(
            "INSERT INTO host_outbox(id, event_id, task_id, branch_id, work_item_id, binding_id, binding_epoch, "
            "event_type, payload_json, status, delivery_attempt_count, available_at, created_at, updated_at) "
            "VALUES (?,?,?,?,?,?,?,'OPENING_REQUESTED',?,'PENDING',0,?,?,?)",
            (new_id("outbox"), event_id, task_id, branch_id, work_item_id, outbox_binding_id, outbox_epoch,
             json.dumps(payload, ensure_ascii=False, sort_keys=True), when, when, when),
        )
        row = uow.query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
        return work_item_view(row)

    def get(self, work_item_id: str) -> dict[str, Any] | None:
        row = UnitOfWork(self.db).query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
        return work_item_view(row) if row is not None else None

    def create_result_work_item(
        self,
        uow: UnitOfWork,
        *,
        task_id: str,
        result_request_id: str,
        base_task_revision: int,
        base_graph_revision: int,
        snapshot_id: str,
        now: datetime | str | None = None,
    ) -> dict[str, Any]:
        existing = uow.query_one(
            "SELECT * FROM work_items WHERE kind='RESULT' AND result_request_id=?", (result_request_id,)
        )
        if existing is not None:
            return work_item_view(existing)
        when = _as_iso(now)
        work_item_id = new_id("wi")
        idem = f"RESULT:{result_request_id}"
        uow.execute(
            "INSERT INTO work_items(id, task_id, branch_id, kind, answer_id, analysis_id, result_request_id, "
            "status, base_task_revision, base_graph_revision, base_branch_revision, base_question_revision, "
            "idempotency_key, claim_attempt_count, claim_recovery_count, max_claim_recoveries, "
            "delivery_attempt_count, delivery_failure_count, max_delivery_attempts, max_delivery_failures, "
            "available_at, created_at, updated_at) "
            "VALUES (?,?,NULL,'RESULT',NULL,NULL,?,'OPEN',?,?,NULL,NULL,?,0,0,?,0,0,?,?,?,?,?)",
            (
                work_item_id, task_id, result_request_id, int(base_task_revision), int(base_graph_revision),
                idem, MAX_CLAIM_RECOVERIES, MAX_DELIVERY_ATTEMPTS, MAX_DELIVERY_FAILURES,
                when, when, when,
            ),
        )
        event_id = new_id("evt")
        payload = {
            "work_item_id": work_item_id,
            "work_item_kind": "RESULT",
            "task_id": task_id,
            "result_request_id": result_request_id,
            "base_task_revision": int(base_task_revision),
            "base_graph_revision": int(base_graph_revision),
            "snapshot_id": snapshot_id,
            "purpose": "generate_result",
        }
        active_binding = uow.query_one(
            "SELECT * FROM host_bindings WHERE task_id=? AND role='PRIMARY' AND status='ACTIVE' "
            "ORDER BY binding_epoch DESC, created_at DESC LIMIT 1",
            (task_id,),
        )
        outbox_binding_id = active_binding["id"] if active_binding is not None else None
        outbox_epoch = int(active_binding["binding_epoch"]) if active_binding is not None else 1
        uow.execute(
            "INSERT INTO host_outbox(id, event_id, task_id, branch_id, work_item_id, binding_id, binding_epoch, "
            "event_type, payload_json, status, delivery_attempt_count, available_at, created_at, updated_at) "
            "VALUES (?,?,?,NULL,?,?,?,'RESULT_REQUESTED',?,'PENDING',0,?,?,?)",
            (new_id("outbox"), event_id, task_id, work_item_id, outbox_binding_id, outbox_epoch,
             json.dumps(payload, ensure_ascii=False, sort_keys=True), when, when, when),
        )
        row = uow.query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
        return work_item_view(row)

    def list_for_task(self, task_id: str, statuses: Sequence[str] | None = None) -> list[dict[str, Any]]:
        uow = UnitOfWork(self.db)
        if statuses:
            marks = ",".join("?" for _ in statuses)
            rows = uow.query(
                f"SELECT * FROM work_items WHERE task_id=? AND status IN ({marks}) ORDER BY created_at, id",
                (task_id, *statuses),
            )
        else:
            rows = uow.query(
                "SELECT * FROM work_items WHERE task_id=? ORDER BY created_at, id", (task_id,)
            )
        return [work_item_view(r) for r in rows]

    # ---- outbox projection helpers --------------------------------------
    def _project_outbox(
        self,
        uow: UnitOfWork,
        work_item_id: str,
        *,
        status: str,
        now: str,
        delivery_attempt_count: int | None = None,
        binding_id: str | None = None,
        binding_epoch: int | None = None,
        delivered_at: str | None = None,
        redelivery_after: str | None = None,
        completed_at: str | None = None,
        last_error_code: str | None = None,
        last_error_message: str | None = None,
        available_at: str | None = None,
    ) -> None:
        sets = ["status=?", "updated_at=?"]
        params: list[Any] = [status, now]
        for col, val in (
            ("delivery_attempt_count", delivery_attempt_count),
            ("binding_id", binding_id),
            ("binding_epoch", binding_epoch),
            ("delivered_at", delivered_at),
            ("redelivery_after", redelivery_after),
            ("completed_at", completed_at),
            ("last_error_code", last_error_code),
            ("last_error_message", last_error_message),
            ("available_at", available_at),
        ):
            if val is not None:
                sets.append(f"{col}=?")
                params.append(val)
        target = None
        if binding_epoch is not None:
            target = uow.query_one(
                "SELECT id FROM host_outbox WHERE work_item_id=? AND binding_epoch=? AND status!='CANCELLED' "
                "ORDER BY created_at DESC, id DESC LIMIT 1",
                (work_item_id, int(binding_epoch)),
            )
            if target is None:
                return
        else:
            target = uow.query_one(
                "SELECT id FROM host_outbox WHERE work_item_id=? AND status!='CANCELLED' "
                "ORDER BY binding_epoch DESC, created_at DESC, id DESC LIMIT 1",
                (work_item_id,),
            )
            if target is None:
                return
        params.append(target["id"])
        uow.execute(f"UPDATE host_outbox SET {', '.join(sets)} WHERE id=?", params)

    # ---- claim / delivery ------------------------------------------------
    def claim(
        self,
        work_item_id: str,
        *,
        binding_id: str,
        binding_epoch: int = 1,
        now: datetime | str | None = None,
        lease_seconds: int = CLAIM_LEASE_SECONDS,
    ) -> dict[str, Any]:
        uow = UnitOfWork(self.db)
        with uow.transaction():
            when_dt = _as_dt(parse_iso(now) if isinstance(now, str) else now)
            when = iso(when_dt)
            row = uow.query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
            if row is None:
                raise WorkItemError(f"work item not found: {work_item_id}")
            token = secrets.token_urlsafe(32)
            lease = iso(when_dt + timedelta(seconds=int(lease_seconds)))
            cur = uow.execute(
                "UPDATE work_items SET status='CLAIMED', claimed_by_binding_id=?, claim_token_hash=?, "
                "claimed_at=?, lease_expires_at=?, claim_attempt_count=claim_attempt_count+1, updated_at=? "
                "WHERE id=? AND status IN ('OPEN','RETRYABLE') AND (available_at IS NULL OR available_at<=?) "
                "AND claim_recovery_count<max_claim_recoveries "
                "AND delivery_attempt_count<max_delivery_attempts "
                "AND delivery_failure_count<max_delivery_failures",
                (binding_id, _hash_token(token), when, lease, when, work_item_id, when),
            )
            if cur.rowcount != 1:
                current = uow.query_one("SELECT status FROM work_items WHERE id=?", (work_item_id,))
                raise StateTransitionError(
                    f"work item cannot be claimed (status={current['status'] if current else 'MISSING'})",
                    details={"work_item_id": work_item_id, "status": current["status"] if current else None},
                )
            self._project_outbox(
                uow, work_item_id, status="PENDING", now=when,
                binding_id=binding_id, binding_epoch=int(binding_epoch),
            )
            updated = uow.query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
            view = work_item_view(updated)
            view["claim_token"] = token
            return view

    def claim_next(
        self,
        *,
        binding_id: str,
        task_id: str | None = None,
        binding_epoch: int = 1,
        now: datetime | str | None = None,
        lease_seconds: int = CLAIM_LEASE_SECONDS,
    ) -> dict[str, Any] | None:
        uow = UnitOfWork(self.db)
        when = _as_iso(now)
        params: list[Any] = []
        where = "status IN ('OPEN','RETRYABLE') AND (available_at IS NULL OR available_at<=?)"
        params.append(when)
        if task_id:
            where += " AND task_id=?"
            params.append(task_id)
        rows = uow.query(
            f"SELECT id FROM work_items WHERE {where} ORDER BY available_at, created_at, id", params
        )
        for r in rows:
            try:
                return self.claim(
                    r["id"], binding_id=binding_id, binding_epoch=binding_epoch,
                    now=now, lease_seconds=lease_seconds,
                )
            except StateTransitionError:
                continue
        return None

    def mark_delivered(
        self,
        work_item_id: str,
        *,
        claim_token: str,
        binding_id: str,
        binding_epoch: int = 1,
        now: datetime | str | None = None,
        redelivery_after_seconds: int = REDELIVERY_AFTER_SECONDS,
    ) -> dict[str, Any]:
        uow = UnitOfWork(self.db)
        with uow.transaction():
            when_dt = _as_dt(parse_iso(now) if isinstance(now, str) else now)
            when = iso(when_dt)
            row = uow.query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
            if row is None:
                raise WorkItemError(f"work item not found: {work_item_id}")
            if row["status"] != "CLAIMED":
                raise StateTransitionError(
                    f"work item is not CLAIMED (status={row['status']})",
                    details={"work_item_id": work_item_id, "status": row["status"]},
                )
            if row["claim_token_hash"] != _hash_token(claim_token):
                raise StateTransitionError("claim token does not match", details={"work_item_id": work_item_id})
            if row["claimed_by_binding_id"] and row["claimed_by_binding_id"] != binding_id:
                raise StateTransitionError("claim belongs to another binding", details={"work_item_id": work_item_id})
            redelivery = iso(when_dt + timedelta(seconds=int(redelivery_after_seconds)))
            new_attempt = int(row["delivery_attempt_count"]) + 1
            cur = uow.execute(
                "UPDATE work_items SET status='DELIVERED', delivery_attempt_count=?, delivered_at=?, "
                "redelivery_after=?, claimed_by_binding_id=NULL, claim_token_hash=NULL, claimed_at=NULL, "
                "lease_expires_at=NULL, updated_at=? WHERE id=? AND status='CLAIMED' AND claim_token_hash=?",
                (new_attempt, when, redelivery, when, work_item_id, _hash_token(claim_token)),
            )
            if cur.rowcount != 1:
                raise StateTransitionError("work item claim changed concurrently", details={"work_item_id": work_item_id})
            uow.execute(
                "INSERT INTO host_delivery_attempts(id, work_item_id, binding_id, binding_epoch, attempted_at, "
                "result, delivery_attempt_count_after, delivery_failure_count_after) VALUES (?,?,?,?,?,'ACCEPTED',?,?)",
                (new_id("datt"), work_item_id, binding_id, int(binding_epoch), when, new_attempt,
                 int(row["delivery_failure_count"])),
            )
            self._project_outbox(
                uow, work_item_id, status="DELIVERED", now=when,
                delivery_attempt_count=new_attempt, binding_id=binding_id,
                binding_epoch=int(binding_epoch), delivered_at=when, redelivery_after=redelivery,
            )
            updated = uow.query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
            return work_item_view(updated)

    def mark_delivery_failed(
        self,
        work_item_id: str,
        *,
        claim_token: str,
        binding_id: str,
        binding_epoch: int = 1,
        error_code: str = "DELIVERY_FAILED",
        error_message: str = "",
        now: datetime | str | None = None,
    ) -> dict[str, Any]:
        uow = UnitOfWork(self.db)
        with uow.transaction():
            when_dt = _as_dt(parse_iso(now) if isinstance(now, str) else now)
            when = iso(when_dt)
            row = uow.query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
            if row is None:
                raise WorkItemError(f"work item not found: {work_item_id}")
            if row["status"] != "CLAIMED":
                raise StateTransitionError(
                    f"work item is not CLAIMED (status={row['status']})",
                    details={"work_item_id": work_item_id, "status": row["status"]},
                )
            if row["claim_token_hash"] != _hash_token(claim_token):
                raise StateTransitionError("claim token does not match", details={"work_item_id": work_item_id})
            if row["claimed_by_binding_id"] and row["claimed_by_binding_id"] != binding_id:
                raise StateTransitionError("claim belongs to another binding", details={"work_item_id": work_item_id})
            new_attempt = int(row["delivery_attempt_count"]) + 1
            new_failure = int(row["delivery_failure_count"]) + 1
            if new_failure >= int(row["max_delivery_failures"]):
                new_status, reason = "NEEDS_ATTENTION", "DELIVERY_EXHAUSTED"
            elif new_attempt >= int(row["max_delivery_attempts"]):
                new_status, reason = "NEEDS_ATTENTION", "DELIVERY_ATTEMPTS_EXHAUSTED"
            else:
                new_status, reason = "RETRYABLE", None
            available_at = None
            if new_status == "RETRYABLE":
                available_at = iso(when_dt + timedelta(seconds=_backoff(new_attempt)))
            cur = uow.execute(
                "UPDATE work_items SET status=?, attention_reason=?, delivery_attempt_count=?, "
                "delivery_failure_count=?, available_at=COALESCE(?, available_at), last_error_code=?, "
                "last_error_message=?, claimed_by_binding_id=NULL, claim_token_hash=NULL, claimed_at=NULL, "
                "lease_expires_at=NULL, updated_at=? WHERE id=? AND status='CLAIMED' AND claim_token_hash=?",
                (new_status, reason, new_attempt, new_failure, available_at, error_code[:64],
                 error_message[:500], when, work_item_id, _hash_token(claim_token)),
            )
            if cur.rowcount != 1:
                raise StateTransitionError("work item claim changed concurrently", details={"work_item_id": work_item_id})
            uow.execute(
                "INSERT INTO host_delivery_attempts(id, work_item_id, binding_id, binding_epoch, attempted_at, "
                "result, error_code, error_message, delivery_attempt_count_after, delivery_failure_count_after) "
                "VALUES (?,?,?,?,?,'REJECTED',?,?,?,?)",
                (new_id("datt"), work_item_id, binding_id, int(binding_epoch), when,
                 error_code[:64], error_message[:500], new_attempt, new_failure),
            )
            self._project_outbox(
                uow, work_item_id, status=new_status, now=when,
                delivery_attempt_count=new_attempt, binding_id=binding_id,
                binding_epoch=int(binding_epoch), available_at=available_at,
                last_error_code=error_code[:64], last_error_message=error_message[:500],
            )
            updated = uow.query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
            return work_item_view(updated)

    def release_claim(
        self,
        work_item_id: str,
        *,
        claim_token: str,
        binding_id: str,
        now: datetime | str | None = None,
    ) -> dict[str, Any]:
        """Explicitly release a CLAIMED reservation before inject (no delivery counts)."""
        uow = UnitOfWork(self.db)
        with uow.transaction():
            when = _as_iso(now)
            row = uow.query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
            if row is None:
                raise WorkItemError(f"work item not found: {work_item_id}")
            if row["status"] != "CLAIMED":
                raise StateTransitionError(
                    f"work item is not CLAIMED (status={row['status']})",
                    details={"work_item_id": work_item_id, "status": row["status"]},
                )
            if row["claim_token_hash"] != _hash_token(claim_token):
                raise StateTransitionError("claim token does not match", details={"work_item_id": work_item_id})
            if row["claimed_by_binding_id"] and row["claimed_by_binding_id"] != binding_id:
                raise StateTransitionError("claim belongs to another binding", details={"work_item_id": work_item_id})
            uow.execute(
                "UPDATE work_items SET status='RETRYABLE', claimed_by_binding_id=NULL, claim_token_hash=NULL, "
                "claimed_at=NULL, lease_expires_at=NULL, available_at=?, updated_at=? "
                "WHERE id=? AND status='CLAIMED' AND claim_token_hash=?",
                (when, when, work_item_id, _hash_token(claim_token)),
            )
            self._project_outbox(uow, work_item_id, status="RETRYABLE", now=when, available_at=when)
            updated = uow.query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
            return work_item_view(updated)

    # ---- recovery / redelivery / attention ------------------------------
    def recover_expired_claims(self, *, now: datetime | str | None = None) -> list[dict[str, Any]]:
        uow = UnitOfWork(self.db)
        out: list[dict[str, Any]] = []
        with uow.transaction():
            when = _as_iso(now)
            rows = uow.query(
                "SELECT * FROM work_items WHERE status='CLAIMED' AND lease_expires_at IS NOT NULL "
                "AND lease_expires_at<=? ORDER BY lease_expires_at, id",
                (when,),
            )
            for row in rows:
                recovery = int(row["claim_recovery_count"]) + 1
                if recovery >= int(row["max_claim_recoveries"]):
                    new_status, reason = "NEEDS_ATTENTION", "CLAIM_STALLED"
                else:
                    new_status, reason = "RETRYABLE", None
                uow.execute(
                    "UPDATE work_items SET status=?, attention_reason=?, claim_recovery_count=?, "
                    "claimed_by_binding_id=NULL, claim_token_hash=NULL, claimed_at=NULL, lease_expires_at=NULL, "
                    "available_at=?, updated_at=? WHERE id=? AND status='CLAIMED'",
                    (new_status, reason, recovery, when, when, row["id"]),
                )
                self._project_outbox(
                    uow, row["id"], status=new_status, now=when, available_at=when,
                    last_error_code=reason,
                )
                updated = uow.query_one("SELECT * FROM work_items WHERE id=?", (row["id"],))
                out.append(work_item_view(updated))
        return out

    def enqueue_expired_delivered(self, *, now: datetime | str | None = None) -> list[dict[str, Any]]:
        uow = UnitOfWork(self.db)
        out: list[dict[str, Any]] = []
        with uow.transaction():
            when_dt = _as_dt(parse_iso(now) if isinstance(now, str) else now)
            when = iso(when_dt)
            rows = uow.query(
                "SELECT * FROM work_items WHERE status='DELIVERED' AND redelivery_after IS NOT NULL "
                "AND redelivery_after<=? ORDER BY redelivery_after, id",
                (when,),
            )
            for row in rows:
                if int(row["delivery_attempt_count"]) >= int(row["max_delivery_attempts"]):
                    new_status, reason, available_at = (
                        "NEEDS_ATTENTION", "DELIVERY_ATTEMPTS_EXHAUSTED", None,
                    )
                else:
                    new_status, reason = "RETRYABLE", None
                    available_at = iso(when_dt + timedelta(seconds=_backoff(int(row["delivery_attempt_count"]) + 1)))
                uow.execute(
                    "UPDATE work_items SET status=?, attention_reason=?, available_at=COALESCE(?, available_at), "
                    "updated_at=? WHERE id=? AND status='DELIVERED'",
                    (new_status, reason, available_at, when, row["id"]),
                )
                self._project_outbox(
                    uow, row["id"], status=new_status, now=when,
                    available_at=available_at, last_error_code=reason,
                )
                updated = uow.query_one("SELECT * FROM work_items WHERE id=?", (row["id"],))
                out.append(work_item_view(updated))
        return out

    def sweep_budget_exhausted(self, *, now: datetime | str | None = None) -> list[dict[str, Any]]:
        uow = UnitOfWork(self.db)
        out: list[dict[str, Any]] = []
        with uow.transaction():
            when = _as_iso(now)
            rows = uow.query(
                "SELECT * FROM work_items WHERE status IN ('OPEN','RETRYABLE') AND ("
                "delivery_failure_count>=max_delivery_failures OR "
                "delivery_attempt_count>=max_delivery_attempts OR "
                "claim_recovery_count>=max_claim_recoveries) ORDER BY updated_at, id"
            )
            for row in rows:
                if int(row["delivery_failure_count"]) >= int(row["max_delivery_failures"]):
                    reason = "DELIVERY_EXHAUSTED"
                elif int(row["delivery_attempt_count"]) >= int(row["max_delivery_attempts"]):
                    reason = "DELIVERY_ATTEMPTS_EXHAUSTED"
                else:
                    reason = "CLAIM_STALLED"
                uow.execute(
                    "UPDATE work_items SET status='NEEDS_ATTENTION', attention_reason=?, updated_at=? "
                    "WHERE id=? AND status IN ('OPEN','RETRYABLE')",
                    (reason, when, row["id"]),
                )
                self._project_outbox(uow, row["id"], status="NEEDS_ATTENTION", now=when, last_error_code=reason)
                updated = uow.query_one("SELECT * FROM work_items WHERE id=?", (row["id"],))
                out.append(work_item_view(updated))
        return out

    def cancel(self, work_item_id: str, *, reason: str = "CANCELLED", now: datetime | str | None = None) -> dict[str, Any]:
        uow = UnitOfWork(self.db)
        with uow.transaction():
            when = _as_iso(now)
            row = uow.query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
            if row is None:
                raise WorkItemError(f"work item not found: {work_item_id}")
            if row["status"] == "CANCELLED":
                return work_item_view(row)
            if row["status"] == "COMPLETED":
                raise StateTransitionError("completed work item cannot be cancelled", details={"work_item_id": work_item_id})
            uow.execute(
                "UPDATE work_items SET status='CANCELLED', attention_reason=NULL, last_error_code=?, "
                "claimed_by_binding_id=NULL, claim_token_hash=NULL, claimed_at=NULL, lease_expires_at=NULL, "
                "updated_at=? WHERE id=? AND status NOT IN ('COMPLETED','CANCELLED')",
                (reason[:64], when, work_item_id),
            )
            self._project_outbox(uow, work_item_id, status="CANCELLED", now=when, last_error_code=reason[:64])
            updated = uow.query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
            return work_item_view(updated)

    def reset_attention(self, work_item_id: str, *, now: datetime | str | None = None) -> dict[str, Any]:
        uow = UnitOfWork(self.db)
        with uow.transaction():
            when = _as_iso(now)
            row = uow.query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
            if row is None:
                raise WorkItemError(f"work item not found: {work_item_id}")
            if row["status"] != "NEEDS_ATTENTION":
                raise StateTransitionError(
                    f"only NEEDS_ATTENTION work item can be reset (status={row['status']})",
                    details={"work_item_id": work_item_id, "status": row["status"]},
                )
            uow.execute(
                "UPDATE work_items SET status='RETRYABLE', attention_reason=NULL, delivery_attempt_count=0, "
                "delivery_failure_count=0, claim_recovery_count=0, available_at=?, last_error_code=NULL, "
                "last_error_message=NULL, claimed_by_binding_id=NULL, claim_token_hash=NULL, claimed_at=NULL, "
                "lease_expires_at=NULL, updated_at=? WHERE id=? AND status='NEEDS_ATTENTION'",
                (when, when, work_item_id),
            )
            self._project_outbox(uow, work_item_id, status="RETRYABLE", now=when, available_at=when,
                                 delivery_attempt_count=0)
            updated = uow.query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
            return work_item_view(updated)

    def started_ack(
        self,
        work_item_id: str,
        *,
        now: datetime | str | None = None,
        extend_seconds: int = STARTED_REDELIVERY_SECONDS,
    ) -> dict[str, Any]:
        uow = UnitOfWork(self.db)
        with uow.transaction():
            when_dt = _as_dt(parse_iso(now) if isinstance(now, str) else now)
            when = iso(when_dt)
            row = uow.query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
            if row is None:
                raise WorkItemError(f"work item not found: {work_item_id}")
            if row["status"] != "DELIVERED":
                raise StateTransitionError(
                    f"started ack only applies to DELIVERED (status={row['status']})",
                    details={"work_item_id": work_item_id, "status": row["status"]},
                )
            redelivery = iso(when_dt + timedelta(seconds=int(extend_seconds)))
            uow.execute(
                "UPDATE work_items SET host_started_at=?, redelivery_after=?, updated_at=? WHERE id=?",
                (when, redelivery, when, work_item_id),
            )
            self._project_outbox(uow, work_item_id, status="DELIVERED", now=when, redelivery_after=redelivery)
            updated = uow.query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
            return work_item_view(updated)

    # ---- domain completion ----------------------------------------------
    def complete_for_analysis(
        self, uow: UnitOfWork, *, analysis_id: str, now: datetime | str | None = None
    ) -> dict[str, Any] | None:
        row = uow.query_one(
            "SELECT * FROM work_items WHERE kind='ANALYSIS' AND analysis_id=?", (analysis_id,)
        )
        if row is None:
            return None
        if row["status"] == "CANCELLED":
            raise WorkItemCancelledError(
                "work item was cancelled; late analysis commit is rejected",
                details={"work_item_id": row["id"], "analysis_id": analysis_id},
            )
        if row["status"] == "COMPLETED":
            return work_item_view(row)
        when = _as_iso(now)
        uow.execute(
            "UPDATE work_items SET status='COMPLETED', attention_reason=NULL, completed_at=?, "
            "claimed_by_binding_id=NULL, claim_token_hash=NULL, claimed_at=NULL, lease_expires_at=NULL, "
            "updated_at=? WHERE id=? AND status NOT IN ('COMPLETED','CANCELLED')",
            (when, when, row["id"]),
        )
        self._project_outbox(uow, row["id"], status="COMPLETED", now=when, completed_at=when)
        updated = uow.query_one("SELECT * FROM work_items WHERE id=?", (row["id"],))
        return work_item_view(updated)

    def complete_for_opening(
        self, uow: UnitOfWork, *, work_item_id: str, now: datetime | str | None = None
    ) -> dict[str, Any] | None:
        row = uow.query_one(
            "SELECT * FROM work_items WHERE id=? AND kind='OPENING'", (work_item_id,)
        )
        if row is None:
            return None
        if row["status"] == "CANCELLED":
            raise WorkItemCancelledError(
                "opening work item was cancelled; late opening commit is rejected",
                details={"work_item_id": work_item_id},
            )
        if row["status"] == "COMPLETED":
            return work_item_view(row)
        when = _as_iso(now)
        uow.execute(
            "UPDATE work_items SET status='COMPLETED', attention_reason=NULL, completed_at=?, "
            "claimed_by_binding_id=NULL, claim_token_hash=NULL, claimed_at=NULL, lease_expires_at=NULL, "
            "updated_at=? WHERE id=? AND status NOT IN ('COMPLETED','CANCELLED')",
            (when, when, work_item_id),
        )
        self._project_outbox(uow, work_item_id, status="COMPLETED", now=when, completed_at=when)
        updated = uow.query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
        return work_item_view(updated)

    def complete_for_result(self, uow: UnitOfWork, *, result_request_id: str,
                            now: datetime | str | None = None) -> dict[str, Any] | None:
        row = uow.query_one(
            "SELECT * FROM work_items WHERE kind='RESULT' AND result_request_id=?", (result_request_id,)
        )
        if row is None:
            return None
        if row["status"] == "CANCELLED":
            raise WorkItemCancelledError(
                "result work item was cancelled; late result commit is rejected",
                details={"work_item_id": row["id"], "result_request_id": result_request_id},
            )
        if row["status"] == "COMPLETED":
            return work_item_view(row)
        when = _as_iso(now)
        uow.execute(
            "UPDATE work_items SET status='COMPLETED', attention_reason=NULL, completed_at=?, "
            "claimed_by_binding_id=NULL, claim_token_hash=NULL, claimed_at=NULL, lease_expires_at=NULL, "
            "updated_at=? WHERE id=? AND status NOT IN ('COMPLETED','CANCELLED')",
            (when, when, row["id"]),
        )
        self._project_outbox(uow, row["id"], status="COMPLETED", now=when, completed_at=when)
        updated = uow.query_one("SELECT * FROM work_items WHERE id=?", (row["id"],))
        return work_item_view(updated)
