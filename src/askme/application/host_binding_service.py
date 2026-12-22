"""Host Bridge binding service (B5): one-time connect codes and binding lifecycle."""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import timedelta
from typing import Any, Mapping

from ..errors import (
    BindingCodeError,
    BindingConflictError,
    BindingNotActiveError,
    StateTransitionError,
    TaskNotFoundError,
    ValidationError,
)
from ..ids import new_id
from ..timeutil import iso, now_iso, parse_iso, utcnow
from .tx import UnitOfWork

BINDING_CODE_TTL_SECONDS = 300
BINDING_STALE_AFTER_SECONDS = 90
ALLOWED_SURFACES = ("local", "desktop", "tui", "cli", "api", "messaging")
ALLOWED_ROLES = ("PRIMARY", "ANALYST", "OBSERVER")
ALLOWED_HOST_KINDS = ("cli", "gateway", "tui", "claude_code", "codex", "generic")
GENERIC_HOST_KINDS = ("claude_code", "codex", "generic")


def _normalize_code(code: str) -> str:
    return (code or "").strip().replace("-", "").replace(" ", "").upper()


def _hash_code(code: str) -> str:
    return hashlib.sha256(_normalize_code(code).encode("utf-8")).hexdigest()


def _pretty_code() -> tuple[str, str]:
    raw = secrets.token_hex(4).upper()  # 8 hex chars; short TTL user code
    return f"{raw[0:4]}-{raw[4:8]}", raw


def binding_view(row: Mapping[str, Any]) -> dict[str, Any]:
    host_kind = "gateway"
    try:
        metadata = json.loads(row["metadata_json"] or "{}")
        if isinstance(metadata, dict) and metadata.get("host_kind") in ALLOWED_HOST_KINDS:
            host_kind = metadata["host_kind"]
    except Exception:
        pass
    return {
        "binding_id": row["id"],
        "workspace_id": row["workspace_id"],
        "task_id": row["task_id"],
        "profile_name": row["profile_name"],
        "profile_home_hash": row["profile_home_hash"],
        "surface": row["surface"],
        "host_kind": host_kind,
        "role": row["role"],
        "status": row["status"],
        "binding_epoch": int(row["binding_epoch"]),
        "created_at": row["created_at"],
        "last_seen_at": row["last_seen_at"],
        "revoked_at": row["revoked_at"],
        "revoked_reason": row["revoked_reason"],
    }


