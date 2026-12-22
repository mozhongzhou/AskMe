"""Learning-strategy, learning-plan and AI strategy-recommendation routes."""
from __future__ import annotations

import json
import threading
import time
from collections import OrderedDict

from fastapi import Request

from ...application.tasks_service import load_task_settings
from ...application.tx import UnitOfWork
from ...errors import ValidationError, i18n_details
from ...timeutil import now_iso


_PLAN_CACHE: "OrderedDict[tuple, tuple[float, dict]]" = OrderedDict()
_PLAN_CACHE_LOCK = threading.Lock()
_PLAN_CACHE_TTL = 15.0
_PLAN_CACHE_MAX = 32


def _cached_learning_plan(db, uow, task_id: str, sid: str) -> dict:
    from ...application.learning_strategies import get_engine
    from ...application.learning_strategies.composition import get_task_engine, load_task_modifiers
    from ...application.learning_strategies.engine_base import MAX_PLAN_QUESTIONS
    mods = tuple(load_task_modifiers(uow, task_id))
    row = uow.query_one("SELECT revision, graph_revision FROM tasks WHERE id=?", (task_id,))
    rev = int(row["revision"]) if row else 0
    grev = int(row["graph_revision"] or 0) if row else 0
    key = (task_id, sid, mods, rev, grev)
    now_ts = time.time()
    with _PLAN_CACHE_LOCK:
        hit = _PLAN_CACHE.get(key)
        if hit and now_ts - hit[0] < _PLAN_CACHE_TTL:
            _PLAN_CACHE.move_to_end(key)
            return hit[1]
    plan = get_task_engine(uow, task_id).plan(uow, task_id)
    plan = dict(plan)
    plan["items_capped"] = len(plan.get("items") or []) >= MAX_PLAN_QUESTIONS
    with _PLAN_CACHE_LOCK:
        _PLAN_CACHE[key] = (now_ts, plan)
        _PLAN_CACHE.move_to_end(key)
        while len(_PLAN_CACHE) > _PLAN_CACHE_MAX:
            _PLAN_CACHE.popitem(last=False)
    return plan


