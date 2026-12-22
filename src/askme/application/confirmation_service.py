"""One-time Panel confirmation challenges (ADR-013)."""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from typing import Any, Mapping

from ..adapters.http.security import constant_time_equal, sha256_hex
from ..domain.events import EventWriter
from ..errors import ConfirmationInvalidError, ConfirmationRequiredError, ValidationError
from ..ids import new_id
from ..timeutil import now_iso, utcnow
from .recovery import CheckpointWriter
from .tx import UnitOfWork

PURPOSES = (
    "PROMOTE_INFO_NODE", "SWITCH_POLICY", "HARD_DELETE_TASK", "HARD_DELETE_INFO_NODE",
    "HARD_DELETE_ANSWER", "CONFIRM_CONVERGENCE", "ENABLE_INFO_REFERENCE", "EXPORT_RAW_QUOTES",
)


def operation_fingerprint(payload: Mapping[str, Any]) -> str:
    material = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


class ConfirmationService:
    def __init__(self, db: Any) -> None:
        self.db = db

    def create_challenge(
        self,
        *,
        workspace_id: str,
        purpose: str,
        target_type: str,
        target_id: str,
        operation_fingerprint: str,
        task_id: str | None = None,
        ttl_seconds: int = 600,
        actor: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if purpose not in PURPOSES:
            raise ValidationError(f"invalid confirmation purpose: {purpose}")
        if len(operation_fingerprint) != 64 or any(c not in "0123456789abcdef" for c in operation_fingerprint.lower()):
            raise ValidationError("operation_fingerprint must be 64 hex chars")
        actor = dict(actor or {})
        actor_type = actor.get("actor_type", "HOST_AGENT")
        actor_id = actor.get("actor_id")
        source_channel = actor.get("source_channel", "mcp")
        now = now_iso()
        expires_dt = utcnow() + timedelta(seconds=ttl_seconds)
        expires = expires_dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{expires_dt.microsecond // 1000:03d}Z"
        cc_id = new_id("cc")
        nonce = new_secret_hash()
        uow = UnitOfWork(self.db)
        with uow.transaction():
            ws = uow.query_one("SELECT id FROM workspaces WHERE id=? AND deleted_at IS NULL", (workspace_id,))
            if ws is None:
                from ..errors import WorkspaceNotFoundError
                raise WorkspaceNotFoundError(workspace_id)
            if task_id:
                t = uow.query_one("SELECT id FROM tasks WHERE id=? AND workspace_id=?", (task_id, workspace_id))
                if t is None:
                    from ..errors import TaskNotFoundError
                    raise TaskNotFoundError(task_id)
            uow.execute(
                "INSERT INTO confirmation_challenges(id, workspace_id, task_id, purpose, target_type, target_id, "
                "operation_fingerprint, required_scope, status, nonce_hash, created_by_actor_type, created_at, expires_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (cc_id, workspace_id, task_id, purpose, target_type, target_id, operation_fingerprint,
                 "panel_user", "PENDING", nonce, actor_type, now, expires),
            )
            EventWriter(uow).append(
                event_type="ConfirmationChallengeCreated", workspace_id=workspace_id, task_id=task_id,
                payload={
                    "challenge_id": cc_id, "purpose": purpose, "target_type": target_type,
                    "target_id": target_id, "expires_at": expires,
                    "operation_fingerprint": operation_fingerprint,
                },
                actor_type=actor_type, actor_id=actor_id, source_channel=source_channel,
                aggregate_revision=1, occurred_at=now,
            )
            if task_id:
                CheckpointWriter(uow).write(task_id, trigger="MANUAL")
        return {
            "challenge_id": cc_id, "purpose": purpose, "target_type": target_type, "target_id": target_id,
            "operation_fingerprint": operation_fingerprint, "status": "PENDING", "expires_at": expires,
            "nonce": nonce,
        }

    def approve(self, challenge_id: str, *, session: Mapping[str, Any]) -> dict[str, Any]:
        return self._resolve(challenge_id, decision="APPROVED", session=session)

    def reject(self, challenge_id: str, *, session: Mapping[str, Any]) -> dict[str, Any]:
        return self._resolve(challenge_id, decision="REJECTED", session=session)

    def _resolve(self, challenge_id: str, *, decision: str, session: Mapping[str, Any]) -> dict[str, Any]:
        if session.get("actor_type") != "PANEL_USER" or session.get("source_channel") != "panel":
            raise ConfirmationRequiredError("only a Panel session can resolve a confirmation challenge")
        session_id = session.get("session_id")
        if not session_id:
            raise ConfirmationRequiredError("panel session required")
        uow = UnitOfWork(self.db)
        now = now_iso()
        with uow.transaction():
            row = uow.query_one("SELECT * FROM confirmation_challenges WHERE id=?", (challenge_id,))
            if row is None:
                raise ConfirmationInvalidError("challenge not found")
            if row["status"] != "PENDING":
                raise ConfirmationInvalidError(f"challenge is not pending (status={row['status']})")
            if str(row["expires_at"]) <= now:
                uow.execute("UPDATE confirmation_challenges SET status='EXPIRED', resolved_at=? WHERE id=?", (now, challenge_id))
                # commit EXPIRED even though raising below
                expired = True
            else:
                expired = False
                uow.execute(
                    "UPDATE confirmation_challenges SET status=?, resolved_at=?, resolved_by_session_id=? WHERE id=?",
                    (decision, now, session_id, challenge_id),
                )
                EventWriter(uow).append(
                    event_type="ConfirmationChallengeResolved",
                    workspace_id=row["workspace_id"], task_id=row["task_id"],
                    payload={
                        "challenge_id": challenge_id, "decision": decision, "purpose": row["purpose"],
                        "target_type": row["target_type"], "target_id": row["target_id"],
                        "operation_fingerprint": row["operation_fingerprint"],
                        "confirmation_basis": "PANEL_SESSION",
                    },
                    actor_type="PANEL_USER", actor_id=session_id, source_channel="panel",
                    aggregate_revision=1, occurred_at=now,
                )
                if row["task_id"]:
                    CheckpointWriter(uow).write(row["task_id"], trigger="MANUAL")
        if expired:
            raise ConfirmationInvalidError("challenge expired")
        return {
            "challenge_id": challenge_id, "decision": decision, "status": decision,
            "resolved_by_session_id": session_id, "resolved_at": now,
        }

    def get(self, challenge_id: str) -> dict[str, Any]:
        uow = UnitOfWork(self.db)
        row = uow.query_one("SELECT * FROM confirmation_challenges WHERE id=?", (challenge_id,))
        if row is None:
            raise ConfirmationInvalidError("challenge not found")
        d = dict(row)
        d.pop("nonce_hash", None)
        return d

    def consume(
        self,
        *,
        challenge_id: str,
        purpose: str,
        target_type: str,
        target_id: str,
        operation_fingerprint: str,
        actor_type: str,
    ) -> dict[str, Any]:
        """Consume an approved challenge once; must be called inside a transaction."""
        raise NotImplementedError("use consume_in_tx")

    def consume_in_tx(
        self, uow: Any, *, challenge_id: str | None, purpose: str, target_type: str,
        target_id: str, operation_fingerprint: str, actor_type: str,
        session: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if session is not None and session.get("actor_type") == "PANEL_USER":
            # Panel direct action is allowed without a challenge.
            return {"confirmation_basis": "PANEL_SESSION", "challenge_id": None}
        if not challenge_id:
            raise ConfirmationRequiredError("panel confirmation challenge required")
        row = uow.query_one("SELECT * FROM confirmation_challenges WHERE id=?", (challenge_id,))
        if row is None:
            raise ConfirmationInvalidError("challenge not found")
        now = now_iso()
        if row["status"] != "APPROVED":
            raise ConfirmationInvalidError(f"challenge is not approved (status={row['status']})")
        if row["used_at"] is not None:
            raise ConfirmationInvalidError("challenge already used")
        if str(row["expires_at"]) <= now:
            raise ConfirmationInvalidError("challenge expired")
        if (
            row["purpose"] != purpose
            or row["target_type"] != target_type
            or row["target_id"] != target_id
            or not constant_time_equal(row["operation_fingerprint"], operation_fingerprint)
        ):
            raise ConfirmationInvalidError("challenge target or operation fingerprint mismatch")
        cur = uow.execute(
            "UPDATE confirmation_challenges SET used_at=?, used_by_actor_type=? "
            "WHERE id=? AND status='APPROVED' AND used_at IS NULL",
            (now, actor_type, challenge_id),
        )
        if cur.rowcount != 1:
            raise ConfirmationInvalidError("challenge already used")
        return {"confirmation_basis": "SERVER_VERIFIED_CHALLENGE", "challenge_id": challenge_id}


def new_secret_hash() -> str:
    import secrets
    return sha256_hex(secrets.token_urlsafe(24))
