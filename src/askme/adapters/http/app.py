"""FastAPI daemon application: health, Panel API/static UI, auth, confirmations."""

from __future__ import annotations

import asyncio
import logging
import os

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response

from ... import __version__
from ...application.answers_service import AnswerService
from ...application.auth_service import AuthService
from ...application.branches_service import (
    list_branches,
    multi_branch_enabled,
    reconcile_task_compat_mode,
)
from ...application.candidates_service import CandidateService
from ...application.confirmation_service import ConfirmationService
from ...application.context_assembler import ContextAssembler
from ...application.graph_projection import build_task_graph
from ...application.host_binding_service import HostBindingService
from ...application.host_delivery_service import HostDeliveryService
from ...application.host_outbox_service import HostOutboxService
from ...application.panel_mode_service import PanelModeRegistry
from ...application.results_service import ResultService
from ...application.revisions import bump_graph_revision
from ...application.tasks_service import TaskService, get_turn, task_full_view, task_summary, load_task_settings, question_view
from ...application.tx import UnitOfWork
from ...config import Config
from ...errors import (
    AskMeError,
    AuthError,
    ConfirmationRequiredError,
    CsrfError,
    ForbiddenError,
    HostForbiddenError,
    OriginForbiddenError,
    ValidationError,
    i18n_details,
)
from ...ids import new_id, token_hex
from ...timeutil import now_iso
from ..mcp import envelopes as mcp_envelopes
from ..mcp.schemas import validate_tool_input
from . import security

WEB_DIR = Path(__file__).resolve().parents[2] / "web"

_PANEL_MODE_MCP_TOOLS = frozenset({
    "askme_list_workspaces", "askme_list_tasks", "askme_get_task",
    "askme_get_turn_context", "askme_get_result_context",
    "askme_commit_initial_candidates", "askme_commit_analysis", "askme_commit_result",
    "askme_host_open_panel", "askme_host_next_work_item", "askme_host_close_panel",
})

_PANEL_ANSWER_FIELDS = frozenset({
    "schema_version", "idempotency_key", "expected_revision", "question_id",
    "exit_kind", "raw_text", "selected_option_index", "supersedes_answer_id",
    "workspace_id", "task_id",
})

STATUS_BY_CODE = {
    "SCHEMA_VIOLATION": 400,
    "CONFIG_INVALID": 400,
    "IDEMPOTENCY_CONFLICT": 409,
    "STALE_REVISION": 409,
    "ANALYSIS_PENDING": 409,
    "INVALID_STATE_TRANSITION": 409,
    "CONFIRMATION_REQUIRED": 409,
    "CONFIRMATION_INVALID": 409,
    "EVIDENCE_NOT_AVAILABLE": 422,
    "REFERENCE_RESOLUTION_FAILED": 422,
    "ANALYSIS_SCHEMA_INVALID": 422,
    "ANALYSIS_DOMAIN_INVALID": 422,
    "UNAUTHORIZED": 401,
    "PAIRING_CODE_INVALID": 401,
    "SESSION_INVALID": 401,
    "CSRF_INVALID": 403,
    "ORIGIN_FORBIDDEN": 403,
    "HOST_FORBIDDEN": 403,
    "FORBIDDEN": 403,
    "BINDING_CONFLICT": 409,
    "BINDING_NOT_ACTIVE": 409,
    "BINDING_CODE_INVALID": 400,
    "WORK_ITEM_CANCELLED": 409,
    "WORK_ITEM_INVALID": 400,
    "LEGACY_READ_ONLY": 409,
    "MULTI_BRANCH_DISABLED": 409,
    "RESULT_BARRIER_PENDING": 409,
    "STALE_RESULT_BASE": 409,
    "STALE_REFERENCE": 409,
    "RESULT_INVALID": 400,
    "ASKME_SESSION_INACTIVE": 423,
}


def _status_for(err: AskMeError) -> int:
    if err.code in STATUS_BY_CODE:
        return STATUS_BY_CODE[err.code]
    if err.code == "NOT_FOUND" or err.code.endswith("_NOT_FOUND"):
        return 404
    return 500


logger = logging.getLogger(__name__)