def register_learning_routes(app, ctx) -> None:
    db = ctx.db
    config = ctx.config
    panel_session = ctx.panel_session
    json_body = ctx.json_body
    _require_host_agent = ctx.require_host_agent
    _task_or_404 = ctx.task_or_404

    @app.get("/api/v1/panel/learning-strategies")
    def panel_learning_strategies(request: Request):
        panel_session(request)
        from ...application.learning_strategies import DEFAULT_STRATEGY_ID, list_strategies
        from ...application.learning_strategies.composition import COMPOSABLE_MODIFIERS, MAX_MODIFIERS
        return {
            "default_id": DEFAULT_STRATEGY_ID,
            "strategies": list_strategies(),
            "modifier_ids": list(COMPOSABLE_MODIFIERS),
            "max_modifiers": MAX_MODIFIERS,
        }

    @app.get("/api/v1/panel/tasks/{task_id}/learning-plan")
    def panel_task_learning_plan(task_id: str, request: Request, limit: int = 100, offset: int = 0):
        panel_session(request)
        uow, row = _task_or_404(task_id)
        from ...application.learning_strategies import get_strategy
        from ...application.learning_strategies.engine_base import task_strategy_id
        sid = task_strategy_id(uow, task_id)
        strategy = get_strategy(sid)
        from ...application.learning_strategies.composition import load_task_modifiers
        mod_ids = load_task_modifiers(uow, task_id)
        plan = _cached_learning_plan(db, uow, task_id, sid)
        all_items = list(plan.get("items") or [])
        total = len(all_items)
        limit = max(1, min(500, int(limit)))
        offset = max(0, int(offset))
        page = all_items[offset:offset + limit]
        plan_view = dict(plan)
        plan_view["items"] = page
        plan_view["items_total"] = total
        plan_view["limit"] = limit
        plan_view["offset"] = offset
        plan_view["has_more"] = offset + limit < total
        return {
            "task_id": task_id,
            "strategy": {"id": strategy.id, "name": strategy.name, "icon": strategy.icon,
                         "tagline": strategy.tagline, "loop": list(strategy.loop),
                         "modifiers": mod_ids},
            "plan": plan_view,
        }

    @app.put("/api/v1/panel/tasks/{task_id}/learning-strategy")
    async def panel_task_learning_strategy(task_id: str, request: Request):
        panel_session(request, csrf=True)
        body = await json_body(request)
        strategy_id = str(body.get("strategy_id") or "").strip()
        from ...application.learning_strategies import STRATEGIES, get_strategy
        from ...application.learning_strategies.composition import (
            COMPOSABLE_MODIFIERS, MAX_MODIFIERS, MODIFIERS_KEY, load_task_modifiers,
        )
        if strategy_id not in STRATEGIES:
            raise ValidationError("unknown learning strategy", details=i18n_details("learning.unknownStrategy"))
        uow = UnitOfWork(db)
        row = uow.query_one("SELECT id FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,))
        if row is None:
            raise ValidationError("task not found", details=i18n_details("task.notFound"))
        if "modifiers" in body:
            raw_mods = body.get("modifiers")
            if raw_mods is None:
                raw_mods = []
            if not isinstance(raw_mods, list):
                raise ValidationError("modifiers must be an array", details=i18n_details("learning.modifiersInvalid"))
            mod_ids: list[str] = []
            for item in raw_mods:
                mid = str(item or "").strip()
                if mid not in COMPOSABLE_MODIFIERS:
                    raise ValidationError(f"unknown learning strategy modifier: {mid}", details=i18n_details("learning.modifierUnknown", modifier=mid))
                if mid == strategy_id:
                    raise ValidationError("modifier must differ from the primary strategy", details=i18n_details("learning.modifierSame"))
                if mid not in mod_ids:
                    mod_ids.append(mid)
            if len(mod_ids) > MAX_MODIFIERS:
                raise ValidationError(f"at most {MAX_MODIFIERS} modifiers are allowed", details=i18n_details("learning.modifiersTooMany", max=MAX_MODIFIERS))
        else:
            mod_ids = load_task_modifiers(uow, task_id)
            mod_ids = [m for m in mod_ids if m != strategy_id]
        now = now_iso()
        with uow.transaction():
            def _set_setting(key: str, value: object) -> None:
                raw = json.dumps(value, ensure_ascii=False)
                cur = uow.execute(
                    "UPDATE task_settings SET value_json=?, updated_at=? WHERE task_id=? AND key=?",
                    (raw, now, task_id, key),
                )
                if cur.rowcount == 0:
                    uow.execute(
                        "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?)",
                        (task_id, key, raw, now),
                    )
            _set_setting("learning.strategy", strategy_id)
            _set_setting(MODIFIERS_KEY, mod_ids)
        strategy = get_strategy(strategy_id)
        return {"ok": True, "task_id": task_id, "learning_strategy": strategy_id, "name": strategy.name,
                "modifiers": mod_ids}

    @app.post("/api/v1/panel/tasks/{task_id}/recommend-strategy")
    async def panel_request_strategy_recommendation(task_id: str, request: Request):
        """Button-triggered one-shot LLM recommendation of the learning strategy."""
        panel_session(request, csrf=True)
        body = await json_body(request)
        if not isinstance(body, dict):
            body = {}
        apply = bool(body.get("apply", True))
        from ...application.learning_strategies.registry import STRATEGIES
        from ...application.learning_strategies.recommendation import (
            REQUEST_KEY, RESULT_KEY, material_excerpt, upsert_setting,
        )
        uow = UnitOfWork(db)
        now = now_iso()
        with uow.transaction():
            task = uow.require_task(task_id)
            settings = load_task_settings(uow, task_id)
            payload = {
                "status": "PENDING", "requested_at": now,
                "question": task["head_question"], "description": task["description"] or "",
                "task_mode": str(settings.get("task.mode") or "handoff"),
                "material_excerpt": material_excerpt(settings),
                "apply": apply, "strategy_count": len(STRATEGIES),
            }
            upsert_setting(uow, task_id, REQUEST_KEY, payload, now)
            uow.execute("DELETE FROM task_settings WHERE task_id=? AND key=?", (task_id, RESULT_KEY))
        return {"status": "PENDING"}

    @app.get("/api/v1/panel/tasks/{task_id}/recommend-strategy")
    async def panel_get_strategy_recommendation(task_id: str, request: Request):
        panel_session(request)
        from ...application.learning_strategies.recommendation import REQUEST_KEY, RESULT_KEY
        uow = UnitOfWork(db)
        result = uow.query_one("SELECT value_json FROM task_settings WHERE task_id=? AND key=?", (task_id, RESULT_KEY))
        if result:
            return {**json.loads(result["value_json"]), "task_id": task_id}
        req = uow.query_one("SELECT value_json FROM task_settings WHERE task_id=? AND key=?", (task_id, REQUEST_KEY))
        if req and (json.loads(req["value_json"]) or {}).get("status") == "PENDING":
            return {"status": "PENDING", "task_id": task_id}
        return {"status": "NONE", "task_id": task_id}

    @app.get("/internal/host/strategy-recommendations")
    async def internal_strategy_recommendations(request: Request, binding_id: str = ""):
        _require_host_agent(request)
        from ...application.learning_strategies.recommendation import REQUEST_KEY, compact_catalog
        uow = UnitOfWork(db)
        binding = uow.query_one("SELECT * FROM host_bindings WHERE id=?", (binding_id,)) if binding_id else None
        if binding is None:
            return {"items": []}
        task_id = binding["task_id"]
        row = uow.query_one("SELECT value_json FROM task_settings WHERE task_id=? AND key=?", (task_id, REQUEST_KEY))
        if not row:
            return {"items": []}
        req = json.loads(row["value_json"]) or {}
        if req.get("status") != "PENDING":
            return {"items": []}
        return {"items": [{
            "task_id": task_id,
            "question": req.get("question") or "",
            "description": req.get("description") or "",
            "task_mode": req.get("task_mode") or "handoff",
            "material_excerpt": req.get("material_excerpt") or "",
            "apply": bool(req.get("apply", True)),
            "strategies": compact_catalog(),
        }]}

    @app.post("/internal/host/strategy-recommendations/{task_id}/complete")
    async def internal_complete_strategy_recommendation(task_id: str, request: Request):
        _require_host_agent(request)
        from ...application.learning_strategies.recommendation import (
            REQUEST_KEY, RESULT_KEY, complete_payload, upsert_setting,
        )
        from ...application.learning_strategies.composition import load_task_modifiers
        body = await json_body(request)
        if not isinstance(body, dict):
            body = {}
        now = now_iso()
        uow = UnitOfWork(db)
        req_row = uow.query_one("SELECT value_json FROM task_settings WHERE task_id=? AND key=?", (task_id, REQUEST_KEY))
        req = json.loads(req_row["value_json"]) if req_row else {}
        apply = bool((req or {}).get("apply", True))
        result = complete_payload(task_id, body, now=now, apply=apply)
        with uow.transaction():
            if req_row:
                req["status"] = "DONE" if result["status"] == "DONE" else "FAILED"
                upsert_setting(uow, task_id, REQUEST_KEY, req, now)
            if result["status"] == "DONE" and apply:
                existing_task = uow.query_one("SELECT id FROM tasks WHERE id=? AND deleted_at IS NULL", (task_id,))
                if existing_task is not None:
                    learning_row = uow.query_one(
                        "SELECT key FROM task_settings WHERE task_id=? AND key='learning.strategy'", (task_id,)
                    )
                    raw = json.dumps(result["strategy_id"])
                    if learning_row:
                        uow.execute("UPDATE task_settings SET value_json=?, updated_at=? WHERE task_id=? AND key='learning.strategy'", (raw, now, task_id))
                    else:
                        uow.execute("INSERT INTO task_settings(task_id,key,value_json,updated_at) VALUES (?,?,?,?)", (task_id, "learning.strategy", raw, now))
                    result["applied"] = True
                    result["applied_at"] = now
            if "applied" not in result:
                result["applied"] = False
            try:
                result["modifiers"] = load_task_modifiers(uow, task_id)
            except Exception:
                result["modifiers"] = []
            upsert_setting(uow, task_id, RESULT_KEY, result, now)
        return {"ok": True, **result}
