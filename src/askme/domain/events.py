"""Domain event catalog validation and append-only writer."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from ..config import PROJECT_ROOT
from ..errors import AskMeError
from ..ids import new_id
from ..timeutil import now_iso

# Payload keys that must NEVER appear in any audit event (content/privacy boundary).
FORBIDDEN_PAYLOAD_KEYS = frozenset({
    "raw_text", "content", "quote", "title", "url", "description", "summary",
    "text", "notes", "message", "feedback", "delta", "delta_json",
})

ACTOR_TYPES = ("PANEL_USER", "CLI_USER", "HOST_AGENT", "TOOL_ADAPTER", "SYSTEM")
SOURCE_CHANNELS = ("panel", "cli", "mcp", "tool_adapter", "system")

_CATALOG_CACHE: dict[str, Any] | None = None


class EventValidationError(AskMeError):
    code = "EVENT_PAYLOAD_INVALID"


def load_catalog(schemas_dir: Path | None = None) -> dict[str, Any]:
    global _CATALOG_CACHE
    if schemas_dir is None and _CATALOG_CACHE is not None:
        return _CATALOG_CACHE
    path = (schemas_dir or (PROJECT_ROOT / "schemas")) / "domain-events.v1.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if schemas_dir is None:
        _CATALOG_CACHE = data
    return data


def _walk_keys(value: Any, path: str = "payload") -> None:
    if isinstance(value, Mapping):
        for k, v in value.items():
            if str(k) in FORBIDDEN_PAYLOAD_KEYS:
                raise EventValidationError(
                    f"forbidden payload key: {k}", details={"key": k, "path": f"{path}.{k}"}
                )
            _walk_keys(v, f"{path}.{k}")
    elif isinstance(value, list):
        for i, v in enumerate(value):
            _walk_keys(v, f"{path}[{i}]")


def validate_event_payload(event_type: str, payload: Mapping[str, Any]) -> None:
    catalog = load_catalog()
    spec = catalog["event_types"].get(event_type)
    if spec is None:
        raise EventValidationError(f"unknown event_type: {event_type}", details={"event_type": event_type})
    if not isinstance(payload, Mapping):
        raise EventValidationError("payload must be an object")
    required = set(spec.get("required", []))
    allowed = set(spec.get("allowed", []))
    keys = set(payload.keys())
    missing = required - keys
    extra = keys - allowed
    if missing:
        raise EventValidationError(
            f"event {event_type} missing required payload keys: {sorted(missing)}",
            details={"event_type": event_type, "missing": sorted(missing)},
        )
    if extra:
        raise EventValidationError(
            f"event {event_type} has disallowed payload keys: {sorted(extra)}",
            details={"event_type": event_type, "extra": sorted(extra)},
        )
    _walk_keys(payload)


class EventWriter:
    """Appends events and maintains tasks.last_event_seq inside the caller's tx."""

    def __init__(self, uow: Any) -> None:
        self.uow = uow

    def append(
        self,
        *,
        event_type: str,
        workspace_id: str,
        task_id: str | None = None,
        payload: Mapping[str, Any] | None = None,
        actor_type: str,
        actor_id: str | None = None,
        source_channel: str,
        aggregate_revision: int,
        occurred_at: str | None = None,
        source_ref: str | None = None,
        correlation_id: str | None = None,
        causation_id: str | None = None,
    ) -> dict[str, Any]:
        payload = dict(payload or {})
        if actor_type not in ACTOR_TYPES:
            raise EventValidationError(f"invalid actor_type: {actor_type}")
        if source_channel not in SOURCE_CHANNELS:
            raise EventValidationError(f"invalid source_channel: {source_channel}")
        validate_event_payload(event_type, payload)

        task_seq: int | None = None
        if task_id is not None:
            row = self.uow.query_one("SELECT last_event_seq FROM tasks WHERE id=?", (task_id,))
            if row is None:
                from ..errors import TaskNotFoundError
                raise TaskNotFoundError(f"task not found: {task_id}")
            task_seq = int(row["last_event_seq"]) + 1
            self.uow.execute("UPDATE tasks SET last_event_seq=? WHERE id=?", (task_seq, task_id))
        event_id = new_id("evt")
        when = occurred_at or now_iso()
        self.uow.execute(
            "INSERT INTO events(id, workspace_id, task_id, task_seq, event_type, schema_version, "
            "aggregate_revision, occurred_at, actor_type, actor_id, source_channel, source_ref, "
            "correlation_id, causation_id, payload_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                event_id, workspace_id, task_id, task_seq, event_type, 1, aggregate_revision,
                when, actor_type, actor_id, source_channel, source_ref,
                correlation_id, causation_id,
                json.dumps(payload, ensure_ascii=False, sort_keys=True),
            ),
        )
        return {
            "event_id": event_id,
            "task_seq": task_seq,
            "event_type": event_type,
            "occurred_at": when,
            "payload": payload,
        }
