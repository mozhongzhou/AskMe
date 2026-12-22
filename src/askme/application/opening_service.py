"""Panel opening: queue an OPENING Work Item so the host Agent generates the first questions.

The Panel never invents opening questions from local templates.  It only validates the
user's chosen default questioning method and creates a durable OPENING Work Item.  The
host Agent reads the Context Packet (including the method instruction), proposes the
first candidate set through ``askme_commit_initial_candidates`` with the work_item_id;
the server then activates those questions and completes the Work Item.
"""

from __future__ import annotations

import json
from typing import Any, Mapping

from ..errors import ValidationError, i18n_details
from ..timeutil import now_iso
from .branches_service import ensure_task_root_branch
from .questioning import (
    TASK_QUESTIONING_CUSTOM_KEY,
    TASK_QUESTIONING_METHOD_KEY,
    canonical_method_id,
    task_custom_method,
    task_mode as get_task_mode,
)
from .tasks_service import load_task_settings
from .tx import UnitOfWork
from .work_items_service import WorkItemService


class OpeningService:
    def __init__(self, db: Any, config: Any = None) -> None:
        self.db = db
        self.config = config

    def request_initial_questions(
        self,
        *,
        task_id: str,
        actor: Mapping[str, Any] | None = None,
        opening_mode: str | None = None,
    ) -> dict[str, Any]:
        """Queue (idempotently) the host work item that generates the opening set."""
        uow = UnitOfWork(self.db)
        with uow.transaction():
            task = uow.require_task(task_id)
            if uow.query_one("SELECT id FROM question_nodes WHERE task_id=? LIMIT 1", (task_id,)):
                return {"seeded": False, "queued": False, "reason": "questions_exist"}
            if uow.query_one("SELECT id FROM candidate_sets WHERE task_id=? LIMIT 1", (task_id,)):
                return {"seeded": False, "queued": False, "reason": "candidates_exist"}
            if task["status"] != "CREATED":
                return {"seeded": False, "queued": False, "reason": "task_not_created"}

            method_row = uow.query_one(
                "SELECT value_json FROM task_settings WHERE task_id=? AND key=?",
                (task_id, TASK_QUESTIONING_METHOD_KEY),
            )
            if method_row is None:
                raise ValidationError("请先点击核心问题设置默认追问方式，再开始追问", details=i18n_details("opening.methodRequired"))
            try:
                chosen_method = json.loads(method_row["value_json"])
            except Exception:
                chosen_method = None
            canonical = canonical_method_id(get_task_mode(uow, task_id), chosen_method)
            if canonical == "custom" and not task_custom_method(uow, task_id):
                raise ValidationError("自定义追问说明为空，请先在核心问题里填写", details=i18n_details("opening.customEmpty"))
            if not canonical:
                raise ValidationError("默认追问方式无效，请重新在核心问题里设置", details=i18n_details("opening.methodInvalid"))

            settings = load_task_settings(uow, task_id)
            effective_mode = opening_mode or self.config.effective("product.opening.mode", settings)
            if effective_mode not in ("anchor_then_expand", "opening_set"):
                raise ValidationError("invalid opening mode")
            if opening_mode:
                row = uow.query_one(
                    "SELECT value_json FROM task_settings WHERE task_id=? AND key='product.opening.mode'",
                    (task_id,),
                )
                if row is None:
                    uow.execute(
                        "INSERT INTO task_settings(task_id, key, value_json, updated_at) VALUES (?,?,?,?)",
                        (task_id, "product.opening.mode", json.dumps(opening_mode), now_iso()),
                    )
                elif json.loads(row["value_json"]) != opening_mode:
                    uow.execute(
                        "UPDATE task_settings SET value_json=?, updated_at=? WHERE task_id=? AND key='product.opening.mode'",
                        (json.dumps(opening_mode), now_iso(), task_id),
                    )

            branch = ensure_task_root_branch(uow, task)
            existing = uow.query_one(
                "SELECT * FROM work_items WHERE kind='OPENING' AND task_id=?", (task_id,)
            )
            work_items = WorkItemService(self.db, self.config)
            reset_attention = False
            if existing is not None:
                existing_id = existing["id"]
                if existing["status"] == "NEEDS_ATTENTION":
                    # An explicit click on "开始追问" is a retry; reset outside this transaction.
                    reset_attention = True
                else:
                    return {
                        "seeded": False, "queued": True, "already_queued": True,
                        "work_item_id": existing_id, "work_item": work_items.get(existing_id),
                        "questioning_method": chosen_method, "opening_mode": effective_mode,
                        "question_ids": [], "active_question_id": None,
                    }
            else:
                created = work_items.create_opening_work_item(
                    uow,
                    task_id=task_id,
                    branch_id=branch["id"],
                    base_task_revision=int(task["revision"]),
                    base_graph_revision=int(task["graph_revision"] or 0),
                    base_branch_revision=int(branch["revision"]),
                )
                existing_id = created["work_item_id"]

        if reset_attention:
            work_items.reset_attention(existing_id)
        wi = work_items.get(existing_id)
        return {
            "seeded": False, "queued": True, "already_queued": bool(existing is not None),
            "work_item_id": existing_id, "work_item": wi,
            "questioning_method": chosen_method, "opening_mode": effective_mode,
            "question_ids": [], "active_question_id": None,
        }
