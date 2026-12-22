#!/usr/bin/env python3
"""Claude Code plugin monitor: notify Claude when AskMe Work Items are pending."""
from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from askme_common import pending_summary  # noqa: E402


def main() -> int:
    host_kind = os.environ.get("ASKME_HOST_KIND", "claude_code")
    last_n = -1
    last_emit = 0.0
    while True:
        try:
            data = pending_summary(host_kind)
            n = int(data.get("pending") or 0)
        except Exception:
            time.sleep(2.5)
            continue
        now = time.monotonic()
        if n > 0 and (n != last_n or now - last_emit > 30):
            print(
                f"[AskMe] 有 {n} 个待处理 Work Item。请调用 "
                f"mcp__askme__askme_host_next_work_item(host_kind=\"{host_kind}\") 领取并处理。",
                flush=True,
            )
            last_emit = now
        last_n = n
        time.sleep(2.5)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        raise SystemExit(0)
