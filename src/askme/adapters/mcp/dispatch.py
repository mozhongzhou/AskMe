"""Phase 1 MCP tool dispatcher: validation + service routing + envelopes."""

from __future__ import annotations

import hashlib
import secrets
import time
from typing import Any, Mapping

from ...errors import AskMeError, ValidationError
from . import envelopes
from .schemas import phase1_tools, validate_tool_input

READ_ONLY_TOOLS = {
    "askme_list_workspaces", "askme_list_tasks", "askme_get_task", "askme_get_turn_context",
    "askme_get_result_context", "askme_get_panel_launch",
    "askme_host_open_panel", "askme_host_next_work_item", "askme_host_close_panel",
}

GENERIC_HOST_KINDS = ("claude_code", "codex", "generic")
GENERIC_PANEL_LEASE_SECONDS = 12 * 3600


def _generic_profile(hash_input: str) -> str:
    return hashlib.sha256(hash_input.encode("utf-8")).hexdigest()


def _host_open_panel(state: Any, args: Mapping[str, Any]) -> dict[str, Any]:
    from ...application.host_binding_service import HostBindingService
    from ...application.launch_service import create_panel_launch, open_url_in_browser
    host_kind = str(args["host_kind"])
    if host_kind not in GENERIC_HOST_KINDS:
        raise ValidationError(f"unsupported host_kind: {host_kind}")
    profile_name = str(args.get("profile_name") or f"askme-{host_kind}")
    session_key = str(args.get("session_key") or f"{host_kind}-{secrets.token_urlsafe(12)}")
    profile_home_hash = _generic_profile(f"{host_kind}:{profile_name}")
    bindings = HostBindingService(state.db, state.config)
    offer = bindings.create_auto_connect_offer(
        profile_name=profile_name, profile_home_hash=profile_home_hash,
        session_key=session_key, session_id=f"{host_kind}:{session_key}",
        surface="cli", host_kind=host_kind, ttl_seconds=900,
    )
    launch = create_panel_launch(
        state.db, state.config, task_id=args.get("task_id"), offer_id=offer["offer_id"],
    )
    opened = False
    if bool(args.get("open_browser", True)):
        opened = open_url_in_browser(launch["launch_url"])
    lease_activated = False
    pm = getattr(state, "panel_mode", None)
    if pm is not None:
        try:
            pm.activate(
                ttl_seconds=GENERIC_PANEL_LEASE_SECONDS,
                label=f"askme-{host_kind}",
                session_id=session_key,
            )
            lease_activated = True
        except Exception:
            lease_activated = False
    return {
        "host_kind": host_kind,
        "session_key": session_key,
        "profile_name": profile_name,
        "launch_url": launch.get("launch_url"),
        "task_id": launch.get("task_id"),
        "expires_at": launch.get("expires_at"),
        "ttl_seconds": launch.get("ttl_seconds"),
        "auto_connect_available": bool(launch.get("auto_connect_available")),
        "opened": bool(opened),
        "panel_mode_activated": lease_activated,
        "panel_mode_ttl_seconds": GENERIC_PANEL_LEASE_SECONDS,
    }


