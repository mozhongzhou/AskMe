"""Host Bridge delivery service (B5): binding-checked claim/deliver/fail/release."""

from __future__ import annotations

from typing import Any

from ..errors import BindingNotActiveError, ValidationError
from ..timeutil import now_iso, parse_iso
from .host_binding_service import HostBindingService
from .tx import UnitOfWork
from .work_items_service import WorkItemService


class HostDeliveryService:
    def __init__(self, db: Any, config: Any = None) -> None:
        self.db = db
        self.config = config
        self.bindings = HostBindingService(db, config)
        self.work_items = WorkItemService(db, config)

    def _binding_and_item(
        self, work_item_id: str, binding_id: str, binding_epoch: int | None, *, now: Any = None
    ) -> tuple[Any, Any, int]:
        binding = self.bindings.require_active_binding(binding_id, now=now)
        epoch = int(binding["binding_epoch"])
        if binding_epoch is not None and int(binding_epoch) != epoch:
            raise BindingNotActiveError(
                "binding_epoch does not match the active binding",
                details={"binding_id": binding_id, "binding_epoch": epoch},
            )
        uow = UnitOfWork(self.db)
        item = uow.query_one("SELECT * FROM work_items WHERE id=?", (work_item_id,))
        if item is None:
            raise ValidationError(f"work item not found: {work_item_id}")
        if item["task_id"] != binding["task_id"]:
            raise BindingNotActiveError(
                "binding does not belong to this work item's task",
                details={"binding_id": binding_id, "work_item_id": work_item_id},
            )
        return binding, item, epoch

    def claim(self, work_item_id: str, *, binding_id: str, binding_epoch: int | None = None, now: Any = None) -> dict[str, Any]:
        binding, item, epoch = self._binding_and_item(work_item_id, binding_id, binding_epoch, now=now)
        claimed = self.work_items.claim(
            work_item_id, binding_id=binding_id, binding_epoch=epoch, now=now,
        )
        return {
            "work_item": claimed,
            "claim_token": claimed.pop("claim_token"),
            "binding_id": binding_id,
            "binding_epoch": epoch,
        }

    def delivered(
        self,
        work_item_id: str,
        *,
        claim_token: str,
        binding_id: str,
        binding_epoch: int | None = None,
        now: Any = None,
    ) -> dict[str, Any]:
        binding, item, epoch = self._binding_and_item(work_item_id, binding_id, binding_epoch, now=now)
        return self.work_items.mark_delivered(
            work_item_id, claim_token=claim_token, binding_id=binding_id,
            binding_epoch=epoch, now=now,
        )

    def started(
        self,
        work_item_id: str,
        *,
        binding_id: str,
        binding_epoch: int | None = None,
        now: Any = None,
    ) -> dict[str, Any]:
        """Host confirms the Agent actually began this Work Item (extends redelivery)."""
        binding, item, epoch = self._binding_and_item(work_item_id, binding_id, binding_epoch, now=now)
        return self.work_items.started_ack(work_item_id, now=now)

    def delivery_failed(
        self,
        work_item_id: str,
        *,
        claim_token: str,
        binding_id: str,
        binding_epoch: int | None = None,
        error_code: str = "INJECT_FAILED",
        error_message: str = "",
        now: Any = None,
    ) -> dict[str, Any]:
        binding, item, epoch = self._binding_and_item(work_item_id, binding_id, binding_epoch, now=now)
        return self.work_items.mark_delivery_failed(
            work_item_id, claim_token=claim_token, binding_id=binding_id,
            binding_epoch=epoch, error_code=error_code, error_message=error_message, now=now,
        )

    def release(
        self,
        work_item_id: str,
        *,
        claim_token: str,
        binding_id: str,
        binding_epoch: int | None = None,
        now: Any = None,
    ) -> dict[str, Any]:
        binding, item, epoch = self._binding_and_item(work_item_id, binding_id, binding_epoch, now=now)
        return self.work_items.release_claim(
            work_item_id, claim_token=claim_token, binding_id=binding_id, now=now,
        )

    def reset_attention(self, work_item_id: str, *, now: Any = None) -> dict[str, Any]:
        return self.work_items.reset_attention(work_item_id, now=now)
