"""UnitOfWork: transaction, idempotency and optimistic revision helpers."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import AbstractContextManager
from typing import Any, Mapping, Sequence

from ..errors import IdempotencyConflictError, StaleRevisionError
from ..timeutil import now_iso


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def request_fingerprint(tool_name: str, request: Mapping[str, Any]) -> str:
    """Stable fingerprint of a request excluding idempotency_key itself."""
    body = {k: v for k, v in request.items() if k != "idempotency_key"}
    material = canonical_json({"tool": tool_name, "request": body})
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


class UnitOfWork:
    """Thin helper over a Database. Call inside ``with uow.transaction():``."""

    def __init__(self, db: Any) -> None:
        self.db = db
        self._in_tx = False

    def transaction(self) -> AbstractContextManager[sqlite3.Connection]:
        return self.db.transaction()

    def execute(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Cursor:
        return self.db.execute(sql, params)

    def executemany(self, sql: str, seq: Sequence[Sequence[Any]]) -> sqlite3.Cursor:
        return self.db.executemany(sql, seq)

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        return self.db.query(sql, params)

    def query_one(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        return self.db.query_one(sql, params)

    # ---- idempotency -------------------------------------------------
    def get_idempotent(
        self, tool_name: str, idempotency_key: str, fingerprint: str
    ) -> dict[str, Any] | None:
        row = self.query_one(
            "SELECT request_fingerprint, response_json FROM idempotency_records "
            "WHERE tool_name=? AND idempotency_key=?",
            (tool_name, idempotency_key),
        )
        if row is None:
            return None
        if row["request_fingerprint"] != fingerprint:
            raise IdempotencyConflictError(
                "idempotency_key was already used with a different request",
                details={"tool_name": tool_name, "idempotency_key": idempotency_key},
            )
        return json.loads(row["response_json"])

    def put_idempotent(
        self,
        tool_name: str,
        idempotency_key: str,
        fingerprint: str,
        response: Mapping[str, Any],
        *,
        workspace_id: str | None = None,
        task_id: str | None = None,
    ) -> None:
        self.execute(
            "INSERT INTO idempotency_records(idempotency_key, tool_name, workspace_id, task_id, "
            "request_fingerprint, response_json, created_at) VALUES (?,?,?,?,?,?,?)",
            (
                idempotency_key,
                tool_name,
                workspace_id,
                task_id,
                fingerprint,
                json.dumps(response, ensure_ascii=False, sort_keys=True),
                now_iso(),
            ),
        )

    # ---- tasks & optimistic revision ---------------------------------
    def get_task(self, task_id: str) -> sqlite3.Row | None:
        return self.query_one("SELECT * FROM tasks WHERE id=?", (task_id,))

    def require_task(self, task_id: str) -> sqlite3.Row:
        row = self.get_task(task_id)
        if row is None:
            from ..errors import TaskNotFoundError
            raise TaskNotFoundError(f"task not found: {task_id}")
        return row

    def update_task(
        self,
        task_id: str,
        *,
        expected_revision: int,
        fields: Mapping[str, Any],
        new_revision: int | None = None,
    ) -> int:
        """Conditionally update tasks; raises StaleRevisionError on mismatch."""
        row = self.get_task(task_id)
        if row is None:
            from ..errors import TaskNotFoundError
            raise TaskNotFoundError(f"task not found: {task_id}")
        actual = int(row["revision"])
        if actual != expected_revision:
            raise StaleRevisionError(expected_revision, actual)
        new_rev = expected_revision + 1 if new_revision is None else new_revision
        allowed = {
            "head_question", "description", "task_kind", "task_kind_source", "main_axis",
            "policy_binding_id", "status", "current_question_id", "active_candidate_set_id",
            "pending_answer_id", "pending_analysis_id", "completed_at", "archived_at",
            "deleted_at", "updated_at",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"cannot update tasks fields: {sorted(unknown)}")
        assignments = ["revision=?"]
        params: list[Any] = [new_rev]
        for key, value in fields.items():
            assignments.append(f"{key}=?")
            params.append(value)
        if "updated_at" not in fields:
            assignments.append("updated_at=?")
            params.append(now_iso())
        params.extend([task_id, expected_revision])
        cur = self.execute(
            f"UPDATE tasks SET {', '.join(assignments)} WHERE id=? AND revision=?",
            params,
        )
        if cur.rowcount != 1:
            current = self.get_task(task_id)
            raise StaleRevisionError(expected_revision, int(current["revision"]) if current else 0)
        return new_rev