class HostBindingService:
    def __init__(self, db: Any, config: Any = None) -> None:
        self.db = db
        self.config = config
        # Short-lived one-time codes live only in this AskMe daemon process.
        # Only the code hash is kept; the plaintext code is returned once to Panel.
        self._pending: dict[str, dict[str, Any]] = {}

    # ---- helpers ---------------------------------------------------------
    def _cleanup(self, now_dt: Any) -> None:
        expired = [
            key for key, entry in self._pending.items()
            if entry["expires_at"] <= now_dt
        ]
        for key in expired:
            self._pending.pop(key, None)

    def _friendly_name(self, row: Mapping[str, Any]) -> str:
        surface = row["surface"]
        if surface == "local":
            return "协作 Agent 本地会话"
        if surface == "messaging":
            return "协作 Agent Messaging"
        return f"协作 Agent · {surface}"

    def _friendly_name_key(self, row: Mapping[str, Any]) -> str:
        surface = row["surface"]
        if surface == "local":
            return "binding.friendly.local"
        if surface == "messaging":
            return "binding.friendly.messaging"
        return "binding.friendly.surface"

    def _active_primary(self, uow: UnitOfWork, task_id: str) -> Any:
        return uow.query_one(
            "SELECT * FROM host_bindings WHERE task_id=? AND role='PRIMARY' AND status='ACTIVE' "
            "ORDER BY binding_epoch DESC, created_at DESC LIMIT 1",
            (task_id,),
        )

    def _active_session_binding(
        self, uow: UnitOfWork, profile_name: str, session_key: str, *, exclude_id: str | None = None
    ) -> Any:
        return uow.query_one(
            "SELECT * FROM host_bindings WHERE profile_name=? AND session_key=? AND status='ACTIVE' "
            "AND id!=? ORDER BY created_at DESC LIMIT 1",
            (profile_name, session_key, exclude_id or ""),
        )

    def _revoke_in_tx(self, uow: UnitOfWork, binding: Mapping[str, Any], *, reason: str, now: str) -> None:
        binding_id = binding["id"]
        task_id = binding["task_id"]
        uow.execute(
            "UPDATE host_bindings SET status='REVOKED', revoked_at=?, revoked_reason=? "
            "WHERE id=? AND status!='REVOKED'",
            (now, reason[:256], binding_id),
        )
        # Cancel this binding's unfinished outbox projection; never touch COMPLETED rows.
        uow.execute(
            "UPDATE host_outbox SET status='CANCELLED', updated_at=? "
            "WHERE task_id=? AND status!='COMPLETED' AND "
            "(binding_id=? OR (binding_id IS NULL AND binding_epoch=?))",
            (now, task_id, binding_id, int(binding["binding_epoch"])),
        )
        # Un-injected claims return to the work-item retry pool; DELIVERED keeps its
        # own redelivery semantics; NEEDS_ATTENTION is explicitly preserved.
        uow.execute(
            "UPDATE work_items SET status='RETRYABLE', claimed_by_binding_id=NULL, claim_token_hash=NULL, "
            "claimed_at=NULL, lease_expires_at=NULL, available_at=?, updated_at=? "
            "WHERE task_id=? AND claimed_by_binding_id=? AND status='CLAIMED'",
            (now, now, task_id, binding_id),
        )

    def _outbox_payload(self, uow: UnitOfWork, work_item: Mapping[str, Any], task_id: str) -> dict[str, Any]:
        existing = uow.query_one(
            "SELECT payload_json FROM host_outbox WHERE work_item_id=? ORDER BY created_at DESC, id DESC LIMIT 1",
            (work_item["id"],),
        )
        if existing is not None:
            try:
                stored = json.loads(existing["payload_json"])
                if isinstance(stored, dict):
                    return stored
            except Exception:
                pass
        return {
            "work_item_id": work_item["id"],
            "work_item_kind": work_item["kind"],
            "task_id": task_id,
            "branch_id": work_item["branch_id"],
            "answer_id": work_item["answer_id"],
            "analysis_id": work_item["analysis_id"],
            "result_request_id": work_item["result_request_id"],
            "base_task_revision": int(work_item["base_task_revision"]),
            "base_graph_revision": int(work_item["base_graph_revision"]),
            "base_branch_revision": work_item["base_branch_revision"],
            "base_question_revision": work_item["base_question_revision"],
        }

    def _requeue_task_outbox(
        self, uow: UnitOfWork, *, task_id: str, binding_id: str, binding_epoch: int, now: str
    ) -> int:
        """Attach/re-project unfinished work to the new binding epoch.

        Existing unfinished work items get one outbox row for the new epoch; old
        epoch rows remain CANCELLED (or other historical status) untouched.
        """
        items = uow.query(
            "SELECT * FROM work_items WHERE task_id=? AND status NOT IN ('COMPLETED','CANCELLED','NEEDS_ATTENTION') "
            "ORDER BY created_at, id",
            (task_id,),
        )
        root = uow.query_one(
            "SELECT workspace_id FROM tasks WHERE id=?", (task_id,)
        )
        if root is None:
            raise TaskNotFoundError(f"task not found: {task_id}")
        for wi in items:
            event_type = {
                "ANALYSIS": "ANALYSIS_REQUESTED",
                "RESULT": "RESULT_REQUESTED",
                "OPENING": "OPENING_REQUESTED",
            }.get(wi["kind"], "ANALYSIS_REQUESTED")
            payload = self._outbox_payload(uow, wi, task_id)
            existing = uow.query_one(
                "SELECT * FROM host_outbox WHERE work_item_id=? AND binding_epoch=? "
                "ORDER BY created_at DESC, id DESC LIMIT 1",
                (wi["id"], int(binding_epoch)),
            )
            if existing is None:
                uow.execute(
                    "INSERT INTO host_outbox(id, event_id, task_id, branch_id, work_item_id, binding_id, binding_epoch, "
                    "event_type, payload_json, status, delivery_attempt_count, available_at, created_at, updated_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,'PENDING',?,?,?,?)",
                    (
                        new_id("outbox"), new_id("evt"), task_id, wi["branch_id"], wi["id"],
                        binding_id, int(binding_epoch), event_type,
                        json.dumps(payload, ensure_ascii=False, sort_keys=True),
                        int(wi["delivery_attempt_count"]), now, now, now,
                    ),
                )
            else:
                uow.execute(
                    "UPDATE host_outbox SET binding_id=?, status='PENDING', available_at=?, "
                    "delivery_attempt_count=?, updated_at=? WHERE id=? AND status!='CANCELLED'",
                    (binding_id, now, int(wi["delivery_attempt_count"]), now, existing["id"]),
                )
            uow.execute(
                "UPDATE work_items SET status='RETRYABLE', claimed_by_binding_id=NULL, claim_token_hash=NULL, "
                "claimed_at=NULL, lease_expires_at=NULL, available_at=?, redelivery_after=NULL, updated_at=? "
                "WHERE id=? AND status NOT IN ('COMPLETED','CANCELLED','NEEDS_ATTENTION')",
                (now, now, wi["id"]),
            )
        return len(items)

    # ---- one-time connect ------------------------------------------------
    def create_binding_request(
        self,
        workspace_id: str,
        task_id: str,
        *,
        ttl_seconds: int = BINDING_CODE_TTL_SECONDS,
        replace_existing: bool = False,
        now: Any = None,
    ) -> dict[str, Any]:
        uow = UnitOfWork(self.db)
        task = uow.query_one("SELECT * FROM tasks WHERE id=? AND workspace_id=? AND deleted_at IS NULL", (task_id, workspace_id))
        if task is None:
            raise TaskNotFoundError(f"task not found: {task_id}")
        now_dt = parse_iso(now) if isinstance(now, str) else (now or utcnow())
        if now_dt.tzinfo is None:
            from datetime import timezone
            now_dt = now_dt.replace(tzinfo=timezone.utc)
        self._cleanup(now_dt)
        with uow.transaction():
            existing = self._active_primary(uow, task_id)
            if existing is not None and not replace_existing:
                raise BindingConflictError(
                    "task already has an ACTIVE PRIMARY binding",
                    details={"task_id": task_id, "binding_epoch": int(existing["binding_epoch"])},
                )
        pretty, raw = _pretty_code()
        expires_dt = now_dt + timedelta(seconds=int(ttl_seconds))
        key = _hash_code(raw)
        self._pending[key] = {
            "workspace_id": workspace_id,
            "task_id": task_id,
            "created_at": now_dt,
            "expires_at": expires_dt,
            "replace_existing": bool(replace_existing),
            "used": False,
        }
        return {
            "code": pretty,
            "expires_at": iso(expires_dt),
            "ttl_seconds": int(ttl_seconds),
        }

    def bind_with_code(
        self,
        code: str,
        *,
        profile_name: str,
        profile_home_hash: str,
        session_key: str,
        session_id: str | None = None,
        surface: str,
        role: str = "PRIMARY",
        host_kind: str = "gateway",
        now: Any = None,
    ) -> dict[str, Any]:
        if not profile_name or not str(profile_name).strip():
            raise ValidationError("profile_name is required")
        if not profile_home_hash or len(str(profile_home_hash)) != 64:
            raise ValidationError("profile_home_hash must be a 64-char sha256 hex")
        if not session_key or len(str(session_key)) < 8:
            raise ValidationError("session_key is required")
        if surface not in ALLOWED_SURFACES:
            raise ValidationError(f"unsupported surface: {surface!r}")
        if host_kind not in ALLOWED_HOST_KINDS:
            raise ValidationError(f"unsupported host_kind: {host_kind!r}")
        if role not in ALLOWED_ROLES:
            raise ValidationError(f"unsupported role: {role!r}")
        now_dt = parse_iso(now) if isinstance(now, str) else (now or utcnow())
        if now_dt.tzinfo is None:
            from datetime import timezone
            now_dt = now_dt.replace(tzinfo=timezone.utc)
        when = iso(now_dt)
        self._cleanup(now_dt)
        key = _hash_code(code or "")
        pending = self._pending.get(key)
        if pending is None:
            raise BindingCodeError("binding code not found")
        if pending.get("used"):
            raise BindingCodeError("binding code already used")
        if pending["expires_at"] <= now_dt:
            self._pending.pop(key, None)
            raise BindingCodeError("binding code expired")

        uow = UnitOfWork(self.db)
        with uow.transaction():
            task = uow.query_one(
                "SELECT * FROM tasks WHERE id=? AND workspace_id=? AND deleted_at IS NULL",
                (pending["task_id"], pending["workspace_id"]),
            )
            if task is None:
                raise TaskNotFoundError(f"task not found: {pending['task_id']}")
            open_primaries = uow.query(
                "SELECT * FROM host_bindings WHERE task_id=? AND role='PRIMARY' "
                "AND status IN ('ACTIVE','STALE') ORDER BY binding_epoch DESC, created_at DESC",
                (task["id"],),
            )
            existing = next((r for r in open_primaries if r["status"] == "ACTIVE"), None)
            existing_epoch = uow.query_one(
                "SELECT COALESCE(MAX(binding_epoch), 0) AS m FROM host_bindings WHERE task_id=?",
                (task["id"],),
            )["m"]
            if existing is not None and not pending.get("replace_existing"):
                raise BindingConflictError(
                    "task already has an ACTIVE PRIMARY binding",
                    details={"task_id": task["id"], "binding_epoch": int(existing["binding_epoch"])},
                )
            if role != "PRIMARY":
                # One-time connect is for the PRIMARY session; role-specific worker
                # bindings are an explicit future flow, not an implicit bypass.
                raise ValidationError("one-time binding code creates a PRIMARY binding")
            # Supersede stale/revoked-by-reconnect bindings as well as an explicitly
            # replaced ACTIVE binding; always cancel old-epoch outbox rows so no
            # orphan PENDING projection survives a reconnect.
            for prior in open_primaries:
                if prior["status"] == "ACTIVE":
                    self._revoke_in_tx(uow, prior, reason="REPLACED", now=when)
                elif prior["status"] == "STALE":
                    self._revoke_in_tx(uow, prior, reason="SUPERSEDED", now=when)
            binding_epoch = int(existing_epoch) + 1
            binding_id = new_id("bind")
            metadata = {"source": "askme-connect", "host_kind": host_kind}
            uow.execute(
                "INSERT INTO host_bindings(id, workspace_id, task_id, profile_name, profile_home_hash, "
                "session_key, session_id, surface, role, status, binding_epoch, created_at, last_seen_at, "
                "revoked_at, revoked_reason, metadata_json) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,?)",
                (
                    binding_id, task["workspace_id"], task["id"], profile_name, profile_home_hash,
                    session_key, session_id, surface, role, "ACTIVE", binding_epoch,
                    when, when, json.dumps(metadata, ensure_ascii=False, sort_keys=True),
                ),
            )
            pending["used"] = True
            self._pending.pop(key, None)
            self._requeue_task_outbox(
                uow, task_id=task["id"], binding_id=binding_id,
                binding_epoch=binding_epoch, now=when,
            )
            row = uow.query_one("SELECT * FROM host_bindings WHERE id=?", (binding_id,))
            return binding_view(row)

    def heartbeat(
        self,
        binding_id: str,
        *,
        profile_name: str | None = None,
        profile_home_hash: str | None = None,
        session_key: str | None = None,
        surface: str | None = None,
        now: Any = None,
    ) -> dict[str, Any]:
        when = iso(parse_iso(now) if isinstance(now, str) else (now or utcnow()))
        uow = UnitOfWork(self.db)
        with uow.transaction():
            row = uow.query_one("SELECT * FROM host_bindings WHERE id=?", (binding_id,))
            if row is None:
                raise BindingNotActiveError("binding not found")
            if row["status"] != "ACTIVE":
                raise BindingNotActiveError(f"binding status is {row['status']}")
            mismatch = (
                (profile_name is not None and profile_name != row["profile_name"])
                or (profile_home_hash is not None and profile_home_hash != row["profile_home_hash"])
                or (session_key is not None and session_key != row["session_key"])
                or (surface is not None and surface != row["surface"])
            )
            if mismatch:
                uow.execute(
                    "UPDATE host_bindings SET status='STALE', revoked_reason=?, last_seen_at=? WHERE id=?",
                    ("CONTEXT_MISMATCH", when, binding_id),
                )
            else:
                uow.execute("UPDATE host_bindings SET last_seen_at=? WHERE id=?", (when, binding_id))
                row = uow.query_one("SELECT * FROM host_bindings WHERE id=?", (binding_id,))
                return binding_view(row)
        raise BindingNotActiveError("binding context no longer matches; marked STALE")

    def mark_stale(self, binding_id: str, *, reason: str = "TARGET_SESSION_NOT_LIVE", now: Any = None) -> dict[str, Any]:
        when = iso(parse_iso(now) if isinstance(now, str) else (now or utcnow()))
        uow = UnitOfWork(self.db)
        with uow.transaction():
            row = uow.query_one("SELECT * FROM host_bindings WHERE id=?", (binding_id,))
            if row is None:
                raise BindingNotActiveError("binding not found")
            if row["status"] == "REVOKED":
                return binding_view(row)
            if row["status"] != "STALE":
                uow.execute(
                    "UPDATE host_bindings SET status='STALE', revoked_reason=?, last_seen_at=? WHERE id=?",
                    (reason[:256], when, binding_id),
                )
            updated = uow.query_one("SELECT * FROM host_bindings WHERE id=?", (binding_id,))
            return binding_view(updated)

    def reap_expired_bindings(self, *, now: Any = None) -> int:
        now_dt = parse_iso(now) if isinstance(now, str) else (now or utcnow())
        if now_dt.tzinfo is None:
            from datetime import timezone
            now_dt = now_dt.replace(tzinfo=timezone.utc)
        cutoff = now_dt - timedelta(seconds=BINDING_STALE_AFTER_SECONDS)
        when = iso(now_dt)
        uow = UnitOfWork(self.db)
        count = 0
        with uow.transaction():
            rows = uow.query("SELECT * FROM host_bindings WHERE status='ACTIVE'")
            for row in rows:
                try:
                    meta = json.loads(row["metadata_json"] or "{}")
                    if isinstance(meta, dict) and meta.get("host_kind") in GENERIC_HOST_KINDS:
                        # Generic MCP hosts (Claude Code / Codex / other agents) are pull-based:
                        # they may legitimately stay idle for hours between panel answers.
                        continue
                except Exception:
                    pass
                raw = row["last_seen_at"] or row["created_at"]
                try:
                    seen = parse_iso(raw)
                    if seen.tzinfo is None:
                        from datetime import timezone
                        seen = seen.replace(tzinfo=timezone.utc)
                except Exception:
                    seen = None
                if seen is not None and seen <= cutoff:
                    uow.execute(
                        "UPDATE host_bindings SET status='STALE', revoked_reason=?, last_seen_at=? WHERE id=?",
                        ("HEARTBEAT_TIMEOUT", when, row["id"]),
                    )
                    count += 1
        return count

    def revoke_binding(self, binding_id: str, *, reason: str = "USER_REVOKED", now: Any = None) -> dict[str, Any]:
        when = iso(parse_iso(now) if isinstance(now, str) else (now or utcnow()))
        uow = UnitOfWork(self.db)
        with uow.transaction():
            row = uow.query_one("SELECT * FROM host_bindings WHERE id=?", (binding_id,))
            if row is None:
                raise BindingNotActiveError("binding not found")
            if row["status"] != "REVOKED":
                self._revoke_in_tx(uow, row, reason=reason, now=when)
            updated = uow.query_one("SELECT * FROM host_bindings WHERE id=?", (binding_id,))
            return binding_view(updated)

    def revoke_active_for_task(self, task_id: str, *, reason: str = "USER_REVOKED", now: Any = None) -> dict[str, Any] | None:
        when = iso(parse_iso(now) if isinstance(now, str) else (now or utcnow()))
        uow = UnitOfWork(self.db)
        with uow.transaction():
            row = self._active_primary(uow, task_id)
            if row is None:
                return None
            self._revoke_in_tx(uow, row, reason=reason, now=when)
            return binding_view(uow.query_one("SELECT * FROM host_bindings WHERE id=?", (row["id"],)))

    # ---- reads / Panel-safe status --------------------------------------
    def list_bindings(self, *, task_id: str | None = None) -> list[dict[str, Any]]:
        uow = UnitOfWork(self.db)
        if task_id:
            rows = uow.query(
                "SELECT * FROM host_bindings WHERE task_id=? ORDER BY binding_epoch DESC, created_at DESC",
                (task_id,),
            )
        else:
            rows = uow.query("SELECT * FROM host_bindings ORDER BY created_at DESC")
        return [binding_view(r) for r in rows]

    def active_bindings_for_host(
        self, *, host_kind: str | None = None, session_key: str | None = None,
        profile_name: str | None = None,
    ) -> list[dict[str, Any]]:
        """Active bindings for a generic MCP host session (no Hermes heartbeat needed)."""
        uow = UnitOfWork(self.db)
        rows = uow.query("SELECT * FROM host_bindings WHERE status='ACTIVE' ORDER BY created_at, id")
        out: list[dict[str, Any]] = []
        for row in rows:
            view = binding_view(row)
            if host_kind and view.get("host_kind") != host_kind:
                continue
            if session_key and row["session_key"] != session_key:
                continue
            if profile_name and row["profile_name"] != profile_name:
                continue
            view["session_key"] = row["session_key"]
            view["session_id"] = row["session_id"]
            out.append(view)
        return out

    def touch_binding(self, binding_id: str, *, now: Any = None) -> None:
        when = iso(parse_iso(now) if isinstance(now, str) else (now or utcnow()))
        uow = UnitOfWork(self.db)
        with uow.transaction():
            uow.execute(
                "UPDATE host_bindings SET last_seen_at=? WHERE id=? AND status='ACTIVE'",
                (when, binding_id),
            )

    def active_binding_for_task(self, task_id: str) -> Any:
        uow = UnitOfWork(self.db)
        return self._active_primary(uow, task_id)

    # ---- auto-connect offers (Panel launched from a host Agent; no matching code) ----
    def create_auto_connect_offer(
        self,
        *,
        profile_name: str,
        profile_home_hash: str,
        session_key: str,
        session_id: str | None,
        surface: str,
        host_kind: str,
        ttl_seconds: int = BINDING_CODE_TTL_SECONDS,
        now: Any = None,
    ) -> dict[str, Any]:
        if not profile_name or not str(profile_name).strip():
            raise ValidationError("profile_name is required")
        if not profile_home_hash or len(str(profile_home_hash)) != 64:
            raise ValidationError("profile_home_hash must be a 64-char sha256 hex")
        if not session_key or len(str(session_key)) < 8:
            raise ValidationError("session_key is required")
        if surface not in ALLOWED_SURFACES:
            raise ValidationError(f"unsupported surface: {surface!r}")
        if host_kind not in ALLOWED_HOST_KINDS:
            raise ValidationError(f"unsupported host_kind: {host_kind!r}")
        now_dt = parse_iso(now) if isinstance(now, str) else (now or utcnow())
        if now_dt.tzinfo is None:
            from datetime import timezone
            now_dt = now_dt.replace(tzinfo=timezone.utc)
        when = iso(now_dt)
        expires = iso(now_dt + timedelta(seconds=min(max(int(ttl_seconds), 15), 600)))
        offer_id = new_id("acoff")
        uow = UnitOfWork(self.db)
        with uow.transaction():
            uow.execute(
                "INSERT INTO host_auto_connect_offers(id, profile_name, profile_home_hash, session_key, "
                "session_id, surface, host_kind, expires_at, used_at, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,NULL,?)",
                (offer_id, profile_name, profile_home_hash, session_key, session_id, surface,
                 host_kind, expires, when),
            )
        return {"offer_id": offer_id, "expires_at": expires, "ttl_seconds": min(max(int(ttl_seconds), 15), 600)}

    def list_active_for_profile(
        self, *, profile_name: str, profile_home_hash: str, host_kind: str,
    ) -> list[dict[str, Any]]:
        self.reap_expired_bindings()
        uow = UnitOfWork(self.db)
        rows = list(uow.query(
            "SELECT * FROM host_bindings WHERE profile_home_hash=? AND status='ACTIVE' "
            "ORDER BY created_at DESC",
            (profile_home_hash,),
        ))
        out: list[dict[str, Any]] = []
        for row in rows:
            # profile_home_hash is the stable identity. A gateway poller thread may
            # report profile_name "default" because its ambient HERMES_HOME differs
            # from the profile that owns the plugin; do not drop the binding for that.
            if row["profile_name"] != profile_name and profile_name not in ("", "default"):
                continue
            view = binding_view(row)
            if view.get("host_kind") != host_kind:
                continue
            # Internal API only (agent token); plugin needs the durable route to inject.
            view["session_key"] = row["session_key"]
            view["session_id"] = row["session_id"]
            out.append(view)
        return out

    def offer_for_offer_id(self, offer_id: str) -> Any:
        uow = UnitOfWork(self.db)
        return uow.query_one("SELECT * FROM host_auto_connect_offers WHERE id=?", (offer_id,))

    def binding_status_for_panel(self, task_id: str, *, now: Any = None) -> dict[str, Any]:
        self.reap_expired_bindings(now=now)
        uow = UnitOfWork(self.db)
        row = uow.query_one(
            "SELECT * FROM host_bindings WHERE task_id=? ORDER BY binding_epoch DESC, created_at DESC LIMIT 1",
            (task_id,),
        )
        if row is None:
            return {
                "connected": False, "status": "disconnected", "friendly_name": None,
                "needs_reconnect": False, "updated_at": None,
            }
        if row["status"] == "ACTIVE":
            return {
                "connected": True, "status": "connected",
                "friendly_name": self._friendly_name(row),
                "friendly_name_key": self._friendly_name_key(row),
                "surface": row["surface"],
                "needs_reconnect": False, "updated_at": row["last_seen_at"],
            }
        if row["status"] == "STALE":
            return {
                "connected": False, "status": "stale",
                "friendly_name": self._friendly_name(row),
                "friendly_name_key": self._friendly_name_key(row),
                "surface": row["surface"],
                "needs_reconnect": True, "updated_at": row["last_seen_at"],
            }
        return {
            "connected": False, "status": "expired" if row["status"] == "EXPIRED" else "disconnected",
            "friendly_name": None, "needs_reconnect": False, "updated_at": row["revoked_at"] or row["last_seen_at"],
        }

    def require_active_binding(self, binding_id: str, *, now: Any = None) -> Any:
        self.reap_expired_bindings(now=now)
        uow = UnitOfWork(self.db)
        row = uow.query_one("SELECT * FROM host_bindings WHERE id=?", (binding_id,))
        if row is None or row["status"] != "ACTIVE":
            raise BindingNotActiveError(
                "binding is missing or not ACTIVE",
                details={"binding_id": binding_id, "status": row["status"] if row is not None else None},
            )
        return row
