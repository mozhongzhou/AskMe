"""Graph and interview-branch panel routes."""
from __future__ import annotations

import logging

from fastapi import Request

from ...application.branches_service import list_branches, multi_branch_enabled, reconcile_task_compat_mode
from ...application.graph_projection import build_task_graph
from ...application.tasks_service import load_task_settings
from ...application.tx import UnitOfWork

logger = logging.getLogger(__name__)


def register_graph_routes(app, ctx) -> None:
    db = ctx.db
    config = ctx.config
    panel_session = ctx.panel_session
    _task_or_404 = ctx.task_or_404

    @app.get("/api/v1/panel/tasks/{task_id}/graph")
    def panel_task_graph(task_id: str, request: Request):
        panel_session(request)
        # Time-driven crash recovery: an Agent/host that dies mid-analysis leaves a
        # CLAIMED/DELIVERED work item behind. Sweep expired leases/redeliveries when
        # the panel opens/refreshes so the graph immediately shows the real state
        # (RETRYABLE / NEEDS_ATTENTION) instead of a stale "thinking" node.
        try:
            from ...application.work_items_service import WorkItemService
            svc = WorkItemService(db, config)
            svc.recover_expired_claims()
            svc.enqueue_expired_delivered()
            svc.sweep_budget_exhausted()
        except Exception:
            logger.exception("panel work-item recovery sweep failed")
        try:
            from ...application.review_queue_service import ensure_due_reviews_for_task
            ensure_due_reviews_for_task(db, task_id)
        except Exception:
            logger.exception("due review enqueue failed")
        uow, row = _task_or_404(task_id)
        return build_task_graph(uow, row)

    @app.get("/api/v1/panel/tasks/{task_id}/branches")
    def panel_task_branches(task_id: str, request: Request):
        panel_session(request)
        uow, row = _task_or_404(task_id)
        settings = load_task_settings(uow, task_id)
        branches = list_branches(uow, task_id)
        # reading may sync compat_mode when the feature flag is off
        from ...application.branches_service import sync_task_compat_mode
        row = sync_task_compat_mode(uow, row, config, settings)
        return {
            "task_id": task_id,
            "multi_branch_enabled": multi_branch_enabled(config, settings),
            "compat_mode": row["compat_mode"],
            "branches": branches,
        }

    @app.post("/api/v1/panel/tasks/{task_id}/compat-mode/reconcile")
    async def panel_reconcile_compat(task_id: str, request: Request):
        panel_session(request, csrf=True)
        _task_or_404(task_id)
        uow = UnitOfWork(db)
        with uow.transaction():
            res = reconcile_task_compat_mode(uow, task_id, config)
        return res
