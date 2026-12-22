"""Synchronous HTTP client used by the stdio bridge to call the local daemon."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from ...application.lifecycle import DaemonError, ensure_daemon
from ...config import Config


def post_tool(config: Config, agent_token: str, tool_name: str, arguments: dict[str, Any], *, timeout: float = 60.0) -> dict[str, Any]:
    ensure_daemon(config)
    url = f"http://127.0.0.1:{config.port}/internal/mcp/tools/{tool_name}"
    body = json.dumps(arguments, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {agent_token}",
            "Host": f"127.0.0.1:{config.port}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read().decode("utf-8")
            return json.loads(data)
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8"))
        except Exception:
            payload = None
        if isinstance(payload, dict) and "envelope_version" in payload:
            return payload
        code = "DAEMON_HTTP_ERROR"
        msg = f"daemon returned HTTP {exc.code}"
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            code = str(payload["error"].get("code", code))
            msg = str(payload["error"].get("message", msg))
        from .envelopes import error_envelope, request_id
        return error_envelope(msg, request_id=request_id(), code=code)
    except Exception as exc:  # noqa: BLE001
        from .envelopes import error_envelope, request_id
        return error_envelope(f"daemon unavailable: {exc}", request_id=request_id(), code="DAEMON_UNAVAILABLE")
