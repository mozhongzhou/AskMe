"""Host bridge, panel-mode and host-binding routes."""
from __future__ import annotations

import json

from fastapi import Request

from ...application.host_binding_service import binding_view
from ...application.tx import UnitOfWork
from ...timeutil import now_iso


def register_host_routes(app, ctx) -> None:
    db = ctx.db
    config = ctx.config
    panel_session = ctx.panel_session
    json_body = ctx.json_body
    _task_or_404 = ctx.task_or_404
    _require_host_agent = ctx.require_host_agent
    panel_mode = ctx.panel_mode
    host_bindings = ctx.host_bindings
    host_outbox = ctx.host_outbox
    host_delivery = ctx.host_delivery
    auth = ctx.auth
    _schedule_panel_shutdown = ctx.schedule_panel_shutdown
    _auto_bind_panel_task = ctx.auto_bind_panel_task
    _panel_host_offer = ctx.panel_host_offer

    @app.get("/internal/host/method-recommendations")
    async def internal_method_recommendations(request: Request, binding_id: str = ""):
        _require_host_agent(request)
        from ...application.questioning import method_catalog, task_mode as get_task_mode
        uow = UnitOfWork(db)
        binding = uow.query_one("SELECT * FROM host_bindings WHERE id=?", (binding_id,)) if binding_id else None
        if binding is None:
            return {"items": []}
        task_id = binding["task_id"]
        row = uow.query_one("SELECT value_json FROM task_settings WHERE task_id=? AND key='recommendation.method.request'", (task_id,))
        if not row:
            return {"items": []}
        req = json.loads(row["value_json"]) or {}
        if req.get("status") != "PENDING":
            return {"items": []}
        task = uow.query_one("SELECT head_question FROM tasks WHERE id=?", (task_id,))
        mode = get_task_mode(uow, task_id)
        return {"items": [{"task_id": task_id, "question": task["head_question"] if task else "", "task_mode": mode, "methods": method_catalog(mode)}]}

    @app.post("/internal/host/agent-status")
    async def internal_agent_status(request: Request):
        _require_host_agent(request)
        body = await json_body(request)
        binding_id = str(body.get("binding_id") or "")
        uow = UnitOfWork(db)
        binding = uow.query_one("SELECT * FROM host_bindings WHERE id=?", (binding_id,)) if binding_id else None
        if binding is None:
            return {"ok": False}
        now = now_iso()
        bview = binding_view(dict(binding))
        payload = {
            "binding_id": binding_id,
            "task_id": binding["task_id"],
            "session_id": body.get("session_id") or binding["session_id"],
            "model": str(body.get("model") or ""),
            "thinking": str(body.get("thinking") or ""),
            "platform": str(body.get("platform") or ""),
            "host_kind": bview["host_kind"],
            "surface": bview["surface"] or "",
            "updated_at": now,
        }
        with uow.transaction():
            existing = uow.query_one("SELECT key FROM task_settings WHERE task_id=? AND key='agent.status'", (binding["task_id"],))
            if existing:
                uow.execute("UPDATE task_settings SET value_json=?, updated_at=? WHERE task_id=? AND key='agent.status'", (json.dumps(payload, ensure_ascii=False), now, binding["task_id"]))
            else:
                uow.execute("INSERT INTO task_settings(task_id,key,value_json,updated_at) VALUES (?,?,?,?)", (binding["task_id"], "agent.status", json.dumps(payload, ensure_ascii=False), now))
        return {"ok": True}

    @app.post("/internal/host/trace")
    async def internal_append_trace(request: Request):
        _require_host_agent(request)
        body = await json_body(request)
        task_id = str(body.get("task_id") or "")
        content = str(body.get("content") or "").strip()[:4000]
        if not task_id or not content:
            return {"ok": False}
        now = now_iso()
        uow = UnitOfWork(db)
        with uow.transaction():
            uow.execute(
                "INSERT INTO agent_trace_events(task_id,work_item_id,kind,content,created_at) VALUES (?,?,?,?,?)",
                (task_id, str(body.get("work_item_id") or ""), str(body.get("kind") or "info")[:30], content, now),
            )
        return {"ok": True}

    @app.post("/internal/host/method-recommendations/{task_id}/complete")
    async def internal_complete_method_recommendation(task_id: str, request: Request):
        _require_host_agent(request)
        from ...application.questioning import canonical_method_id, method_catalog, task_mode as get_task_mode
        body = await json_body(request)
        now = now_iso()
        uow = UnitOfWork(db)
        mode = get_task_mode(uow, task_id)
        valid = {m["id"] for m in method_catalog(mode)}
        if body.get("error"):
            result = {"status": "FAILED", "error": str(body["error"])[:300], "at": now}
        else:
            method = str(body.get("method") or "")
            canonical = canonical_method_id(mode, method)
            if canonical not in valid or canonical == "custom":
                raise ValidationError("unknown questioning method")
            result = {"status": "DONE", "method": canonical, "reason": str(body.get("reason") or "")[:500], "at": now}
        with uow.transaction():
            req_row = uow.query_one("SELECT value_json FROM task_settings WHERE task_id=? AND key='recommendation.method.request'", (task_id,))
            if req_row:
                req = json.loads(req_row["value_json"]) or {}
                req["status"] = "DONE" if result["status"] == "DONE" else "FAILED"
                uow.execute("UPDATE task_settings SET value_json=?, updated_at=? WHERE task_id=? AND key='recommendation.method.request'", (json.dumps(req, ensure_ascii=False), now, task_id))
            existing = uow.query_one("SELECT key FROM task_settings WHERE task_id=? AND key='recommendation.method.result'", (task_id,))
            if existing:
                uow.execute("UPDATE task_settings SET value_json=?, updated_at=? WHERE task_id=? AND key='recommendation.method.result'", (json.dumps(result, ensure_ascii=False), now, task_id))
            else:
                uow.execute("INSERT INTO task_settings(task_id,key,value_json,updated_at) VALUES (?,?,?,?)", (task_id, "recommendation.method.result", json.dumps(result, ensure_ascii=False), now))
        return {"ok": True}

    @app.get("/api/v1/panel/tasks/{task_id}/host-binding")
    def panel_task_host_binding(task_id: str, request: Request):
        sess = panel_session(request)
        _task_or_404(task_id)
        status = host_bindings.binding_status_for_panel(task_id)
        if status.get("connected"):
            uow = UnitOfWork(db)
            srow = uow.query_one("SELECT launch_host_offer_id FROM panel_sessions WHERE id=?", (sess["session_id"],))
            offer_id = srow["launch_host_offer_id"] if srow is not None else None
            offer = host_bindings.offer_for_offer_id(offer_id) if offer_id else None
            active = host_bindings.active_binding_for_task(task_id)
            if offer is not None and active is not None and active["status"] == "ACTIVE":
                if (active["profile_home_hash"] != offer["profile_home_hash"]
                        or active["session_key"] != offer["session_key"]):
                    status = dict(status)
                    status.update(connected=False, status="stale", needs_reconnect=True)
        return status

    @app.post("/api/v1/panel/tasks/{task_id}/host-binding/request")
    async def panel_host_binding_request(task_id: str, request: Request):
        panel_session(request, csrf=True)
        uow, row = _task_or_404(task_id)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        result = host_bindings.create_binding_request(
            row["workspace_id"], task_id, replace_existing=bool(body.get("replace_existing", False))
        )
        return {
            "task_id": task_id, "code": result["code"],
            "expires_at": result["expires_at"], "ttl_seconds": result["ttl_seconds"],
        }

    @app.get("/api/v1/panel/auto-connect/pending")
    async def panel_auto_connect_pending(request: Request):
        panel_session(request)
        uow = UnitOfWork(db)
        now = now_iso()
        row = uow.query_one(
            "SELECT id FROM host_auto_connect_offers WHERE used_at IS NULL AND expires_at > ? "
            "ORDER BY created_at DESC, id DESC LIMIT 1", (now,),
        )
        return {"available": row is not None, "offer_id": row["id"] if row is not None else None}

    @app.post("/api/v1/panel/tasks/{task_id}/host-binding/auto")
    async def panel_host_binding_auto(task_id: str, request: Request):
        """Bind this task to the host Agent session that launched the Panel (no code)."""
        sess = panel_session(request, csrf=True)
        _task_or_404(task_id)
        return _auto_bind_panel_task(task_id, sess)

    @app.post("/api/v1/panel/tasks/{task_id}/host-binding/revoke")
    async def panel_host_binding_revoke(task_id: str, request: Request):
        panel_session(request, csrf=True)
        _task_or_404(task_id)
        host_bindings.revoke_active_for_task(task_id, reason="USER_REVOKED")
        return {"ok": True, "host_binding": host_bindings.binding_status_for_panel(task_id)}

    @app.post("/internal/panel/open")
    async def internal_panel_open(request: Request):
        """Open the standalone Panel in the system default browser (one HTTP call)."""
        _require_host_agent(request)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        from ...application.launch_service import open_panel_in_browser
        result = open_panel_in_browser(
            app.state.db, app.state.config,
            workspace_id=body.get("workspace_id"), task_id=body.get("task_id"),
            purpose=body.get("purpose"),
        )
        return {"ok": True, **result}

    @app.post("/internal/shutdown")
    async def internal_shutdown(request: Request):
        """Graceful full shutdown for a panel-managed daemon (agent token only)."""
        _require_host_agent(request)
        panel_mode.deactivate(all_sessions=True)
        app.state.panel_ever_active = True
        _schedule_panel_shutdown(0.2, force=True)
        return {"ok": True, "shutting_down": True}

    @app.post("/internal/panel-mode/activate")
    async def internal_panel_mode_activate(request: Request):
        _require_host_agent(request)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        result = panel_mode.activate(
            ttl_seconds=body.get("ttl_seconds"),
            label=str(body.get("label") or ""),
            session_id=str(body.get("session_id") or ""),
        )
        app.state.panel_ever_active = True
        return result

    @app.get("/internal/panel-mode/status")
    def internal_panel_mode_status(request: Request, label: str | None = None):
        _require_host_agent(request)
        return panel_mode.internal_status(label=label)

    @app.post("/internal/panel-mode/heartbeat")
    async def internal_panel_mode_heartbeat(request: Request):
        _require_host_agent(request)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        mode_ids = body.get("mode_ids")
        if not isinstance(mode_ids, list) or not mode_ids:
            raise ValidationError("mode_ids must be a non-empty list")
        return panel_mode.heartbeat(mode_ids, ttl_seconds=body.get("ttl_seconds"))

    @app.post("/internal/panel-mode/deactivate")
    async def internal_panel_mode_deactivate(request: Request):
        _require_host_agent(request)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        result = panel_mode.deactivate(
            body.get("mode_id"),
            all_sessions=bool(body.get("all_sessions")),
        )
        if not result.get("active") and not bool(body.get("keep_alive")):
            _schedule_panel_shutdown()
        return result

    @app.post("/internal/host/auto-connect-offers")
    async def internal_host_auto_connect_offer(request: Request):
        _require_host_agent(request)
        body = await json_body(request)
        offer = host_bindings.create_auto_connect_offer(
            profile_name=str(body.get("profile_name") or ""),
            profile_home_hash=str(body.get("profile_home_hash") or ""),
            session_key=str(body.get("session_key") or ""),
            session_id=body.get("session_id"),
            surface=str(body.get("surface") or ""),
            host_kind=str(body.get("host_kind") or ""),
            ttl_seconds=int(body.get("ttl_seconds") or 900),
        )
        return {"ok": True, **offer}

    @app.get("/internal/host/bindings")
    def internal_host_bindings_list(request: Request):
        _require_host_agent(request)
        profile_name = request.query_params.get("profile_name", "")
        profile_home_hash = request.query_params.get("profile_home_hash", "")
        host_kind = request.query_params.get("host_kind", "")
        if not profile_name or not profile_home_hash or not host_kind:
            raise ValidationError("profile_name, profile_home_hash and host_kind are required")
        return {"ok": True, "bindings": host_bindings.list_active_for_profile(
            profile_name=profile_name, profile_home_hash=profile_home_hash, host_kind=host_kind,
        )}

    @app.post("/internal/host/bindings")
    async def internal_host_bind(request: Request):
        _require_host_agent(request)
        body = await json_body(request)
        binding = host_bindings.bind_with_code(
            body.get("code", ""),
            profile_name=body.get("profile_name", ""),
            profile_home_hash=body.get("profile_home_hash", ""),
            session_key=body.get("session_key", ""),
            session_id=body.get("session_id"),
            surface=body.get("surface", ""),
            role=body.get("role", "PRIMARY"),
            host_kind=body.get("host_kind", "gateway"),
        )
        return {"ok": True, "binding": binding}

    @app.get("/internal/host/pending-summary")
    def internal_host_pending_summary(request: Request):
        """Lightweight pending Work Item count for generic-host monitor/hook scripts."""
        _require_host_agent(request)
        host_kind = request.query_params.get("host_kind", "")
        session_key = request.query_params.get("session_key", "")
        if not host_kind:
            raise ValidationError("host_kind is required")
        bindings = host_bindings.active_bindings_for_host(
            host_kind=host_kind, session_key=session_key or None,
        )
        pending = 0
        for binding in bindings:
            try:
                listing = host_outbox.list_for_binding(binding["binding_id"], limit=50)
                pending += len(listing.get("items") or [])
            except Exception:
                continue
        return {"ok": True, "host_kind": host_kind, "bindings": len(bindings), "pending": pending}

    @app.post("/internal/host/bindings/{binding_id}/heartbeat")
    async def internal_host_heartbeat(binding_id: str, request: Request):
        _require_host_agent(request)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        binding = host_bindings.heartbeat(
            binding_id,
            profile_name=body.get("profile_name"),
            profile_home_hash=body.get("profile_home_hash"),
            session_key=body.get("session_key"),
            surface=body.get("surface"),
        )
        return {"ok": True, "binding": binding}

    @app.post("/internal/host/bindings/{binding_id}/stale")
    async def internal_host_stale(binding_id: str, request: Request):
        _require_host_agent(request)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        binding = host_bindings.mark_stale(
            binding_id, reason=str(body.get("reason") or "TARGET_SESSION_NOT_LIVE")
        )
        return {"ok": True, "binding": binding}

    @app.post("/internal/host/bindings/{binding_id}/revoke")
    async def internal_host_revoke(binding_id: str, request: Request):
        _require_host_agent(request)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        binding = host_bindings.revoke_binding(binding_id, reason=str(body.get("reason") or "REVOKED"))
        return {"ok": True, "binding": binding}

    @app.get("/internal/host/outbox")
    def internal_host_outbox(request: Request):
        _require_host_agent(request)
        binding_id = request.query_params.get("binding_id")
        if not binding_id:
            raise ValidationError("binding_id is required")
        try:
            limit = min(max(int(request.query_params.get("limit", "50")), 1), 200)
        except ValueError:
            limit = 50
        result = host_outbox.list_for_binding(binding_id, limit=limit)
        return {"ok": True, **result}

    @app.post("/internal/host/outbox/{outbox_id}/ack")
    async def internal_host_outbox_ack(outbox_id: str, request: Request):
        _require_host_agent(request)
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            body = {}
        result = host_outbox.ack_outbox(outbox_id, binding_id=body.get("binding_id"))
        return {"ok": True, "outbox": result}

    @app.post("/internal/host/work-items/{work_item_id}/claim")
    async def internal_host_claim(work_item_id: str, request: Request):
        _require_host_agent(request)
        body = await json_body(request)
        if not body.get("binding_id"):
            raise ValidationError("binding_id is required")
        result = host_delivery.claim(
            work_item_id, binding_id=body["binding_id"],
            binding_epoch=body.get("binding_epoch"),
        )
        return {"ok": True, **result}

    @app.post("/internal/host/work-items/{work_item_id}/delivered")
    async def internal_host_delivered(work_item_id: str, request: Request):
        _require_host_agent(request)
        body = await json_body(request)
        result = host_delivery.delivered(
            work_item_id, claim_token=str(body.get("claim_token") or ""),
            binding_id=str(body.get("binding_id") or ""),
            binding_epoch=body.get("binding_epoch"),
        )
        return {"ok": True, "work_item": result}

    @app.post("/internal/host/work-items/{work_item_id}/started")
    async def internal_host_started(work_item_id: str, request: Request):
        _require_host_agent(request)
        body = await json_body(request)
        if not body.get("binding_id"):
            raise ValidationError("binding_id is required")
        result = host_delivery.started(
            work_item_id, binding_id=str(body["binding_id"]),
            binding_epoch=body.get("binding_epoch"),
        )
        return {"ok": True, "work_item": result}

    @app.post("/internal/host/work-items/{work_item_id}/delivery-failed")
    async def internal_host_delivery_failed(work_item_id: str, request: Request):
        _require_host_agent(request)
        body = await json_body(request)
        result = host_delivery.delivery_failed(
            work_item_id, claim_token=str(body.get("claim_token") or ""),
            binding_id=str(body.get("binding_id") or ""),
            binding_epoch=body.get("binding_epoch"),
            error_code=str(body.get("error_code") or "INJECT_FAILED"),
            error_message=str(body.get("error_message") or ""),
        )
        return {"ok": True, "work_item": result}

    @app.post("/internal/host/work-items/{work_item_id}/release")
    async def internal_host_release(work_item_id: str, request: Request):
        _require_host_agent(request)
        body = await json_body(request)
        result = host_delivery.release(
            work_item_id, claim_token=str(body.get("claim_token") or ""),
            binding_id=str(body.get("binding_id") or ""),
            binding_epoch=body.get("binding_epoch"),
        )
        return {"ok": True, "work_item": result}

    @app.post("/internal/host/work-items/{work_item_id}/reset")
    async def internal_host_reset(work_item_id: str, request: Request):
        _require_host_agent(request)
        result = host_delivery.reset_attention(work_item_id)
        return {"ok": True, "work_item": result}
