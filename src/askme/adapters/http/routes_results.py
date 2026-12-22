"""Result-request and result-artifact panel routes."""
from __future__ import annotations

import json

from fastapi import Request
from fastapi.responses import Response

from ...application.results_service import ResultService
from ...i18n import normalize_lang
from ...ids import new_id


def register_results_routes(app, ctx) -> None:
    db = ctx.db
    config = ctx.config
    panel_session = ctx.panel_session
    json_body = ctx.json_body
    _task_or_404 = ctx.task_or_404

    @app.get("/api/v1/panel/tasks/{task_id}/result-requests")
    def panel_result_requests(task_id: str, request: Request):
        panel_session(request)
        _task_or_404(task_id)
        svc = ResultService(db, config)
        return {"task_id": task_id, "result_requests": svc.list_result_requests(task_id)}

    @app.post("/api/v1/panel/tasks/{task_id}/result-requests")
    async def panel_request_result(task_id: str, request: Request):
        sess = panel_session(request, csrf=True)
        body = await json_body(request)
        _uow, row = _task_or_404(task_id)
        payload = {
            "idempotency_key": body.get("idempotency_key") or f"panel-result-{new_id('evt')}",
            "workspace_id": row["workspace_id"], "task_id": task_id,
            "requested_by_actor_type": "PANEL_USER", "requested_by_actor_id": sess["session_id"],
        }
        if body.get("expected_revision") is not None:
            payload["expected_revision"] = int(body["expected_revision"])
        res = ResultService(db, config).request_result(
            payload, actor={"actor_type": "PANEL_USER", "source_channel": "panel", "actor_id": sess["session_id"]}
        )
        return res["result_request"]

    @app.get("/api/v1/panel/tasks/{task_id}/result-artifacts")
    def panel_result_artifacts(task_id: str, request: Request):
        panel_session(request)
        _task_or_404(task_id)
        svc = ResultService(db, config)
        return {"task_id": task_id, "artifacts": svc.list_result_artifacts(task_id)}

    @app.get("/api/v1/panel/result-requests/{result_request_id}")
    def panel_result_request_detail(result_request_id: str, request: Request):
        panel_session(request)
        return ResultService(db, config).get_result_request(result_request_id)

    @app.get("/api/v1/panel/result-artifacts/{artifact_id}")
    def panel_result_artifact(artifact_id: str, request: Request):
        panel_session(request)
        return ResultService(db, config).get_artifact(artifact_id)

    @app.get("/api/v1/panel/result-artifacts/{artifact_id}/download")
    def panel_result_artifact_download(artifact_id: str, request: Request, format: str = "md", lang: str = ""):
        panel_session(request)
        svc = ResultService(db, config)
        art = svc.get_artifact(artifact_id)
        if format == "json":
            body = json.dumps(art, ensure_ascii=False, indent=2)
            media = "application/json; charset=utf-8"
            filename = f"{artifact_id}.json"
        else:
            body = (svc.localized_markdown(artifact_id, normalize_lang(lang)) if lang else (art.get("content_markdown") or ""))
            media = "text/markdown; charset=utf-8"
            filename = f"{artifact_id}.md"
        return Response(
            content=body, media_type=media,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