def _host_next_work_item(state: Any, args: Mapping[str, Any]) -> dict[str, Any]:
    from ...application.host_binding_service import HostBindingService
    from ...application.host_delivery_service import HostDeliveryService
    from ...application.host_outbox_service import HostOutboxService
    host_kind = str(args["host_kind"])
    if host_kind not in GENERIC_HOST_KINDS:
        raise ValidationError(f"unsupported host_kind: {host_kind}")
    session_key = str(args.get("session_key") or "")
    profile_name = args.get("profile_name")
    wait_seconds = min(max(float(args.get("wait_seconds") or 0), 0.0), 15.0)
    limit = max(1, min(int(args.get("limit") or 1), 3))
    deadline = time.monotonic() + wait_seconds
    bindings_svc = HostBindingService(state.db, state.config)
    outbox_svc = HostOutboxService(state.db, state.config)
    delivery_svc = HostDeliveryService(state.db, state.config)
    while True:
        bindings = bindings_svc.active_bindings_for_host(
            host_kind=host_kind, session_key=session_key or None, profile_name=profile_name or None,
        )
        for binding in bindings:
            try:
                listing = outbox_svc.list_for_binding(binding["binding_id"], limit=limit)
            except AskMeError:
                continue
            items = listing.get("items") or []
            if not items:
                continue
            claimed: list[dict[str, Any]] = []
            for item in items[:limit]:
                wi_id = str(item.get("work_item_id") or "")
                if not wi_id:
                    continue
                try:
                    claim = delivery_svc.claim(
                        wi_id, binding_id=binding["binding_id"],
                        binding_epoch=int(binding.get("binding_epoch") or 1),
                    )
                    claim_token = claim.get("claim_token")
                    if not claim_token:
                        continue
                    delivery_svc.delivered(
                        wi_id, claim_token=claim_token, binding_id=binding["binding_id"],
                        binding_epoch=int(binding.get("binding_epoch") or 1),
                    )
                    try:
                        delivery_svc.started(
                            wi_id, binding_id=binding["binding_id"],
                            binding_epoch=int(binding.get("binding_epoch") or 1),
                        )
                    except Exception:
                        pass
                except AskMeError:
                    continue
                wi = item.get("work_item") or {}
                workspace_id = wi.get("workspace_id") or binding.get("workspace_id") or ""
                envelope = ""
                try:
                    envelope = outbox_svc.envelope_for_outbox_item(item, workspace_id=workspace_id)
                except Exception:
                    envelope = ""
                claimed.append({
                    "work_item_id": wi_id,
                    "kind": wi.get("kind") or "",
                    "task_id": wi.get("task_id") or binding.get("task_id") or "",
                    "workspace_id": workspace_id,
                    "branch_id": wi.get("branch_id") or "",
                    "answer_id": wi.get("answer_id"),
                    "analysis_id": wi.get("analysis_id"),
                    "result_request_id": wi.get("result_request_id"),
                    "envelope": envelope,
                })
            if claimed:
                try:
                    bindings_svc.touch_binding(binding["binding_id"])
                except Exception:
                    pass
                return {
                    "host_kind": host_kind, "session_key": session_key,
                    "binding_id": binding["binding_id"], "task_id": binding["task_id"],
                    "workspace_id": claimed[0]["workspace_id"], "items": claimed,
                }
        if time.monotonic() >= deadline or not wait_seconds:
            break
        time.sleep(0.4)
    return {"host_kind": host_kind, "session_key": session_key, "items": []}


def _host_close_panel(state: Any, args: Mapping[str, Any]) -> dict[str, Any]:
    from ...application.host_binding_service import HostBindingService
    host_kind = str(args["host_kind"])
    session_key = str(args["session_key"])
    svc = HostBindingService(state.db, state.config)
    revoked: list[str] = []
    for binding in svc.active_bindings_for_host(host_kind=host_kind, session_key=session_key):
        try:
            svc.revoke_binding(binding["binding_id"], reason="HOST_CLOSED")
            revoked.append(binding["binding_id"])
        except AskMeError:
            continue
    pm = getattr(state, "panel_mode", None)
    lease_active = None
    if pm is not None:
        try:
            status = pm.deactivate_by_session(session_key)
            lease_active = bool(status.get("active"))
        except Exception:
            pass
    return {
        "closed": True, "host_kind": host_kind, "session_key": session_key,
        "revoked_binding_ids": revoked, "panel_mode_active": lease_active,
    }


def _task_revision(state: Any, task_id: str | None) -> int | None:
    if not task_id:
        return None
    row = state.db.query_one("SELECT revision FROM tasks WHERE id=?", (task_id,))
    return int(row["revision"]) if row is not None else None


