"""Host Bridge outbox service (B5): binding-scoped outbox reads and work-item envelopes."""

from __future__ import annotations

import json
from typing import Any, Mapping

from ..errors import BindingNotActiveError, ValidationError
from ..timeutil import iso, now_iso, parse_iso, utcnow
from .host_binding_service import HostBindingService
from .tx import UnitOfWork
from .work_items_service import WorkItemService, work_item_view

ENVELOPE_FOOTER = (
    "请先读取 AskMe Context，再处理这个工作项。\n"
    "不要把此消息当作用户回答。\n"
    "不要提交 Answer。\n"
    "只有在完成分析后，才提交 AnalysisDelta。"
)
OPENING_ENVELOPE_FOOTER = (
    "请先调用 askme_get_turn_context(purpose=\"work_item\", work_item_id=...) 读取任务、默认追问方式与 opening 指令。\n"
    "不要把此消息当作用户回答。\n"
    "不要提交 Answer 或 AnalysisDelta。\n"
    "只有在生成首批问题后，才调用 askme_commit_initial_candidates（带上 work_item_id）。"
)
RESULT_ENVELOPE_FOOTER = (
    "请先调用 askme_get_result_context(result_request_id) 读取已固定的不可变快照，再生成最终结果。\n"
    "不要把此消息当作用户回答。\n"
    "不要提交 Answer 或 AnalysisDelta。\n"
    "只有在完成生成后，才提交 ResultArtifact（askme_commit_result），并保持 snapshot_id / base_graph_revision / base_graph_hash 不变。"
)


def build_work_item_envelope(
    *,
    event_id: str,
    workspace_id: str,
    work_item: Mapping[str, Any],
) -> str:
    """Fixed, ID-only work-item envelope; never contains raw user text or secrets."""
    footer = (
        RESULT_ENVELOPE_FOOTER if work_item.get("kind") == "RESULT"
        else OPENING_ENVELOPE_FOOTER if work_item.get("kind") == "OPENING"
        else ENVELOPE_FOOTER
    )
    lines = [
        "[AskMe Work Item]",
        f"event_id: {event_id}",
        f"kind: {work_item['kind']}",
        f"workspace_id: {workspace_id}",
        f"task_id: {work_item['task_id']}",
        f"branch_id: {work_item['branch_id'] or ''}",
        f"work_item_id: {work_item['work_item_id'] if 'work_item_id' in work_item.keys() else work_item['id']}",
        f"answer_id: {work_item['answer_id'] or ''}",
        f"analysis_id: {work_item['analysis_id'] or ''}",
        f"result_request_id: {work_item['result_request_id'] or ''}",
        f"base_branch_revision: {work_item['base_branch_revision'] if work_item['base_branch_revision'] is not None else ''}",
        f"base_graph_revision: {work_item['base_graph_revision']}",
        f"base_task_revision: {work_item['base_task_revision']}",
        "",
        footer,
    ]
    return "\n".join(lines)