def create_app(config: Config) -> FastAPI:
    config.ensure_dirs()
    db_path = config.db_path
    from ...adapters.persistence.sqlite.db import Database
    from ...adapters.persistence.sqlite.migrations import run_migrations
    # Database is created lazily per app instance; migrations must already be applied by init/run_server.
    db = Database(db_path)
    run_migrations(db, config.migrations_dir, backups_dir=config.backups_dir)
    auth = AuthService(db, config.runtime_dir)
    auth.ensure_tokens()
    tasks = TaskService(db, config)
    cands = CandidateService(db, config)
    context = ContextAssembler(db, config)
    confirmations = ConfirmationService(db)
    host_bindings = HostBindingService(db, config)
    host_outbox = HostOutboxService(db, config)
    host_delivery = HostDeliveryService(db, config)

    app = FastAPI(title="AskMe", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.config = config
    app.state.db = db
    app.state.auth = auth
    app.state.tasks = tasks
    app.state.cands = cands
    app.state.context = context
    app.state.confirmations = confirmations
    app.state.host_bindings = host_bindings
    app.state.host_outbox = host_outbox
    app.state.host_delivery = host_delivery
    panel_mode = PanelModeRegistry()
    app.state.panel_mode = panel_mode
    app.state.panel_ever_active = False
    app.state.panel_shutdown_requested = False
    app.state.request_shutdown = None

    def _panel_host_offer(uow: Any, sess: dict[str, Any]) -> tuple[Any, bool]:
        """Return the host session that this Panel should route to, plus whether it is a fresh offer."""
        now = now_iso()
        # Prefer the exact host offer attached to this Panel's launch ticket/session.
        # Fallback to the newest pending offer only for legacy (ticketless) sessions; this
        # keeps multiple generic hosts (Claude Code / Codex / Hermes) from binding to
        # each other's offers.
        srow = uow.query_one(
            "SELECT launch_host_offer_id FROM panel_sessions WHERE id=?", (sess["session_id"],)
        )
        offer_id = srow["launch_host_offer_id"] if srow is not None else None
        current = host_bindings.offer_for_offer_id(offer_id) if offer_id else None
        if current is not None:
            # Same host identity (same Hermes profile / same generic host_kind profile) may
            # start a fresh agent session while this Panel stays open: adopt only offers
            # from that same identity, never another agent's offer.
            pending = uow.query_one(
                "SELECT * FROM host_auto_connect_offers WHERE used_at IS NULL AND expires_at > ? "
                "AND profile_home_hash=? AND host_kind=? "
                "ORDER BY created_at DESC, id DESC LIMIT 1",
                (now, current["profile_home_hash"], current["host_kind"]),
            )
            if pending is not None:
                return pending, True
            fresh = current["used_at"] is None and str(current["expires_at"]) > now
            return current, fresh
        pending = uow.query_one(
            "SELECT * FROM host_auto_connect_offers WHERE used_at IS NULL AND expires_at > ? "
            "ORDER BY created_at DESC, id DESC LIMIT 1", (now,),
        )
        if pending is not None:
            return pending, True
        return None, False

    def _auto_bind_panel_task(task_id: str, sess: dict[str, Any]) -> dict[str, Any]:
        """Bind a task to the Panel's current host session. Idempotent; safe to call on every task open/create."""
        uow = UnitOfWork(db)
        row = uow.query_one("SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,))
        if row is None:
            return {"connected": False, "reason": "TASK_NOT_FOUND"}
        offer, pending = _panel_host_offer(uow, sess)
        if offer is None:
            return {"connected": False, "reason": "NO_LAUNCH_OFFER",
                    "host_binding": host_bindings.binding_status_for_panel(task_id)}
        now = now_iso()
        existing = host_bindings.active_binding_for_task(task_id)
        if existing is not None and existing["status"] == "ACTIVE":
            if (existing["profile_name"] == offer["profile_name"]
                    and existing["profile_home_hash"] == offer["profile_home_hash"]
                    and existing["session_key"] == offer["session_key"]):
                with uow.transaction():
                    uow.execute("UPDATE panel_sessions SET launch_host_offer_id=? WHERE id=?", (offer["id"], sess["session_id"]))
                    if pending:
                        uow.execute("UPDATE host_auto_connect_offers SET used_at=? WHERE id=?", (now, offer["id"]))
                return {"connected": True, "reason": "ALREADY_BOUND",
                        "host_binding": host_bindings.binding_status_for_panel(task_id)}
            # New /askme chat takes over from the previous panel session.
        try:
            req = host_bindings.create_binding_request(row["workspace_id"], task_id, replace_existing=True)
            binding = host_bindings.bind_with_code(
                req["code"], profile_name=offer["profile_name"],
                profile_home_hash=offer["profile_home_hash"], session_key=offer["session_key"],
                session_id=offer["session_id"], surface=offer["surface"], role="PRIMARY",
                host_kind=offer["host_kind"],
            )
        except AskMeError as exc:
            return {"connected": False, "reason": exc.code,
                    "host_binding": host_bindings.binding_status_for_panel(task_id)}
        with uow.transaction():
            # Remember the newest host session on the Panel session so every future task
            # (created or opened later) binds to the same live Hermes chat.
            uow.execute("UPDATE panel_sessions SET launch_host_offer_id=? WHERE id=?", (offer["id"], sess["session_id"]))
            if pending:
                uow.execute("UPDATE host_auto_connect_offers SET used_at=? WHERE id=?", (now, offer["id"]))
            uow.execute(
                "UPDATE host_outbox SET binding_id=?, binding_epoch=?, updated_at=? "
                "WHERE task_id=? AND status='PENDING' AND (binding_id IS NULL OR binding_id != ?)",
                (binding["binding_id"], int(binding["binding_epoch"]), now, task_id, binding["binding_id"]),
            )
            bump_graph_revision(uow, task_id)
        return {"connected": True, "reason": "BOUND", "binding": binding,
                "host_binding": host_bindings.binding_status_for_panel(task_id)}

    def _schedule_panel_shutdown(delay: float = 0.25, *, force: bool = False) -> None:
        """Shut down a panel-managed daemon once its last AskMe session is gone."""
        if os.environ.get("ASKME_DISABLE_PANEL_AUTOSHUTDOWN") == "1" and not force:
            return
        if not app.state.panel_ever_active or app.state.panel_shutdown_requested:
            return
        callback = getattr(app.state, "request_shutdown", None)
        if not callable(callback):
            return
        if panel_mode.is_active():
            return
        app.state.panel_shutdown_requested = True
        try:
            asyncio.get_running_loop().call_later(delay, callback)
        except RuntimeError:
            app.state.panel_shutdown_requested = False

    async def _panel_idle_watch() -> None:
        # If Hermes crashes, the lease expires after TTL; close the daemon too.
        while True:
            await asyncio.sleep(1.0)
            if os.environ.get("ASKME_DISABLE_PANEL_AUTOSHUTDOWN") == "1":
                continue
            if app.state.panel_ever_active and not panel_mode.is_active():
                _schedule_panel_shutdown(0.0)
                return

    @app.on_event("startup")
    async def _start_panel_idle_watch():
        app.state.panel_idle_task = asyncio.create_task(_panel_idle_watch())

    @app.on_event("shutdown")
    async def _stop_panel_idle_watch():
        task = getattr(app.state, "panel_idle_task", None)
        if task is not None:
            task.cancel()

    @app.middleware("http")
    async def security_middleware(request: Request, call_next):
        try:
            security.validate_host_header(request.headers.get("host"), config.port)
            method = request.method.upper()
            if method not in ("GET", "HEAD", "OPTIONS"):
                security.validate_origin_header(request.headers.get("origin"), config.port)
            if (
                method not in ("GET", "HEAD", "OPTIONS")
                and request.url.path.startswith("/api/v1/panel/")
                and not panel_mode.is_active()
            ):
                return JSONResponse(
                    {
                        "error": {
                            "code": "ASKME_SESSION_INACTIVE",
                            "message": "AskMe 面板未激活：请在协作 Agent 中重新打开 AskMe 工作台（Hermes 输入 /askme；Claude Code / Codex / 其他 MCP Agent 调用 askme_host_open_panel）。",
                            "details": {"message_key": "panelInactive"},
                        }
                    },
                    status_code=423,
                    headers=security.security_headers(),
                )
        except AskMeError as err:
            return JSONResponse(
                {"error": err.to_dict()},
                status_code=_status_for(err),
                headers=security.security_headers(),
            )
        response = await call_next(request)
        for k, v in security.security_headers().items():
            response.headers.setdefault(k, v)
        return response

    @app.exception_handler(AskMeError)
    async def askme_error_handler(request: Request, exc: AskMeError):
        return JSONResponse(
            {"error": exc.to_dict()}, status_code=_status_for(exc), headers=security.security_headers()
        )

    @app.exception_handler(Exception)
    async def generic_error_handler(request: Request, exc: Exception):
        # Do not leak internals/tokens.
        return JSONResponse(
            {"error": {"code": "INTERNAL_ERROR", "message": "internal error", "details": {}}},
            status_code=500,
            headers=security.security_headers(),
        )

    def panel_session(request: Request, *, csrf: bool = False) -> dict[str, Any]:
        token = security.cookie_value(request.headers.get("cookie"), security.SESSION_COOKIE)
        sess = auth.validate_session(token)
        if csrf:
            security.verify_csrf(request.headers.get("x-askme-csrf"), sess["csrf_token_hash"])
        return sess

    async def json_body(request: Request) -> dict[str, Any]:
        try:
            data = await request.json()
        except Exception as exc:
            raise ValidationError("invalid JSON body") from exc
        if not isinstance(data, dict):
            raise ValidationError("JSON body must be an object")
        return data

    @app.get("/healthz")
    def healthz():
        return {"status": "ok", "version": __version__, "service": "askme"}

    # ---- static Panel ----
    @app.get("/")
    def index():
        return FileResponse(WEB_DIR / "workbench.html", media_type="text/html; charset=utf-8")

    @app.get("/workbench")
    def workbench():
        return FileResponse(WEB_DIR / "workbench.html", media_type="text/html; charset=utf-8")

    @app.get("/static/{name:path}")
    def static_file(name: str):
        try:
            target = security.safe_join(WEB_DIR, name)
        except Exception as exc:
            from ...errors import NotFoundError
            raise NotFoundError("not found") from exc
        if not target.exists() or not target.is_file():
            from ...errors import NotFoundError
            raise NotFoundError("not found")
        if name.endswith(".js"):
            media = "application/javascript"
        elif name.endswith(".json"):
            media = "application/json"
        elif name.endswith(".css"):
            media = "text/css"
        elif name.endswith(".woff2"):
            media = "font/woff2"
        elif name.endswith(".woff"):
            media = "font/woff"
        elif name.endswith(".ttf"):
            media = "font/ttf"
        else:
            media = "application/octet-stream"
        return FileResponse(target, media_type=media)

    # ---- auth ----
    @app.post("/api/v1/auth/pair")
    async def pair(request: Request):
        body = await json_body(request)
        code = body.get("code")
        if not isinstance(code, str):
            raise ValidationError("code is required")
        result = auth.pair(code)
        response = JSONResponse({
            "session_id": result["session_id"], "csrf_token": result["csrf_token"],
            "expires_at": result["expires_at"],
        })
        response.headers["Set-Cookie"] = result["cookie"]
        return response

    @app.post("/api/v1/auth/local-session")
    async def local_session(request: Request):
        """Localhost-only Panel entry: standalone local web app needs no pairing code."""
        host_header = (request.headers.get("host") or "").strip().lower()
        if host_header.startswith("["):
            host_only = host_header.split("]", 1)[0].lstrip("[")
        else:
            host_only = host_header.rsplit(":", 1)[0] if host_header.count(":") == 1 else host_header
        if host_only not in ("127.0.0.1", "localhost", "::1", "testclient"):
            raise ForbiddenError("local Panel entry is only available on localhost")
        if (request.headers.get("sec-fetch-site") or "").lower() == "cross-site":
            raise ForbiddenError("cross-site Panel entry is not allowed")
        origin = (request.headers.get("origin") or "").strip()
        if origin:
            from urllib.parse import urlparse
            if (urlparse(origin).hostname or "").lower() not in ("127.0.0.1", "localhost", "::1", "testclient"):
                raise ForbiddenError("cross-origin Panel entry is not allowed")
        result = auth.create_local_session()
        response = JSONResponse({
            "session_id": result["session_id"], "csrf_token": result["csrf_token"],
            "expires_at": result["expires_at"],
        })
        response.headers["Set-Cookie"] = result["cookie"]
        return response

    @app.post("/api/v1/auth/launch")
    async def launch_exchange(request: Request):
        body = await json_body(request)
        ticket = body.get("ticket")
        if not isinstance(ticket, str):
            raise ValidationError("ticket is required")
        result = auth.exchange_launch_ticket(ticket)
        response = JSONResponse({
            "session_id": result["session_id"], "csrf_token": result["csrf_token"],
            "expires_at": result["expires_at"], "task_id": result["task_id"],
            "workspace_id": result.get("workspace_id"),
            "auto_connect_available": bool(result.get("auto_connect_available")),
        })
        response.headers["Set-Cookie"] = result["cookie"]
        return response

    @app.get("/api/v1/session")
    def session_info(request: Request):
        try:
            sess = panel_session(request)
        except AskMeError:
            return JSONResponse({"authenticated": False}, status_code=401)
        csrf = auth.rotate_csrf(sess["session_id"])
        return {
            "authenticated": True, "session_id": sess["session_id"], "csrf_token": csrf,
            "auto_connect_available": bool(sess.get("auto_connect_available")),
        }

    @app.post("/api/v1/auth/logout")
    async def logout(request: Request):
        sess = panel_session(request, csrf=True)
        auth.revoke_session(sess["session_id"])
        response = JSONResponse({"ok": True})
        response.headers["Set-Cookie"] = security.clear_session_cookie()
        return response

    # ---- panel reads ----
    @app.get("/api/v1/panel/tasks")
    def panel_tasks(request: Request):
        panel_session(request)
        from ...application.workspace_seed import ensure_default_workspaces, workspace_view, DEFAULT_ORDER
        ensure_default_workspaces(db)
        uow = UnitOfWork(db)
        out = []
        ws_rows = list(uow.query("SELECT * FROM workspaces WHERE deleted_at IS NULL ORDER BY created_at, id"))
        ws_rows.sort(key=lambda ws: (DEFAULT_ORDER.get(ws["id"], 99), ws["created_at"], ws["id"]))
        tasks_by_ws: dict[str, list[dict]] = {}
        for ws in ws_rows:
            rows = list(uow.query(
                "SELECT * FROM tasks WHERE workspace_id=? AND deleted_at IS NULL ORDER BY updated_at DESC, id DESC",
                (ws["id"],),
            ))
            items = []
            for t in rows:
                tm_row = uow.query_one(
                    "SELECT value_json FROM task_settings WHERE task_id=? AND key='task.mode'", (t["id"],)
                )
                task_mode = "handoff"
                if tm_row is not None:
                    try:
                        parsed_mode = json.loads(tm_row["value_json"])
                        if parsed_mode in ("handoff", "coach"):
                            task_mode = parsed_mode
                    except (TypeError, ValueError):
                        pass
                item = {
                    "task_id": t["id"], "workspace_id": ws["id"], "workspace_name": ws["name"],
                    "head_question": t["head_question"], "status": t["status"],
                    "task_mode": task_mode,
                    "revision": int(t["revision"]), "updated_at": t["updated_at"],
                    "turn": get_turn(uow, t["id"]),
                }
                items.append(item)
                out.append(item)
            tasks_by_ws[ws["id"]] = items
        workspaces_out = [workspace_view(ws, task_count=len(tasks_by_ws.get(ws["id"], []))) for ws in ws_rows]
        return {"tasks": out, "workspaces": workspaces_out}

    @app.post("/api/v1/panel/tasks")
    async def panel_create_task(request: Request):
        sess = panel_session(request, csrf=True)
        body = await json_body(request)
        head = body.get("head_question")
        if not isinstance(head, str) or not head.strip():
            raise ValidationError("head_question is required", details=i18n_details("task.coreRequired"))
        mode = body.get("interview_mode", "brainstorm")
        if mode not in ("brainstorm", "deliberation"):
            raise ValidationError("interview_mode must be 'brainstorm' or 'deliberation'", details=i18n_details("interview.mode.invalid"))
        task_mode = body.get("task_mode") or "handoff"
        if task_mode not in ("handoff", "coach"):
            raise ValidationError("task_mode must be 'handoff' or 'coach'", details=i18n_details("task.modeInvalid"))
        from ...application.workspace_seed import ensure_default_workspaces
        ensure_default_workspaces(db)
        req = {
            "idempotency_key": body.get("idempotency_key") or f"panel-task-{new_id('evt')}",
            "expected_revision": 0,
            "head_question": head.strip(),
            "interview_mode": mode,
            "task_mode": task_mode,
            "opening_mode": ("anchor_then_expand" if task_mode == "coach"
                             else (body.get("opening_mode") or "opening_set")),
        }
        if body.get("coach_material"):
            req["coach_material"] = str(body.get("coach_material"))
        if body.get("coach_source_title"):
            req["coach_source_title"] = str(body.get("coach_source_title"))
        if body.get("coach_source_url"):
            req["coach_source_url"] = str(body.get("coach_source_url"))
        if body.get("coach_material_path"):
            req["coach_material_path"] = str(body.get("coach_material_path"))
        if body.get("workspace_id"):
            req["workspace_id"] = body["workspace_id"]
        else:
            req["workspace_name"] = body.get("workspace_name") or "默认工作区"
        res = tasks.create_task(
            req,
            actor={"actor_type": "PANEL_USER", "source_channel": "panel", "actor_id": sess["session_id"]},
        )
        task_id = (res.get("task") or {}).get("task_id") or res.get("task_id")
        if task_id:
            res["host_binding_result"] = _auto_bind_panel_task(str(task_id), sess)
        return res

    @app.post("/api/v1/panel/coach/extract")
    async def panel_coach_extract(request: Request):
        """Extract text from an uploaded file (base64) or a local path for coach material."""
        panel_session(request, csrf=True)
        body = await json_body(request)
        from ...application.material_reader import (
            MAX_MATERIAL_FILE_BYTES,
            extract_text_from_bytes,
            extract_text_from_path,
        )
        path = str(body.get("path") or "").strip()
        if path:
            text, truncated, norm = extract_text_from_path(path)
            source_name = os.path.basename(norm)
        else:
            source_name = str(body.get("file_name") or "material.txt")[:200]
            raw_b64 = str(body.get("content_base64") or "")
            if raw_b64.startswith("data:") and "," in raw_b64:
                raw_b64 = raw_b64.split(",", 1)[1]
            if len(raw_b64) > (MAX_MATERIAL_FILE_BYTES * 4 // 3 + 4096):
                raise ValidationError("材料文件过大（上限 15MB）", details=i18n_details("material.tooLarge", limitMb=15))
            try:
                import base64 as _base64
                data = _base64.b64decode(raw_b64, validate=False)
            except Exception as exc:
                raise ValidationError("文件内容无法解码", details=i18n_details("material.decodeFailed")) from exc
            if len(data) > MAX_MATERIAL_FILE_BYTES:
                raise ValidationError("材料文件过大（上限 15MB）", details=i18n_details("material.tooLarge", limitMb=15))
            text, truncated = extract_text_from_bytes(data, source_name)
        return {
            "ok": True, "source_name": source_name, "text": text,
            "chars": len(text), "truncated": bool(truncated),
        }

    @app.put("/api/v1/panel/tasks/{task_id}/workspace")
    async def panel_move_task_workspace(task_id: str, request: Request):
        """Move a task to another workspace (sidebar drag & drop)."""
        panel_session(request, csrf=True)
        body = await json_body(request)
        workspace_id = body.get("workspace_id")
        if not isinstance(workspace_id, str) or not workspace_id:
            raise ValidationError("workspace_id is required", details=i18n_details("workspace.idRequired"))
        uow = UnitOfWork(db)
        task = uow.query_one("SELECT id, workspace_id FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,))
        if task is None:
            raise ValidationError("task not found", details=i18n_details("task.notFound"))
        ws = uow.query_one("SELECT id, name FROM workspaces WHERE id=? AND deleted_at IS NULL", (workspace_id,))
        if ws is None:
            raise ValidationError("workspace not found", details=i18n_details("workspace.notFound"))
        if task["workspace_id"] != workspace_id:
            from ...timeutil import now_iso
            with uow.transaction():
                uow.execute(
                    "UPDATE tasks SET workspace_id=?, updated_at=? WHERE id=?",
                    (workspace_id, now_iso(), task_id),
                )
        return {"ok": True, "task_id": task_id, "workspace_id": workspace_id, "workspace_name": ws["name"]}

    @app.post("/api/v1/panel/workspaces")
    async def panel_create_workspace(request: Request):
        """Create a user-defined workspace category from the Panel sidebar."""
        sess = panel_session(request, csrf=True)
        body = await json_body(request)
        name = str(body.get("name") or "").strip()
        if not name:
            raise ValidationError("工作区名称不能为空", details=i18n_details("workspace.nameRequired"))
        if len(name) > 60:
            raise ValidationError("工作区名称不能超过 60 个字符", details=i18n_details("workspace.nameTooLong", max=60))
        description = str(body.get("description") or "").strip()[:300]
        uow = UnitOfWork(db)
        dup = uow.query_one(
            "SELECT id FROM workspaces WHERE deleted_at IS NULL AND lower(name)=lower(?)", (name,)
        )
        if dup is not None:
            raise ValidationError("已存在同名工作区", details=i18n_details("workspace.nameDuplicate"))
        workspace_id = new_id("ws")
        now = now_iso()
        from ...domain.events import EventWriter
        with uow.transaction():
            uow.execute(
                "INSERT INTO workspaces(id, name, description, revision, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                (workspace_id, name, description or None, 1, now, now),
            )
            EventWriter(uow).append(
                event_type="WorkspaceCreated", workspace_id=workspace_id,
                payload={"workspace_id": workspace_id},
                actor_type="PANEL_USER", actor_id=str(sess.get("session_id") or "panel"),
                source_channel="panel", aggregate_revision=1, occurred_at=now,
            )
        return {
            "ok": True,
            "workspace": {
                "workspace_id": workspace_id, "name": name,
                "description": description, "is_default": False, "task_count": 0,
            },
        }

    @app.delete("/api/v1/panel/workspaces/{workspace_id}")
    async def panel_delete_workspace(workspace_id: str, request: Request):
        """Delete an empty workspace category; tasks must be moved/deleted first."""
        panel_session(request, csrf=True)
        uow = UnitOfWork(db)
        ws = uow.query_one("SELECT id, name FROM workspaces WHERE id=? AND deleted_at IS NULL", (workspace_id,))
        if ws is None:
            raise ValidationError("workspace not found", details=i18n_details("workspace.notFound"))
        count_row = uow.query_one(
            "SELECT COUNT(*) AS c FROM tasks WHERE workspace_id=? AND deleted_at IS NULL",
            (workspace_id,),
        )
        count = int(count_row["c"]) if count_row else 0
        if count > 0:
            raise ValidationError(f"这个工作区还有 {count} 个任务，请先把任务拖到其他工作区或删除任务", details=i18n_details("workspace.notEmpty", count=count))
        from ...timeutil import now_iso
        now = now_iso()
        with uow.transaction():
            uow.execute(
                "UPDATE workspaces SET deleted_at=?, updated_at=? WHERE id=?",
                (now, now, workspace_id),
            )
        return {"ok": True, "workspace_id": workspace_id}

    @app.post("/api/v1/panel/tasks/{task_id}/recommend-method")
    async def panel_request_method_recommendation(task_id: str, request: Request):
        panel_session(request, csrf=True)
        from ...application.questioning import method_catalog, task_mode as get_task_mode
        uow = UnitOfWork(db)
        with uow.transaction():
            task = uow.require_task(task_id)
            mode = get_task_mode(uow, task_id)
            key = "recommendation.method.request"
            now = now_iso()
            payload = {"status": "PENDING", "requested_at": now, "question": task["head_question"]}
            row = uow.query_one("SELECT key FROM task_settings WHERE task_id=? AND key=?", (task_id, key))
            if row:
                uow.execute("UPDATE task_settings SET value_json=?, updated_at=? WHERE task_id=? AND key=?", (json.dumps(payload, ensure_ascii=False), now, task_id, key))
            else:
                uow.execute("INSERT INTO task_settings(task_id,key,value_json,updated_at) VALUES (?,?,?,?)", (task_id, key, json.dumps(payload, ensure_ascii=False), now))
            # clear previous result
            uow.execute("DELETE FROM task_settings WHERE task_id=? AND key='recommendation.method.result'", (task_id,))
        return {"status": "PENDING", "methods": len(method_catalog(mode))}

    @app.get("/api/v1/panel/tasks/{task_id}/recommend-method")
    async def panel_get_method_recommendation(task_id: str, request: Request):
        panel_session(request)
        uow = UnitOfWork(db)
        result = uow.query_one("SELECT value_json FROM task_settings WHERE task_id=? AND key='recommendation.method.result'", (task_id,))
        if result:
            data = json.loads(result["value_json"])
            return {**data, "task_id": task_id}
        req = uow.query_one("SELECT value_json FROM task_settings WHERE task_id=? AND key='recommendation.method.request'", (task_id,))
        if req and (json.loads(req["value_json"]) or {}).get("status") == "PENDING":
            return {"status": "PENDING", "task_id": task_id}
        return {"status": "NONE", "task_id": task_id}

    @app.post("/api/v1/panel/tasks/{task_id}/retry-delivery")
    async def panel_retry_delivery(task_id: str, request: Request):
        panel_session(request, csrf=True)
        uow = UnitOfWork(db)
        now = now_iso()
        with uow.transaction():
            uow.require_task(task_id)
            cur = uow.execute(
                "UPDATE host_outbox SET status='PENDING', available_at=?, delivered_at=NULL, redelivery_after=NULL, last_error_code=NULL, last_error_message=NULL, updated_at=? WHERE task_id=? AND status IN ('PENDING','FAILED','DELIVERED')",
                (now, now, task_id),
            )
            count = cur.rowcount if hasattr(cur, "rowcount") else 0
            uow.execute(
                "UPDATE work_items SET status='OPEN', claimed_at=NULL, claimed_by_binding_id=NULL, claim_token_hash=NULL, lease_expires_at=NULL, delivered_at=NULL, host_started_at=NULL, updated_at=? WHERE task_id=? AND status IN ('OPEN','DELIVERED')",
                (now, task_id),
            )
        return {"ok": True, "requeued": int(count or 0)}

    @app.get("/api/v1/panel/tasks/{task_id}/trace")
    async def panel_get_trace(task_id: str, request: Request, after: int = 0, limit: int = 300, question_id: str = ""):
        panel_session(request)
        uow = UnitOfWork(db)
        work_item_ids: list[str] = []
        if question_id:
            ans = uow.query_one(
                "SELECT id FROM answers WHERE task_id=? AND question_id=? ORDER BY created_at DESC LIMIT 1",
                (task_id, question_id),
            )
            if ans is None:
                return {"events": [], "last_id": int(after or 0)}
            rows_wi = uow.query(
                "SELECT id FROM work_items WHERE task_id=? AND answer_id=? ORDER BY created_at DESC",
                (task_id, ans["id"]),
            )
            work_item_ids = [r["id"] for r in rows_wi]
            if not work_item_ids:
                return {"events": [], "last_id": int(after or 0)}
            marks = ",".join("?" for _ in work_item_ids)
            rows = uow.query(
                f"SELECT id,work_item_id,kind,content,created_at FROM agent_trace_events "
                f"WHERE task_id=? AND id>? AND work_item_id IN ({marks}) AND kind IN ('progress','thinking','assistant') "
                f"ORDER BY id ASC LIMIT ?",
                (task_id, int(after or 0), *work_item_ids, min(int(limit or 300), 500)),
            )
        else:
            rows = uow.query(
                "SELECT id,work_item_id,kind,content,created_at FROM agent_trace_events WHERE task_id=? AND id>? AND kind IN ('progress','thinking','assistant') ORDER BY id ASC LIMIT ?",
                (task_id, int(after or 0), min(int(limit or 300), 500)),
            )
        events = [dict(r) for r in rows]
        return {"events": events, "last_id": events[-1]["id"] if events else int(after or 0)}

    @app.get("/api/v1/panel/tasks/{task_id}/info-nodes/{info_node_id}/source")
    async def panel_info_node_source(task_id: str, info_node_id: str, request: Request):
        panel_session(request)
        uow = UnitOfWork(db)
        ref = uow.query_one(
            "SELECT r.info_node_id, r.context_visible, v.content, v.source_refs_json, v.version_no, "
            "n.kind FROM task_info_references r JOIN info_node_versions v ON v.id=r.info_node_version_id "
            "JOIN info_nodes n ON n.id=r.info_node_id WHERE r.task_id=? AND r.info_node_id=?",
            (task_id, info_node_id),
        )
        if ref is None:
            from ...errors import NotFoundError
            raise NotFoundError("info node not found")
        refs = json.loads(ref["source_refs_json"] or "[]")
        answer_ids = [str(x).split(":", 1)[1] for x in refs if isinstance(x, str) and x.startswith("answer:")]
        sources = []
        for aid in answer_ids:
            row = uow.query_one(
                "SELECT a.id, a.raw_text, a.question_id, a.exit_kind, a.answered_at, q.text AS question_text "
                "FROM answers a LEFT JOIN question_nodes q ON q.id=a.question_id WHERE a.task_id=? AND a.id=?",
                (task_id, aid),
            )
            if row is not None:
                sources.append({"answer_id": row["id"], "raw_text": row["raw_text"] or "", "question_id": row["question_id"],
                                "question_text": row["question_text"] or "", "exit_kind": row["exit_kind"], "answered_at": row["answered_at"]})
        return {"info_node_id": info_node_id, "content": ref["content"], "kind": ref["kind"],
                "context_visible": bool(ref["context_visible"]), "sources": sources}

    @app.get("/api/v1/panel/tasks/{task_id}/agent-status")
    async def panel_agent_status(task_id: str, request: Request):
        panel_session(request)
        uow = UnitOfWork(db)
        row = uow.query_one("SELECT value_json FROM task_settings WHERE task_id=? AND key='agent.status'", (task_id,))
        data = json.loads(row["value_json"]) if row else {}
        binding = uow.query_one("SELECT * FROM host_bindings WHERE task_id=? AND status='ACTIVE' ORDER BY created_at DESC LIMIT 1", (task_id,))
        if binding is None:
            binding = uow.query_one("SELECT * FROM host_bindings WHERE task_id=? ORDER BY created_at DESC LIMIT 1", (task_id,))
        if binding is not None:
            data.setdefault("session_id", binding["session_id"])
            data.setdefault("surface", binding["surface"] or "")
            if not data.get("model") or not data.get("thinking"):
                try:
                    from pathlib import Path as _Path
                    import os as _os, re as _re
                    prof = str(binding["profile_name"] or "default")
                    cfg = _Path(_os.environ.get("LOCALAPPDATA", "")) / "hermes" / "profiles" / prof / "config.yaml"
                    txt = cfg.read_text(encoding="utf-8")
                    if not data.get("model"):
                        m = _re.search(r"^model:\s*\n(?:[ \t]+.*\n)*?[ \t]+default:\s*[\"']?([^\"'\n#]+)", txt, _re.M)
                        if m:
                            data["model"] = m.group(1).strip()
                    if not data.get("provider"):
                        m = _re.search(r"^model:\s*\n(?:[ \t]+.*\n)*?[ \t]+provider:\s*[\"']?([^\"'\n#]+)", txt, _re.M)
                        if m:
                            data["provider"] = m.group(1).strip()
                    if not data.get("thinking"):
                        m = _re.search(r"^\s*reasoning_effort:\s*[\"']?([^\"'\n#]+)", txt, _re.M)
                        if m:
                            data["thinking"] = m.group(1).strip()
                except Exception:
                    pass
        return data or {"status": "UNKNOWN"}

    @app.post("/api/v1/panel/tasks/{task_id}/opening")
    async def panel_seed_opening(task_id: str, request: Request):
        """Queue an OPENING Work Item; the host Agent generates the first questions."""
        sess = panel_session(request, csrf=True)
        _task_or_404(task_id)
        from ...application.opening_service import OpeningService
        res = OpeningService(db, config).request_initial_questions(
            task_id=task_id, opening_mode="opening_set",
            actor={"actor_type": "PANEL_USER", "source_channel": "panel", "actor_id": sess["session_id"]},
        )
        uow, row = _task_or_404(task_id)
        return {"ok": True, **res, "task": task_full_view(uow, config, row), "turn": get_turn(uow, task_id)}

    def _task_or_404(task_id: str):
        uow = UnitOfWork(db)
        row = uow.query_one("SELECT * FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,))
        if row is None:
            from ...errors import TaskNotFoundError
            raise TaskNotFoundError(f"task not found: {task_id}")
        return uow, row

    @app.delete("/api/v1/panel/tasks/{task_id}")
    async def panel_delete_task(task_id: str, request: Request):
        """Soft-delete a task from the Panel list and cancel its pending host work."""
        panel_session(request, csrf=True)
        from ...timeutil import now_iso
        uow = UnitOfWork(db)
        task = uow.query_one("SELECT id FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,))
        if task is None:
            raise ValidationError("task not found", details=i18n_details("task.notFound"))
        now = now_iso()
        with uow.transaction():
            uow.execute(
                "UPDATE tasks SET deleted_at=?, updated_at=?, status='ARCHIVED', archived_at=COALESCE(archived_at, ?) WHERE id=?",
                (now, now, now, task_id),
            )
            uow.execute(
                "UPDATE work_items SET status='CANCELLED', updated_at=? "
                "WHERE task_id=? AND status IN ('OPEN','CLAIMED','DELIVERED','RETRYABLE','NEEDS_ATTENTION')",
                (now, task_id),
            )
            uow.execute(
                "UPDATE host_outbox SET status='CANCELLED', updated_at=? "
                "WHERE task_id=? AND status IN ('PENDING','DELIVERED','RETRYABLE','NEEDS_ATTENTION')",
                (now, task_id),
            )
            uow.execute(
                "UPDATE host_bindings SET status='REVOKED', revoked_at=?, revoked_reason='TASK_DELETED' "
                "WHERE task_id=? AND status='ACTIVE'",
                (now, task_id),
            )
            from ...application.recovery import CheckpointWriter
            CheckpointWriter(uow).write(task_id, trigger="MANUAL")
        return {"ok": True, "task_id": task_id, "deleted": True}

    @app.get("/api/v1/panel/tasks/{task_id}")
    def panel_task_detail(task_id: str, request: Request):
        panel_session(request)
        uow, row = _task_or_404(task_id)
        cfg = app.state.config
        detail = task_full_view(uow, cfg, row)
        task_settings = load_task_settings(uow, task_id)
        interview_mode = task_settings.get("interview.mode") or "brainstorm"
        cset = None
        if row["active_candidate_set_id"]:
            from ...application.tasks_service import candidate_set_view
            cset = candidate_set_view(uow, row["active_candidate_set_id"])
        info_nodes = []
        for r in uow.query(
            "SELECT r.*, n.scope AS node_scope, n.kind AS node_kind, n.sensitivity AS node_sensitivity, "
            "n.current_version_id AS current_version_id, n.created_at AS node_created_at, "
            "n.updated_at AS node_updated_at, v.version_no, v.content, v.verification, v.volatility, "
            "v.applicable_scope, v.origin_type, v.content_form, v.source_refs_json, v.created_at AS version_created_at "
            "FROM task_info_references r JOIN info_nodes n ON n.id=r.info_node_id "
            "JOIN info_node_versions v ON v.id=r.info_node_version_id "
            "WHERE r.task_id=? ORDER BY r.created_at, r.id",
            (task_id,),
        ):
            info_nodes.append({
                "info_node_id": r["info_node_id"], "version_id": r["info_node_version_id"],
                "version_no": r["version_no"], "kind": r["node_kind"], "scope": r["node_scope"],
                "sensitivity": r["node_sensitivity"], "verification": r["verification"],
                "volatility": r["volatility"], "applicable_scope": r["applicable_scope"],
                "origin_type": r["origin_type"], "content_form": r["content_form"],
                "content": r["content"], "source_refs": json.loads(r["source_refs_json"]),
                "activation_state": r["activation_state"], "pinned_version_id": r["info_node_version_id"],
                "is_current": r["info_node_version_id"] == r["current_version_id"],
                "created_at": r["version_created_at"],
            })
        exports = [
            {
                "export_artifact_id": e["id"], "format": e["format"], "preset": e["preset"],
                "include_raw_quotes": bool(e["include_raw_quotes"]), "file_name": e["file_name"],
                "size_bytes": e["size_bytes"], "sha256": e["sha256"], "created_at": e["created_at"],
            }
            for e in uow.query("SELECT * FROM export_artifacts WHERE task_id=? ORDER BY created_at DESC", (task_id,))
        ]
        return {
            "task": detail, "turn": get_turn(uow, task_id), "candidate_set": cset,
            "info_nodes": info_nodes, "exports": exports,
            "interview_mode": interview_mode,
            "learning_strategy": task_settings.get("learning.strategy") or "adaptive",
            "learning_strategy_modifiers": (
                __import__("askme.application.learning_strategies.composition", fromlist=["load_task_modifiers"]).load_task_modifiers(uow, task_id)
            ),
        }

    @app.put("/api/v1/panel/tasks/{task_id}/interview-mode")
    async def panel_task_interview_mode(task_id: str, request: Request):
        sess = panel_session(request, csrf=True)
        body = await json_body(request)
        mode = body.get("mode")
        if mode not in ("brainstorm", "deliberation"):
            raise ValidationError("mode must be 'brainstorm' or 'deliberation'", details=i18n_details("interview.mode.invalid"))
        uow, row = _task_or_404(task_id)
        settings = load_task_settings(uow, task_id)
        current = settings.get("interview.mode") or "brainstorm"
        if mode == current:
            return {"ok": True, "changed": False, "interview_mode": current, "revision": int(row["revision"])}
        expected = int(body.get("expected_revision", row["revision"]))
        if expected != int(row["revision"]):
            from ...errors import StaleRevisionError
            raise StaleRevisionError(expected, int(row["revision"]))
        from ...domain.events import EventWriter
        from ...timeutil import now_iso
        now = now_iso()
        new_rev = expected + 1
        with uow.transaction():
            uow.execute(
                "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?) "
                "ON CONFLICT(task_id, key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at",
                (task_id, "interview.mode", json.dumps(mode), now),
            )
            uow.update_task(task_id, expected_revision=expected, fields={"updated_at": now}, new_revision=new_rev)
            EventWriter(uow).append(
                event_type="TaskInterviewModeChanged", workspace_id=row["workspace_id"], task_id=task_id,
                payload={"from_mode": current, "to_mode": mode},
                actor_type="PANEL_USER", actor_id=sess["session_id"], source_channel="panel",
                aggregate_revision=new_rev, occurred_at=now,
            )
        return {"ok": True, "changed": True, "interview_mode": mode, "revision": new_rev}

    @app.get("/api/v1/panel/questioning-methods")
    def panel_questioning_methods(request: Request, task_id: str = ""):
        panel_session(request)
        from ...application.questioning import method_catalog, task_mode as get_task_mode
        mode = "handoff"
        if task_id:
            uow = UnitOfWork(db)
            if uow.query_one("SELECT id FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,)):
                mode = get_task_mode(uow, task_id)
        return {"task_mode": mode, "methods": method_catalog(mode)}

    @app.put("/api/v1/panel/tasks/{task_id}/questioning-method")
    async def panel_task_questioning_method(task_id: str, request: Request):
        """User picks the default follow-up method on the root (core question) node."""
        panel_session(request, csrf=True)
        body = await json_body(request)
        method = body.get("method")
        from ...application.questioning import (
            TASK_QUESTIONING_METHOD_KEY, TASK_QUESTIONING_CUSTOM_KEY,
            TASK_QUESTIONING_OVERRIDES_KEY, MAX_CUSTOM_INSTRUCTION_LEN,
            canonical_method_id, task_mode as get_task_mode,
        )
        from ...timeutil import now_iso
        uow = UnitOfWork(db)
        mode = get_task_mode(uow, task_id)
        method = canonical_method_id(mode, method)
        if not method:
            raise ValidationError("unknown questioning method for this task mode", details=i18n_details("questioning.methodInvalid"))
        instruction = body.get("instruction")
        if method == "custom":
            instruction = str(instruction or "").strip()
            if not instruction:
                raise ValidationError("custom questioning method requires instruction", details=i18n_details("questioning.customRequired"))
            if len(instruction) > MAX_CUSTOM_INSTRUCTION_LEN:
                raise ValidationError(f"instruction is too long (max {MAX_CUSTOM_INSTRUCTION_LEN})", details=i18n_details("questioning.customTooLong", max=MAX_CUSTOM_INSTRUCTION_LEN))
        row = uow.query_one("SELECT id FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,))
        if row is None:
            raise ValidationError("task not found", details=i18n_details("task.notFound"))
        now = now_iso()
        with uow.transaction():
            def _upsert_setting(key: str, value: str) -> None:
                cur = uow.execute(
                    "UPDATE task_settings SET value_json=?, updated_at=? WHERE task_id=? AND key=?",
                    (json.dumps(value), now, task_id, key),
                )
                if cur.rowcount == 0:
                    uow.execute(
                        "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?)",
                        (task_id, key, json.dumps(value), now),
                    )
            _upsert_setting(TASK_QUESTIONING_METHOD_KEY, method)
            if method == "custom":
                _upsert_setting(TASK_QUESTIONING_CUSTOM_KEY, instruction)
            ov_row = uow.query_one(
                "SELECT value_json FROM task_settings WHERE task_id=? AND key=?",
                (task_id, TASK_QUESTIONING_OVERRIDES_KEY),
            )
            try:
                overrides = json.loads(ov_row["value_json"]) if ov_row else {}
            except Exception:
                overrides = {}
            if not isinstance(overrides, dict):
                overrides = {}
            open_rows = uow.query(
                "SELECT id FROM question_nodes WHERE task_id=? AND status IN ('ACTIVE','QUEUED')",
                (task_id,),
            )
            target_ids = [r["id"] for r in open_rows if r["id"] not in overrides]
            updated = 0
            if target_ids:
                marks = ",".join("?" for _ in target_ids)
                upd = uow.execute(
                    f"UPDATE question_nodes SET questioning_method=?, revision=revision+1 "
                    f"WHERE id IN ({marks})",
                    (method, *target_ids),
                )
                updated = upd.rowcount
        return {
            "ok": True, "task_id": task_id, "questioning_method": method,
            "instruction": (instruction if method == "custom" else None),
            "questions_updated": updated,
            "questions_skipped_overridden": len(open_rows) - updated,
        }

    @app.put("/api/v1/panel/tasks/{task_id}/questions/{question_id}/questioning-method")
    async def panel_question_method(task_id: str, question_id: str, request: Request):
        """User picks/changes the follow-up questioning method for a QuestionNode."""
        panel_session(request, csrf=True)
        body = await json_body(request)
        method = body.get("method")
        from ...application.questioning import (
            task_custom_method, TASK_QUESTIONING_OVERRIDES_KEY,
            canonical_method_id, task_mode as get_task_mode,
        )
        from ...timeutil import now_iso
        uow = UnitOfWork(db)
        mode = get_task_mode(uow, task_id)
        method = canonical_method_id(mode, method)
        if not method:
            raise ValidationError("unknown questioning method for this task mode", details=i18n_details("questioning.methodInvalid"))
        row = uow.query_one("SELECT id FROM question_nodes WHERE id=? AND task_id=?", (question_id, task_id))
        if row is None:
            raise ValidationError("question not found in task", details=i18n_details("question.notFound"))
        if method == "custom" and not task_custom_method(uow, task_id):
            raise ValidationError("set a custom questioning instruction on the core question first", details=i18n_details("questioning.customOnCoreFirst"))
        now = now_iso()
        with uow.transaction():
            uow.execute(
                "UPDATE question_nodes SET questioning_method=?, revision=revision+1 WHERE id=?",
                (method, question_id),
            )
            ov_row = uow.query_one(
                "SELECT value_json FROM task_settings WHERE task_id=? AND key=?",
                (task_id, TASK_QUESTIONING_OVERRIDES_KEY),
            )
            try:
                overrides = json.loads(ov_row["value_json"]) if ov_row else {}
            except Exception:
                overrides = {}
            if not isinstance(overrides, dict):
                overrides = {}
            overrides[question_id] = method
            cur = uow.execute(
                "UPDATE task_settings SET value_json=?, updated_at=? WHERE task_id=? AND key=?",
                (json.dumps(overrides), now, task_id, TASK_QUESTIONING_OVERRIDES_KEY),
            )
            if cur.rowcount == 0:
                uow.execute(
                    "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?)",
                    (task_id, TASK_QUESTIONING_OVERRIDES_KEY, json.dumps(overrides), now),
                )
        qrow = uow.query_one("SELECT * FROM question_nodes WHERE id=?", (question_id,))
        return {"ok": True, "question_id": question_id, "questioning_method": method, "question": question_view(qrow)}

    @app.post("/api/v1/panel/tasks/{task_id}/answers/{answer_id}/abandon")
    async def panel_abandon_answer(task_id: str, answer_id: str, request: Request):
        sess = panel_session(request, csrf=True)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        _uow, row = _task_or_404(task_id)
        return ResultService(db, config).cancel_analysis(
            {
                "idempotency_key": body.get("idempotency_key") or f"panel-abandon-{new_id('evt')}",
                "workspace_id": row["workspace_id"], "task_id": task_id,
                "answer_id": answer_id, "reason_code": body.get("reason_code", "USER_CANCELLED"),
            },
            actor={"actor_type": "PANEL_USER", "source_channel": "panel", "actor_id": sess["session_id"]},
        )

    @app.post("/api/v1/panel/tasks/{task_id}/answers")
    async def panel_submit_answer(task_id: str, request: Request):
        rid = mcp_envelopes.request_id()
        raw_text: str | None = None
        try:
            sess = panel_session(request, csrf=True)
            body = await json_body(request)
            if isinstance(body.get("raw_text"), str):
                raw_text = body["raw_text"]
            unexpected = sorted(str(k) for k in body if k not in _PANEL_ANSWER_FIELDS)
            if unexpected:
                raise ValidationError(
                    "unexpected field(s): " + ", ".join(k[:64] for k in unexpected[:8])
                )
            _uow, row = _task_or_404(task_id)
            for key, expected in (("workspace_id", row["workspace_id"]), ("task_id", task_id)):
                if key in body and body[key] != expected:
                    raise ValidationError(f"{key} does not match path")
            service_request = dict(body)
            service_request["workspace_id"] = row["workspace_id"]
            service_request["task_id"] = task_id
            # Reuse the existing Phase-1 submit_answer schema; path supplies workspace/task.
            try:
                validate_tool_input("askme_submit_answer", service_request)
            except ValidationError as exc:
                # jsonschema messages may echo the offending value (including raw_text).
                path = (exc.details or {}).get("path")
                raise ValidationError(
                    "request does not match the submit_answer schema",
                    details=({"path": path} if path else {}),
                ) from exc
            operation = "panel_submit_answer"
            actor = {
                "actor_type": sess["actor_type"],
                "source_channel": sess["source_channel"],
                "actor_id": sess["session_id"],
            }
            replay_trace: dict[str, Any] = {}
            result = AnswerService(db, config).submit_answer(
                service_request, actor=actor, operation=operation, replay_trace=replay_trace
            )
            replayed = bool(replay_trace.get("replayed", False))
            rev_row = db.query_one("SELECT revision FROM tasks WHERE id=?", (task_id,))
            new_revision = int(rev_row["revision"]) if rev_row is not None else None
            env = mcp_envelopes.success_envelope(
                result, request_id=rid, workspace_id=row["workspace_id"], task_id=task_id,
                new_revision=new_revision, replayed=replayed,
            )
            return JSONResponse(env, headers=security.security_headers())
        except AskMeError as exc:
            env = mcp_envelopes.error_envelope(exc, request_id=rid)
            probes = []
            if raw_text:
                probes = [p for p in (raw_text[:80], raw_text.strip()[:80]) if p]
            serialized = json.dumps(env, ensure_ascii=False)
            if any(p in serialized for p in probes):
                env = mcp_envelopes.error_envelope(
                    exc.code, request_id=rid, message="request rejected", code=exc.code
                )
            return JSONResponse(
                env, status_code=_status_for(exc), headers=security.security_headers()
            )
        except Exception:
            env = mcp_envelopes.error_envelope(
                "internal error", request_id=rid, code="INTERNAL_ERROR", message="internal error"
            )
            return JSONResponse(
                env, status_code=500, headers=security.security_headers()
            )

    @app.post("/api/v1/panel/tasks/{task_id}/select")
    async def panel_select(task_id: str, request: Request):
        sess = panel_session(request, csrf=True)
        body = await json_body(request)
        uow, row = _task_or_404(task_id)
        cset_id = body.get("candidate_set_id")
        candidate_ids = body.get("candidate_ids")
        expected = body.get("expected_revision", row["revision"])
        if not isinstance(cset_id, str) or not isinstance(candidate_ids, list) or not candidate_ids:
            raise ValidationError("candidate_set_id and candidate_ids are required", details=i18n_details("candidate.selectionRequired"))
        res = cands.select_candidates({
            "idempotency_key": f"panel-{new_id('evt')}",
            "expected_revision": int(expected),
            "workspace_id": row["workspace_id"], "task_id": task_id,
            "candidate_set_id": cset_id, "candidate_ids": candidate_ids,
        }, actor={"actor_type": "PANEL_USER", "source_channel": "panel", "actor_id": sess["session_id"]})
        return res

    @app.post("/api/v1/panel/tasks/{task_id}/info-nodes/{info_node_id}/context-visibility")
    async def panel_info_context_visibility(task_id: str, info_node_id: str, request: Request):
        panel_session(request, csrf=True)
        body = await json_body(request)
        if not isinstance(body.get("enabled"), bool):
            raise ValidationError("enabled must be a boolean")
        enabled = bool(body["enabled"])
        uow = UnitOfWork(db)
        with uow.transaction():
            task = uow.require_task(task_id)
            refs = uow.query(
                "SELECT id FROM task_info_references WHERE task_id=? AND info_node_id=?",
                (task_id, info_node_id),
            )
            if not refs:
                raise ValidationError("info node not found in task", details=i18n_details("infoNode.notFound"))
            uow.execute(
                "UPDATE task_info_references SET context_visible=?, updated_at=? WHERE task_id=? AND info_node_id=?",
                (1 if enabled else 0, now_iso(), task_id, info_node_id),
            )
            bump_graph_revision(uow, task_id)
        return {"info_node_id": info_node_id, "context_visible": enabled}

    REUSABLE_INFO_KINDS = {"CAPABILITY", "PREFERENCE", "CONSTRAINT", "VALUE", "BELIEF", "IDENTITY_STABLE"}

    @app.get("/api/v1/panel/workspaces/{workspace_id}/reusable-info")
    async def panel_reusable_info(workspace_id: str, request: Request):
        panel_session(request)
        uow = UnitOfWork(db)
        rows = uow.query(
            "SELECT n.id AS info_node_id, n.kind, n.scope, n.sensitivity, n.origin_task_id, n.promoted_at, "
            "n.current_version_id, v.content, v.version_no, v.source_refs_json, t.head_question AS origin_question "
            "FROM info_nodes n JOIN info_node_versions v ON v.id=n.current_version_id "
            "LEFT JOIN tasks t ON t.id=n.origin_task_id "
            "WHERE n.workspace_id=? AND n.scope='WORKSPACE_REUSABLE' AND n.deleted_at IS NULL "
            "ORDER BY n.promoted_at DESC, n.created_at DESC",
            (workspace_id,),
        )
        items = []
        for r in rows:
            items.append({
                "info_node_id": r["info_node_id"], "kind": r["kind"], "content": r["content"],
                "version_id": r["current_version_id"], "version_no": int(r["version_no"]),
                "origin_task_id": r["origin_task_id"], "origin_question": r["origin_question"] or "",
                "promoted_at": r["promoted_at"], "source_refs": json.loads(r["source_refs_json"] or "[]"),
            })
        return {"workspace_id": workspace_id, "items": items, "allowed_kinds": sorted(REUSABLE_INFO_KINDS)}

    @app.post("/api/v1/panel/tasks/{task_id}/info-nodes/{info_node_id}/promote")
    async def panel_promote_info_node(task_id: str, info_node_id: str, request: Request):
        sess = panel_session(request, csrf=True)
        uow = UnitOfWork(db)
        now = now_iso()
        with uow.transaction():
            task = uow.require_task(task_id)
            ref = uow.query_one(
                "SELECT r.id, n.kind, n.scope, n.workspace_id, n.sensitivity, n.current_version_id "
                "FROM task_info_references r JOIN info_nodes n ON n.id=r.info_node_id "
                "WHERE r.task_id=? AND r.info_node_id=? AND n.deleted_at IS NULL",
                (task_id, info_node_id),
            )
            if ref is None:
                raise ValidationError("info node not found in task", details=i18n_details("infoNode.notFound"))
            if ref["kind"] not in REUSABLE_INFO_KINDS:
                raise ValidationError("this info kind cannot be promoted to the user layer", details=i18n_details("infoNode.promoteNotAllowed"))
            if ref["scope"] == "WORKSPACE_REUSABLE":
                return {"ok": True, "already": True, "info_node_id": info_node_id}
            from ...domain.events import EventWriter
            actor_type = sess.get("actor_type") or "PANEL_USER"
            source_channel = sess.get("source_channel") or "panel"
            writer = EventWriter(uow)
            ev = writer.append(
                event_type="InfoNodePromoted", workspace_id=task["workspace_id"], task_id=task_id,
                payload={
                    "info_node_id": info_node_id, "version_id": ref["current_version_id"],
                    "challenge_id": "panel_direct:" + str(sess.get("session_id") or "panel"),
                    "promoted_by_actor_type": actor_type, "confirmation_basis": "PANEL_DIRECT_CONFIRMATION",
                },
                actor_type=actor_type, actor_id=str(sess.get("session_id") or "panel"),
                source_channel=source_channel, aggregate_revision=int(task["revision"]), occurred_at=now,
            )
            uow.execute(
                "UPDATE info_nodes SET scope='WORKSPACE_REUSABLE', promoted_at=?, promoted_by_event_id=?, updated_at=? "
                "WHERE id=? AND workspace_id=?",
                (now, ev["event_id"], now, info_node_id, task["workspace_id"]),
            )
            bump_graph_revision(uow, task_id)
        return {"ok": True, "info_node_id": info_node_id, "scope": "WORKSPACE_REUSABLE", "promoted_at": now}

    @app.post("/api/v1/panel/tasks/{task_id}/info-references")
    async def panel_add_info_reference(task_id: str, request: Request):
        sess = panel_session(request, csrf=True)
        body = await json_body(request)
        info_node_id = str(body.get("info_node_id") or "")
        if not info_node_id:
            raise ValidationError("info_node_id is required")
        uow = UnitOfWork(db)
        now = now_iso()
        with uow.transaction():
            task = uow.require_task(task_id)
            node = uow.query_one(
                "SELECT id, scope, workspace_id, current_version_id FROM info_nodes WHERE id=? AND deleted_at IS NULL",
                (info_node_id,),
            )
            if node is None or node["workspace_id"] != task["workspace_id"]:
                raise ValidationError("reusable info node not found in this workspace", details=i18n_details("infoNode.reusableNotFound"))
            if node["scope"] != "WORKSPACE_REUSABLE":
                raise ValidationError("only WORKSPACE_REUSABLE info nodes can be added to another task", details=i18n_details("infoNode.notReusable"))
            existing = uow.query_one(
                "SELECT id FROM task_info_references WHERE task_id=? AND info_node_id=?",
                (task_id, info_node_id),
            )
            if existing is not None:
                uow.execute(
                    "UPDATE task_info_references SET context_visible=1, updated_at=? WHERE id=?",
                    (now, existing["id"]),
                )
                bump_graph_revision(uow, task_id)
                return {"ok": True, "already": True, "reference_id": existing["id"]}
            ref_id = new_id("tref")
            from ...domain.events import EventWriter
            actor_type = sess.get("actor_type") or "PANEL_USER"
            source_channel = sess.get("source_channel") or "panel"
            EventWriter(uow).append(
                event_type="InfoReferenceCreated", workspace_id=task["workspace_id"], task_id=task_id,
                payload={
                    "info_node_id": info_node_id, "info_node_version_id": node["current_version_id"],
                    "activation_state": "ACTIVE", "activation_reason": "USER_CONFIRMED",
                },
                actor_type=actor_type, actor_id=str(sess.get("session_id") or "panel"),
                source_channel=source_channel, aggregate_revision=int(task["revision"]), occurred_at=now,
            )
            uow.execute(
                "INSERT INTO task_info_references(id,task_id,info_node_id,info_node_version_id,activation_state,"
                "activation_reason,context_visible,created_by_analysis_id,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (ref_id, task_id, info_node_id, node["current_version_id"], "ACTIVE", "USER_CONFIRMED", 1, None, now, now),
            )
            bump_graph_revision(uow, task_id)
        return {"ok": True, "reference_id": ref_id, "info_node_id": info_node_id}

    @app.get("/api/v1/panel/tasks/{task_id}/context")
    def panel_context(task_id: str, request: Request):
        panel_session(request)
        uow, row = _task_or_404(task_id)
        pkt = context.build(workspace_id=row["workspace_id"], task_id=task_id, purpose="turn")
        # Summary view only: never expose pending raw answer text here.
        return {
            "context_revision": pkt["context_revision"],
            "generated_at": pkt["generated_at"],
            "purpose": pkt["purpose"],
            "task_revision": pkt["task_revision"],
            "turn": {
                "state": pkt["turn"]["state"],
                "next_expected_action": pkt["turn"]["next_expected_action"],
                "has_pending_analysis": pkt["turn"]["pending_analysis"] is not None,
            },
            "coverage": pkt["coverage"],
            "budgets": pkt["budgets"],
            "data_handling": pkt["data_handling"],
            "enabled_info_versions": pkt["enabled_info_versions"],
            "conflicts": pkt["conflicts"],
            "recent_events": pkt["recent_events"],
            "evidence": [],
            "todos": [],
        }

    @app.post("/api/v1/confirmations/{challenge_id}/approve")
    async def confirm_approve(challenge_id: str, request: Request):
        sess = panel_session(request, csrf=True)
        return confirmations.approve(challenge_id, session=sess)

    @app.post("/api/v1/confirmations/{challenge_id}/reject")
    async def confirm_reject(challenge_id: str, request: Request):
        sess = panel_session(request, csrf=True)
        return confirmations.reject(challenge_id, session=sess)

    @app.post("/api/v1/panel/tasks/{task_id}/export")
    async def panel_export(task_id: str, request: Request):
        sess = panel_session(request, csrf=True)
        body = await json_body(request)
        uow, row = _task_or_404(task_id)
        fmt = body.get("format", "markdown")
        preset = body.get("preset", "conclusion")
        expected = body.get("expected_revision", row["revision"])
        from ...application.export_service import ExportService
        from ...i18n import resolve_lang
        svc = ExportService(db, config)
        lang = resolve_lang(body.get("lang"), request.headers.get("accept-language"))
        return svc.export_task({
            "idempotency_key": f"panel-{new_id('evt')}",
            "expected_revision": int(expected),
            "workspace_id": row["workspace_id"], "task_id": task_id,
            "format": fmt, "preset": preset,
            "include_raw_quotes": bool(body.get("include_raw_quotes", False)),
            "include_evidence": True,
            "lang": lang,
        }, actor={"actor_type": "PANEL_USER", "source_channel": "panel", "actor_id": sess["session_id"]},
            panel_direct=True)

    @app.get("/api/v1/panel/exports/{export_artifact_id}/download")
    def panel_download(export_artifact_id: str, request: Request):
        panel_session(request)
        uow = UnitOfWork(db)
        row = uow.query_one("SELECT * FROM export_artifacts WHERE id=?", (export_artifact_id,))
        if row is None:
            from ...errors import NotFoundError
            raise NotFoundError("export artifact not found")
        rel = row["rel_path"]
        if rel.startswith("exports/"):
            rel = rel[len("exports/"):]
        try:
            path = security.safe_join(config.exports_dir, rel)
        except ValidationError:
            from ...errors import NotFoundError
            raise NotFoundError("export artifact not found")
        if not path.exists() or not path.is_file():
            from ...errors import NotFoundError
            raise NotFoundError("export file missing")
        return FileResponse(path, filename=row["file_name"])

    # internal endpoints used by CLI/MCP bridge are registered by separate modules

    def _require_host_agent(request: Request) -> dict[str, Any]:
        auth_header = request.headers.get("authorization", "")
        token = None
        if auth_header.lower().startswith("bearer "):
            token = auth_header.split(" ", 1)[1].strip()
        actor = auth.authenticate_bearer(token)
        if actor.get("token_kind") != "agent":
            raise ForbiddenError("agent token required")
        return actor

    @app.get("/api/v1/panel/mode")
    def panel_mode_status(request: Request):
        panel_session(request)
        return panel_mode.status()

    @app.post("/internal/mcp/tools/{tool_name}")
    async def internal_mcp_tool(tool_name: str, request: Request):
        auth_header = request.headers.get("authorization", "")
        token = None
        if auth_header.lower().startswith("bearer "):
            token = auth_header.split(" ", 1)[1].strip()
        try:
            actor = auth.authenticate_bearer(token)
        except AuthError as err:
            return JSONResponse({"error": err.to_dict()}, status_code=401, headers=security.security_headers())
        if actor.get("token_kind") != "agent":
            return JSONResponse(
                {"error": {"code": "FORBIDDEN", "message": "agent token required", "details": {}}},
                status_code=403, headers=security.security_headers(),
            )
        try:
            body = await request.json()
        except Exception:
            body = None
        if not isinstance(body, dict):
            from ...adapters.mcp import envelopes as mcp_envelopes
            return JSONResponse(
                mcp_envelopes.error_envelope(
                    "JSON body must be an object", request_id=mcp_envelopes.request_id(), code="SCHEMA_VIOLATION"
                ),
                headers=security.security_headers(),
            )
        from ...adapters.mcp.dispatch import dispatch_tool
        if app.state.panel_mode.status()["active"] and tool_name not in _PANEL_MODE_MCP_TOOLS:
            from ...adapters.mcp import envelopes as mcp_envelopes
            env = mcp_envelopes.error_envelope(
                "AskMe 面板模式是只读会话：Agent 只能读取上下文并提交当前 Work Item 对应的结果；"
                "提交回答、选择方向、创建任务、暂停/恢复/导出等操作只能由面板用户完成。",
                request_id=mcp_envelopes.request_id(), code="PANEL_MODE_READ_ONLY",
            )
            return JSONResponse(env, headers=security.security_headers())
        import asyncio as _asyncio
        env = await _asyncio.to_thread(dispatch_tool, app.state, tool_name, body, actor)
        return JSONResponse(env, headers=security.security_headers())

    # Register extracted route modules (learning strategies, graph/branches, results, host bridge).
    from types import SimpleNamespace
    from .routes_learning import register_learning_routes
    from .routes_graph import register_graph_routes
    from .routes_results import register_results_routes
    from .routes_host import register_host_routes
    _route_ctx = SimpleNamespace(
        db=db, config=config, panel_session=panel_session, json_body=json_body,
        task_or_404=_task_or_404, require_host_agent=_require_host_agent,
        panel_mode=panel_mode, host_bindings=host_bindings, host_outbox=host_outbox,
        host_delivery=host_delivery, auth=auth, schedule_panel_shutdown=_schedule_panel_shutdown,
        auto_bind_panel_task=_auto_bind_panel_task, panel_host_offer=_panel_host_offer,
    )
    register_learning_routes(app, _route_ctx)
    register_graph_routes(app, _route_ctx)
    register_results_routes(app, _route_ctx)
    register_host_routes(app, _route_ctx)

    app.state.json_body = json_body
    app.state.panel_session = panel_session
    return app