def dispatch_tool(state: Any, tool_name: str, arguments: Any, actor: Mapping[str, Any]) -> dict[str, Any]:
    rid = envelopes.request_id()
    try:
        if tool_name not in phase1_tools():
            return envelopes.error_envelope(
                f"tool not registered in Phase 1: {tool_name}", request_id=rid, code="TOOL_NOT_AVAILABLE"
            )
        validate_tool_input(tool_name, arguments)
        args = dict(arguments)
        cfg = state.config

        replayed = False
        idem_key = args.get("idempotency_key")
        if idem_key:
            row = state.db.query_one(
                "SELECT 1 FROM idempotency_records WHERE tool_name=? AND idempotency_key=?",
                (tool_name, idem_key),
            )
            replayed = row is not None

        result: dict[str, Any]
        if tool_name == "askme_list_workspaces":
            result = state.tasks.list_workspaces()
        elif tool_name == "askme_list_tasks":
            result = state.tasks.list_tasks(
                workspace_id=args["workspace_id"], status=args.get("status"),
                limit=int(args.get("limit", 50)), cursor=args.get("cursor"),
            )
        elif tool_name == "askme_create_task":
            result = state.tasks.create_task(args, actor=actor)
        elif tool_name == "askme_get_task":
            result = state.tasks.get_task(workspace_id=args["workspace_id"], task_id=args["task_id"])
        elif tool_name == "askme_get_turn_context":
            result = state.context.build(
                workspace_id=args["workspace_id"], task_id=args["task_id"],
                purpose=args.get("purpose", "turn"), question_id=args.get("question_id"),
                branch_id=args.get("branch_id"), work_item_id=args.get("work_item_id"),
            )
        elif tool_name == "askme_commit_initial_candidates":
            result = state.cands.commit_initial_candidates(args, actor=actor)
        elif tool_name == "askme_submit_answer":
            from ...application.answers_service import AnswerService
            result = AnswerService(state.db, cfg).submit_answer(args, actor=actor)
        elif tool_name == "askme_commit_analysis":
            from ...application.analysis_service import AnalysisService
            result = AnalysisService(state.db, cfg).commit_analysis(args, actor=actor)
        elif tool_name == "askme_select_candidates":
            result = state.cands.select_candidates(args, actor=actor)
        elif tool_name == "askme_defer_candidates":
            result = state.cands.defer_candidates(args, actor=actor)
        elif tool_name == "askme_pause_task":
            result = state.tasks.pause_task(args, actor=actor)
        elif tool_name == "askme_resume_task":
            result = state.tasks.resume_task(args, actor=actor)
        elif tool_name == "askme_export_task":
            from ...application.export_service import ExportService
            result = ExportService(state.db, cfg).export_task(args, actor=actor, panel_direct=False)
        elif tool_name == "askme_abandon_analysis":
            from ...application.results_service import ResultService
            result = ResultService(state.db, cfg).cancel_analysis(args, actor=actor)
        elif tool_name == "askme_get_result_context":
            from ...application.results_service import ResultService
            result = ResultService(state.db, cfg).get_result_context(args["result_request_id"], actor=actor)
        elif tool_name == "askme_commit_result":
            from ...application.results_service import ResultService
            result = ResultService(state.db, cfg).commit_result(args, actor=actor)
        elif tool_name == "askme_host_open_panel":
            result = _host_open_panel(state, args)
        elif tool_name == "askme_host_next_work_item":
            result = _host_next_work_item(state, args)
        elif tool_name == "askme_host_close_panel":
            result = _host_close_panel(state, args)
        elif tool_name == "askme_get_panel_launch":
            from ...application.launch_service import create_panel_launch, open_url_in_browser
            result = create_panel_launch(
                state.db, cfg, workspace_id=args.get("workspace_id"), task_id=args.get("task_id"),
                purpose=args.get("purpose"),
            )
            if args.get("open_browser"):
                result["opened"] = open_url_in_browser(result["launch_url"])
        else:  # pragma: no cover - guarded by phase1_tools membership
            raise ValidationError(f"unknown Phase 1 tool: {tool_name}")

        workspace_id = result.get("workspace_id") if isinstance(result, dict) else None
        if not workspace_id:
            workspace_id = args.get("workspace_id")
            if not workspace_id and isinstance(result.get("task"), dict):
                workspace_id = result["task"].get("workspace_id")
        task_id = args.get("task_id")
        if not task_id and isinstance(result.get("task"), dict):
            task_id = result["task"].get("task_id")
        new_rev = None if tool_name in READ_ONLY_TOOLS else _task_revision(state, task_id)
        env = envelopes.success_envelope(
            result, request_id=rid, workspace_id=workspace_id, task_id=task_id,
            new_revision=new_rev, replayed=replayed,
        )
        return env
    except AskMeError as exc:
        return envelopes.error_envelope(exc, request_id=rid)
    except Exception:  # noqa: BLE001
        return envelopes.error_envelope(
            "internal error", request_id=rid, code="INTERNAL_ERROR", message="internal error",
        )
