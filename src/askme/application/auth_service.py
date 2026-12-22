"""Local authentication: runtime tokens, pairing codes, Panel sessions."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from typing import Any

from ..adapters.http.security import (
    SESSION_COOKIE,
    constant_time_equal,
    file_mode_private,
    make_session_cookie,
    new_secret,
    sha256_hex,
)
from ..errors import AuthError, PairingCodeError, SessionInvalidError
from ..ids import new_id
from ..timeutil import now_iso, utcnow

PAIRING_TTL_SECONDS = 300
SESSION_TTL_SECONDS = 12 * 3600


def _utc_plus(seconds: int) -> str:
    dt = utcnow() + timedelta(seconds=seconds)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


class AuthService:
    def __init__(self, db: Any, runtime_dir: Path) -> None:
        self.db = db
        self.runtime_dir = Path(runtime_dir)

    # ---- runtime tokens (never stored in config/logs/DB) ----
    def _ensure_token(self, name: str) -> str:
        self.runtime_dir.mkdir(parents=True, exist_ok=True)
        path = self.runtime_dir / f"{name}.token"
        if path.exists():
            token = path.read_text(encoding="utf-8").strip()
            if token:
                return token
        token = new_secret(32)
        path.write_text(token, encoding="utf-8")
        file_mode_private(path)
        return token

    def ensure_tokens(self) -> dict[str, str]:
        return {"agent": self._ensure_token("agent"), "cli": self._ensure_token("cli")}

    def get_agent_token(self) -> str:
        return self._ensure_token("agent")

    def get_cli_token(self) -> str:
        return self._ensure_token("cli")

    def authenticate_bearer(self, token: str | None) -> dict[str, Any]:
        if not token:
            raise AuthError("missing bearer token")
        if constant_time_equal(token, self.get_agent_token()):
            return {
                "actor_type": "HOST_AGENT", "source_channel": "mcp",
                "actor_id": "agent", "token_kind": "agent",
            }
        if constant_time_equal(token, self.get_cli_token()):
            return {
                "actor_type": "CLI_USER", "source_channel": "cli",
                "actor_id": "cli", "token_kind": "cli",
            }
        raise AuthError("invalid bearer token")

    # ---- pairing ----
    def create_pairing_code(self, *, ttl_seconds: int = PAIRING_TTL_SECONDS) -> dict[str, Any]:
        code = new_secret(12).replace("-", "").replace("_", "")[:12].upper()
        # group for readability: XXXX-XXXX-XXXX
        pretty = f"{code[0:4]}-{code[4:8]}-{code[8:12]}"
        pc_id = new_id("pc")
        now = now_iso()
        expires = _utc_plus(ttl_seconds)
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO pairing_codes(id, code_hash, created_at, expires_at) VALUES (?,?,?,?)",
                (pc_id, sha256_hex(code), now, expires),
            )
        return {"pairing_code_id": pc_id, "code": pretty, "expires_at": expires}

    def pair(self, code: str, *, label: str | None = "panel", ttl_seconds: int = SESSION_TTL_SECONDS) -> dict[str, Any]:
        normalized = (code or "").strip().replace("-", "").replace(" ", "").upper()
        if not normalized:
            raise PairingCodeError("pairing code is required")
        code_hash = sha256_hex(normalized)
        now = now_iso()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM pairing_codes WHERE code_hash=? ORDER BY created_at DESC LIMIT 1", (code_hash,)
            ).fetchone()
            if row is None:
                raise PairingCodeError("pairing code not found")
            if row["used_at"] is not None:
                raise PairingCodeError("pairing code already used")
            if str(row["expires_at"]) <= now:
                raise PairingCodeError("pairing code expired")
            session_id = new_id("psess")
            token = new_secret(32)
            csrf = new_secret(24)
            expires = _utc_plus(ttl_seconds)
            conn.execute(
                "INSERT INTO panel_sessions(id, token_hash, csrf_token_hash, label, created_at, expires_at, last_seen_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (session_id, sha256_hex(token), sha256_hex(csrf), label, now, expires, now),
            )
            cur = conn.execute(
                "UPDATE pairing_codes SET used_at=?, used_by_session_id=? WHERE id=? AND used_at IS NULL",
                (now, session_id, row["id"]),
            )
            if cur.rowcount != 1:
                raise PairingCodeError("pairing code already used")
        return {
            "session_id": session_id,
            "session_token": token,
            "csrf_token": csrf,
            "expires_at": expires,
            "cookie": make_session_cookie(token, max_age=ttl_seconds),
        }

    # ---- local Panel sessions (standalone localhost web app; no pairing code) ----
    def create_local_session(self, *, label: str = "panel-local", ttl_seconds: int = SESSION_TTL_SECONDS) -> dict[str, Any]:
        now = now_iso()
        session_id = new_id("psess")
        token = new_secret(32)
        csrf = new_secret(24)
        expires = _utc_plus(ttl_seconds)
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO panel_sessions(id, token_hash, csrf_token_hash, label, created_at, expires_at, last_seen_at) "
                "VALUES (?,?,?,?,?,?,?)",
                (session_id, sha256_hex(token), sha256_hex(csrf), label, now, expires, now),
            )
        return {
            "session_id": session_id,
            "session_token": token,
            "csrf_token": csrf,
            "expires_at": expires,
            "cookie": make_session_cookie(token, max_age=ttl_seconds),
        }

    # ---- launch ticket exchange (B9 Panel-first) ----
    def exchange_launch_ticket(self, ticket: str, *, ttl_seconds: int = SESSION_TTL_SECONDS) -> dict[str, Any]:
        raw = (ticket or "").strip()
        if not raw:
            raise AuthError("launch ticket is required")
        ticket_hash = sha256_hex(raw)
        now = now_iso()
        with self.db.transaction() as conn:
            row = conn.execute(
                "SELECT * FROM panel_launch_tickets WHERE ticket_hash=? ORDER BY created_at DESC LIMIT 1",
                (ticket_hash,),
            ).fetchone()
            if row is None:
                raise AuthError("launch ticket not found")
            if row["used_at"] is not None:
                raise AuthError("launch ticket already used")
            if str(row["expires_at"]) <= now:
                raise AuthError("launch ticket expired")
            task_id = row["task_id"]
            if task_id:
                task = conn.execute(
                    "SELECT id, workspace_id FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,)
                ).fetchone()
                if task is None:
                    raise AuthError("launch ticket task is no longer available")
                task_out = task["id"]
                workspace_out = task["workspace_id"]
            else:
                task_out = None
                workspace_out = None
            offer_id = row["host_offer_id"] if "host_offer_id" in row.keys() else None
            session_id = new_id("psess")
            token = new_secret(32)
            csrf = new_secret(24)
            expires = _utc_plus(ttl_seconds)
            conn.execute(
                "INSERT INTO panel_sessions(id, token_hash, csrf_token_hash, label, created_at, expires_at, "
                "last_seen_at, launch_host_offer_id) VALUES (?,?,?,?,?,?,?,?)",
                (session_id, sha256_hex(token), sha256_hex(csrf), "panel-launch", now, expires, now, offer_id),
            )
            cur = conn.execute(
                "UPDATE panel_launch_tickets SET used_at=?, used_by_panel_session_id=? "
                "WHERE id=? AND used_at IS NULL",
                (now, session_id, row["id"]),
            )
            if cur.rowcount != 1:
                raise AuthError("launch ticket already used")
        return {
            "session_id": session_id,
            "session_token": token,
            "csrf_token": csrf,
            "expires_at": expires,
            "cookie": make_session_cookie(token, max_age=ttl_seconds),
            "task_id": task_out,
            "workspace_id": workspace_out,
            "auto_connect_available": bool(offer_id),
        }

    # ---- sessions ----
    def validate_session(self, session_token: str | None) -> dict[str, Any]:
        if not session_token:
            raise SessionInvalidError("missing session")
        now = now_iso()
        token_hash = sha256_hex(session_token)
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM panel_sessions WHERE token_hash=?", (token_hash,)).fetchone()
            if row is None or row["revoked_at"] is not None:
                raise SessionInvalidError("session invalid or revoked")
            if str(row["expires_at"]) <= now:
                raise SessionInvalidError("session expired")
            conn.execute("UPDATE panel_sessions SET last_seen_at=? WHERE id=?", (now, row["id"]))
        return {
            "session_id": row["id"],
            "csrf_token_hash": row["csrf_token_hash"],
            "actor_type": "PANEL_USER",
            "source_channel": "panel",
            "actor_id": row["id"],
            "auto_connect_available": bool(
                "launch_host_offer_id" in row.keys() and row["launch_host_offer_id"]
            ),
        }

    def rotate_csrf(self, session_id: str) -> str:
        csrf = new_secret(24)
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE panel_sessions SET csrf_token_hash=? WHERE id=?", (sha256_hex(csrf), session_id)
            )
        return csrf

    def revoke_session(self, session_id: str) -> bool:
        now = now_iso()
        with self.db.transaction() as conn:
            cur = conn.execute(
                "UPDATE panel_sessions SET revoked_at=? WHERE id=? AND revoked_at IS NULL", (now, session_id)
            )
            return cur.rowcount == 1

    def revoke_all_sessions(self) -> int:
        now = now_iso()
        with self.db.transaction() as conn:
            cur = conn.execute(
                "UPDATE panel_sessions SET revoked_at=? WHERE revoked_at IS NULL", (now,)
            )
            return int(cur.rowcount)

    def list_sessions(self) -> list[dict[str, Any]]:
        rows = self.db.query("SELECT id, label, created_at, expires_at, last_seen_at, revoked_at FROM panel_sessions")
        return [dict(r) for r in rows]
