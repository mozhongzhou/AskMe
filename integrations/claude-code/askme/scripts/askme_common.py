"""Shared helpers for AskMe Claude Code plugin scripts (stdlib only)."""
from __future__ import annotations

import json
import os
import urllib.request
import urllib.parse
from pathlib import Path


def home_dir() -> Path:
    raw = os.environ.get("ASKME_HOME") or str(Path.home() / ".askme")
    return Path(raw).expanduser()


def load_install() -> dict:
    try:
        return json.loads((home_dir() / "runtime" / "install.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def base_url() -> tuple[str, int]:
    install = load_install()
    port = int(os.environ.get("ASKME_PORT") or install.get("port") or 18741)
    return f"http://127.0.0.1:{port}", port


def agent_token() -> str:
    runtime = home_dir() / "runtime"
    for name in ("agent.token", "agent_token"):
        try:
            value = (runtime / name).read_text(encoding="utf-8").strip()
            if value:
                return value
        except Exception:
            continue
    return ""


def pending_summary(host_kind: str = "claude_code", session_key: str = "") -> dict:
    base, port = base_url()
    token = agent_token()
    if not token:
        return {"pending": 0, "bindings": 0}
    qs = {"host_kind": host_kind}
    if session_key:
        qs["session_key"] = session_key
    url = f"{base}/internal/host/pending-summary?{urllib.parse.urlencode(qs)}"
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {token}",
        "Host": f"127.0.0.1:{port}",
    })
    with urllib.request.urlopen(req, timeout=2.0) as resp:
        return json.loads(resp.read().decode("utf-8"))
