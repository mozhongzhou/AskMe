"""In-memory panel-mode leases.

A panel is interactive only while at least one live AskMe host session holds a
non-expired lease. The Hermes plugin activates a lease on `/askme`, renews it
from its poller, and deactivates it on `/askme-exit`. If the host disappears,
leases expire so the workbench locks instead of accepting answers nobody will
answer.
"""

from __future__ import annotations

import secrets
import threading
import time


DEFAULT_TTL_SECONDS = 20.0


class PanelModeRegistry:
    def __init__(self, *, ttl_seconds: float = DEFAULT_TTL_SECONDS, clock=time.time):
        self.ttl_seconds = float(ttl_seconds)
        self._clock = clock
        self._lock = threading.RLock()
        self._modes: dict[str, dict] = {}

    def _now(self) -> float:
        return float(self._clock())

    def _purge(self, now: float) -> None:
        expired = [mid for mid, rec in self._modes.items() if rec["expires_at"] <= now]
        for mid in expired:
            self._modes.pop(mid, None)

    def activate(
        self,
        *,
        mode_id: str | None = None,
        ttl_seconds: float | None = None,
        label: str = "",
        session_id: str = "",
    ) -> dict:
        now = self._now()
        ttl = max(1.0, float(ttl_seconds if ttl_seconds is not None else self.ttl_seconds))
        with self._lock:
            self._purge(now)
            mid = mode_id or f"pm_{secrets.token_hex(16)}"
            self._modes[mid] = {
                "expires_at": now + ttl,
                "label": str(label or "")[:160],
                "session_id": str(session_id or "")[:200],
            }
        return {"ok": True, "mode_id": mid, "ttl_seconds": ttl, "expires_at": now + ttl}

    def heartbeat(self, mode_ids: list[str], *, ttl_seconds: float | None = None) -> dict:
        now = self._now()
        ttl = max(1.0, float(ttl_seconds if ttl_seconds is not None else self.ttl_seconds))
        ids = [str(mid) for mid in mode_ids if isinstance(mid, str) and 3 <= len(mid) <= 80]
        valid: list[str] = []
        with self._lock:
            self._purge(now)
            for mid in ids:
                rec = self._modes.get(mid)
                if rec is None:
                    # A lease that was explicitly deactivated must not be resurrected
                    # by a stale poller heartbeat.
                    continue
                rec["expires_at"] = now + ttl
                valid.append(mid)
            return {"ok": True, "valid_mode_ids": valid, **self._status_locked(now)}

    def deactivate(self, mode_id: str | None = None, *, all_sessions: bool = False) -> dict:
        now = self._now()
        with self._lock:
            self._purge(now)
            if all_sessions:
                self._modes.clear()
            elif mode_id:
                self._modes.pop(str(mode_id), None)
            return {"ok": True, **self._status_locked(now)}

    def deactivate_by_session(self, session_id: str) -> dict:
        """Deactivate all leases owned by one generic host session_key."""
        now = self._now()
        sid = str(session_id or "")
        with self._lock:
            self._purge(now)
            if sid:
                for mid in [m for m, rec in self._modes.items() if rec.get("session_id") == sid]:
                    self._modes.pop(mid, None)
            return {"ok": True, **self._status_locked(now)}

    def status(self) -> dict:
        now = self._now()
        with self._lock:
            self._purge(now)
            return self._status_locked(now)

    def internal_status(self, *, label: str | None = None) -> dict:
        """Agent-facing view: includes session ids so pollers can heartbeat/sync."""
        now = self._now()
        with self._lock:
            self._purge(now)
            sessions = []
            for mid, rec in self._modes.items():
                if label is not None and rec.get("label", "") != label:
                    continue
                sessions.append({
                    "mode_id": mid,
                    "session_id": rec.get("session_id", ""),
                    "label": rec.get("label", ""),
                    "expires_at": rec.get("expires_at"),
                })
            return {"ok": True, "sessions": sessions, **self._status_locked(now)}

    def is_active(self) -> bool:
        return bool(self.status()["active"])

    def _status_locked(self, now: float) -> dict:
        expires = [rec["expires_at"] for rec in self._modes.values()]
        return {
            "active": bool(expires),
            "active_sessions": len(expires),
            "expires_at": max(expires) if expires else None,
            "ttl_seconds": self.ttl_seconds,
        }