class HostOutboxService:
    def __init__(self, db: Any, config: Any = None) -> None:
        self.db = db
        self.config = config
        self.bindings = HostBindingService(db, config)
        self.work_items = WorkItemService(db, config)

    def _when(self, now: Any = None) -> str:
        if now is None:
            return now_iso()
        if isinstance(now, str):
            return now
        if hasattr(now, "isoformat"):
            try:
                return iso(now)
            except Exception:
                return now.isoformat()
        return now_iso()

    def _binding(self, binding_id: str, *, now: Any = None) -> Any:
        return self.bindings.require_active_binding(binding_id, now=now)

    def list_for_binding(self, binding_id: str, *, limit: int = 50, now: Any = None) -> dict[str, Any]:
        when = self._when(now)
        self._binding(binding_id, now=when)
        # Recovery/redelivery is time-driven and safe to evaluate on poll.
        self.work_items.recover_expired_claims(now=when)
        self.work_items.enqueue_expired_delivered(now=when)
        self.work_items.sweep_budget_exhausted(now=when)
        binding = self._binding(binding_id, now=when)
        uow = UnitOfWork(self.db)
        rows = uow.query(
            "SELECT o.*, w.kind AS wi_kind, w.status AS wi_status, w.branch_id AS wi_branch_id, "
            "w.answer_id AS wi_answer_id, w.analysis_id AS wi_analysis_id, "
            "w.result_request_id AS wi_result_request_id, "
            "w.base_task_revision AS wi_base_task_revision, w.base_graph_revision AS wi_base_graph_revision, "
            "w.base_branch_revision AS wi_base_branch_revision, w.base_question_revision AS wi_base_question_revision "
            "FROM host_outbox o JOIN work_items w ON w.id=o.work_item_id "
            "WHERE o.task_id=? AND o.binding_epoch=? AND o.binding_id=? "
            "AND o.status IN ('PENDING','RETRYABLE') AND w.status IN ('OPEN','RETRYABLE') "
            "AND (o.available_at IS NULL OR o.available_at<=?) "
            "ORDER BY o.available_at, o.created_at, o.id LIMIT ?",
            (binding["task_id"], int(binding["binding_epoch"]), binding_id, when, int(limit)),
        )
        task = uow.query_one("SELECT workspace_id FROM tasks WHERE id=?", (binding["task_id"],))
        workspace_id = task["workspace_id"] if task is not None else binding["workspace_id"]
        items = []
        for r in rows:
            payload = {}
            try:
                payload = json.loads(r["payload_json"])
            except Exception:
                payload = {}
            work_item = {
                "id": r["work_item_id"],
                "work_item_id": r["work_item_id"],
                "task_id": binding["task_id"],
                "workspace_id": workspace_id,
                "branch_id": r["wi_branch_id"] or r["branch_id"],
                "kind": r["wi_kind"],
                "status": r["wi_status"],
                "answer_id": r["wi_answer_id"],
                "analysis_id": r["wi_analysis_id"],
                "result_request_id": r["wi_result_request_id"],
                "base_task_revision": int(r["wi_base_task_revision"]),
                "base_graph_revision": int(r["wi_base_graph_revision"]),
                "base_branch_revision": r["wi_base_branch_revision"],
                "base_question_revision": r["wi_base_question_revision"],
            }
            items.append({
                "outbox_id": r["id"],
                "event_id": r["event_id"],
                "event_type": r["event_type"],
                "work_item_id": r["work_item_id"],
                "task_id": binding["task_id"],
                "branch_id": r["branch_id"],
                "binding_id": r["binding_id"],
                "binding_epoch": int(r["binding_epoch"]),
                "status": r["status"],
                "available_at": r["available_at"],
                "payload": payload,
                "work_item": work_item,
            })
        return {"binding_id": binding_id, "task_id": binding["task_id"], "items": items, "server_time": now}

    def ack_outbox(self, outbox_id: str, *, binding_id: str | None = None, now: Any = None) -> dict[str, Any]:
        when = self._when(now)
        uow = UnitOfWork(self.db)
        with uow.transaction():
            row = uow.query_one("SELECT * FROM host_outbox WHERE id=?", (outbox_id,))
            if row is None:
                raise ValidationError(f"outbox not found: {outbox_id}")
            if binding_id is not None and row["binding_id"] not in (None, binding_id):
                raise BindingNotActiveError("outbox belongs to another binding")
            if row["status"] == "CANCELLED":
                raise ValidationError("outbox is cancelled")
            uow.execute("UPDATE host_outbox SET acked_at=?, updated_at=? WHERE id=?", (when, when, outbox_id))
            updated = uow.query_one("SELECT * FROM host_outbox WHERE id=?", (outbox_id,))
            return {
                "outbox_id": updated["id"], "event_id": updated["event_id"],
                "work_item_id": updated["work_item_id"], "status": updated["status"],
                "acked_at": updated["acked_at"], "binding_epoch": int(updated["binding_epoch"]),
            }

    def envelope_for_outbox_item(self, item: Mapping[str, Any], *, workspace_id: str) -> str:
        return build_work_item_envelope(
            event_id=item["event_id"], workspace_id=workspace_id, work_item=item["work_item"]
        )
