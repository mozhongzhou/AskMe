#!/usr/bin/env python3
"""Claude Code hook: remind/keep Claude processing pending AskMe Work Items."""
from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from askme_common import pending_summary  # noqa: E402


def main() -> int:
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
    except Exception:
        data = {}
    event = str(data.get("hook_event_name") or "")
    host_kind = os.environ.get("ASKME_HOST_KIND", "claude_code")
    try:
        n = int(pending_summary(host_kind).get("pending") or 0)
    except Exception:
        return 0
    if n <= 0:
        return 0
    tip = (
        f"AskMe 面板还有 {n} 个待处理 Work Item。请调用 "
        f"mcp__askme__askme_host_next_work_item(host_kind=\"{host_kind}\") 领取并处理"
        "（无待处理项时 items 为空），按 askme skill 读取 Context 后提交。"
    )
    if event == "Stop":
        if data.get("stop_hook_active"):
            return 0
        print(json.dumps({"decision": "block", "reason": tip}, ensure_ascii=False))
    elif event == "UserPromptSubmit":
        print(tip, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
