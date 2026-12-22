"""MCP response envelopes (single JSON text block)."""

from __future__ import annotations

from typing import Any

from ...errors import AskMeError
from ...ids import new_id

RETRYABLE = {
    "STALE_REVISION", "ANALYSIS_PENDING", "ANALYSIS_SCHEMA_INVALID",
    "ANALYSIS_DOMAIN_INVALID", "REFERENCE_RESOLUTION_FAILED", "EVIDENCE_NOT_AVAILABLE",
}


def request_id() -> str:
    return "req_" + new_id("evt").split("_", 1)[1]


def success_envelope(
    result: dict[str, Any],
    *,
    request_id: str,
    workspace_id: str | None,
    task_id: str | None,
    new_revision: int | None,
    replayed: bool = False,
) -> dict[str, Any]:
    env: dict[str, Any] = {
        "envelope_version": "1.0",
        "ok": True,
        "request_id": request_id,
        "replayed": bool(replayed),
        "workspace_id": workspace_id,
        "task_id": task_id,
        "new_revision": new_revision,
        "result": result,
    }
    if replayed:
        env["notice"] = {"code": "IDEMPOTENT_REPLAY", "message": "请求已按幂等键重放，返回首次结果。"}
    return env


def error_envelope(err: AskMeError | str, *, request_id: str, message: str | None = None,
                   path: str | None = None, details: dict[str, Any] | None = None,
                   code: str | None = None) -> dict[str, Any]:
    if isinstance(err, AskMeError):
        ecode = err.code
        emsg = err.message or err.code
        edetails = dict(err.details or {})
        epath = edetails.pop("path", None)
    else:
        ecode = code or "ERROR"
        emsg = message or err
        edetails = dict(details or {})
        epath = path
    return {
        "envelope_version": "1.0",
        "ok": False,
        "request_id": request_id,
        "replayed": False,
        "error": {
            "code": ecode[:64],
            "path": (epath[:512] if epath else None),
            "message": (emsg or ecode)[:1000],
            "retryable": ecode in RETRYABLE,
            "details": edetails,
        },
    }
