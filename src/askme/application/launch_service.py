"""Panel launch tickets (P2-04 B9 + 0.2): short-lived one-time fragment tickets.

A launch can open the Panel home (no task yet) so the user chooses to start a new
task or continue an existing one. When the launch was triggered by a host Agent tool
call, the plugin first registers an auto-connect offer; the ticket carries it so
the Panel can bind whichever task the user picks without a matching code.
"""

from __future__ import annotations

import os
import subprocess
import sys
import webbrowser
from datetime import timedelta
from typing import Any, Callable

from ..adapters.http.security import sha256_hex
from ..errors import TaskNotFoundError, ValidationError, WorkspaceNotFoundError
from ..ids import new_id, token_urlsafe
from ..timeutil import now_iso, utcnow
from .tx import UnitOfWork

LAUNCH_TICKET_TTL_SECONDS = 120


def _utc_plus(seconds: int) -> str:
    dt = utcnow() + timedelta(seconds=seconds)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def open_url_in_browser(url: str, *, opener: Callable[[str], Any] | None = None) -> bool:
    """Open an AskMe Panel URL in the system default browser (not an embedded host pane)."""
    try:
        if opener is not None:
            opener(url)
            return True
        if os.name == "nt":
            os.startfile(url)  # type: ignore[attr-defined]
            return True
        if sys.platform == "darwin":
            subprocess.Popen(["open", url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
        return bool(webbrowser.open(url, new=2))
    except Exception:
        try:
            return bool(webbrowser.open(url, new=2))
        except Exception:
            return False


def open_panel_in_browser(
    db: Any,
    config: Any,
    *,
    workspace_id: str | None = None,
    task_id: str | None = None,
    purpose: str | None = None,
    opener: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    result = create_panel_launch(
        db, config, workspace_id=workspace_id, task_id=task_id, purpose=purpose,
    )
    result["opened"] = open_url_in_browser(result["launch_url"], opener=opener)
    return result


def create_panel_launch(
    db: Any,
    config: Any,
    *,
    workspace_id: str | None = None,
    task_id: str | None = None,
    purpose: str | None = None,
    ttl_seconds: int = LAUNCH_TICKET_TTL_SECONDS,
    offer_id: str | None = None,
) -> dict[str, Any]:
    uow = UnitOfWork(db)
    ws_id = workspace_id
    target_task_id: str | None = None
    if task_id:
        task = uow.query_one("SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,))
        if task is None:
            raise TaskNotFoundError(f"task not found: {task_id}")
        if workspace_id and task["workspace_id"] != workspace_id:
            ws = uow.query_one("SELECT 1 FROM workspaces WHERE id=? AND deleted_at IS NULL", (workspace_id,))
            if ws is None:
                raise WorkspaceNotFoundError(f"workspace not found: {workspace_id}")
            raise TaskNotFoundError(f"task not found: {task_id}")
        ws_id = task["workspace_id"]
        target_task_id = task_id
        purpose = purpose or "OPEN_TASK"
        if purpose not in ("OPEN_TASK", "OPEN_PANEL"):
            raise ValidationError("unsupported launch purpose")
    else:
        if workspace_id:
            raise ValidationError("workspace_id requires task_id; omit both to open the Panel home")
        purpose = "OPEN_PANEL"

    ticket = token_urlsafe(32)
    ticket_hash = sha256_hex(ticket)
    now = now_iso()
    ttl = min(max(int(ttl_seconds), 15), 600)
    expires = _utc_plus(ttl)
    with uow.transaction():
        if offer_id:
            offer = uow.query_one(
                "SELECT * FROM host_auto_connect_offers WHERE id=? AND used_at IS NULL AND expires_at > ?",
                (offer_id, now),
            )
        else:
            offer = uow.query_one(
                "SELECT * FROM host_auto_connect_offers WHERE used_at IS NULL AND expires_at > ? "
                "ORDER BY created_at DESC, id DESC LIMIT 1",
                (now,),
            )
        offer_id = offer["id"] if offer is not None else None
        if offer_id is not None:
            cur = uow.execute(
                "UPDATE host_auto_connect_offers SET used_at=? WHERE id=? AND used_at IS NULL",
                (now, offer_id),
            )
            if getattr(cur, "rowcount", 1) != 1:
                offer_id = None
        uow.execute(
            "INSERT INTO panel_launch_tickets(id, task_id, ticket_hash, purpose, host_offer_id, "
            "expires_at, used_at, used_by_panel_session_id, created_at) "
            "VALUES (?,?,?,?,?,?,NULL,NULL,?)",
            (new_id("plt"), target_task_id, ticket_hash, purpose, offer_id, expires, now),
        )
    host = config.get("server.host") or "127.0.0.1"
    if host in ("0.0.0.0", "::"):
        host = "127.0.0.1"
    port = int(config.get("server.port"))
    fragment = f"launch={ticket}" + (f"&task={target_task_id}" if target_task_id else "")
    url = f"http://{host}:{port}/#{fragment}"
    return {
        "launch_url": url,
        "task_id": target_task_id,
        "workspace_id": ws_id,
        "purpose": purpose,
        "auto_connect_available": bool(offer_id),
        "expires_at": expires,
        "ttl_seconds": ttl,
    }
