#!/usr/bin/env python3
"""Run the real-browser i18n smoke against a temporary AskMe daemon.

Uses a temporary ASKME_HOME and a free local port; never touches ~/.askme or a user daemon.
Run with: uv run python tests/ui/run_i18n_smoke.py
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from askme.adapters.persistence.sqlite.db import Database  # noqa: E402
from askme.adapters.persistence.sqlite.migrations import run_migrations  # noqa: E402
from askme.application.candidates_service import CandidateService  # noqa: E402
from askme.application.tasks_service import TaskService  # noqa: E402
from askme.config import load_config  # noqa: E402

SENTINELS = ["关闭", "事实", "下一步", "继续", "其他", "学习教练"]


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = int(s.getsockname()[1])
    s.close()
    return port


def _seed(home: Path, port: int) -> None:
    sentinel = " / ".join(SENTINELS)
    cfg = load_config(env={"ASKME_HOME": str(home)}, overrides={"server.port": port})
    cfg.ensure_dirs()
    db = Database(cfg.db_path)
    try:
        run_migrations(db, ROOT / "migrations")
        tasks = TaskService(db, cfg)
        cands = CandidateService(db, cfg)
        created = tasks.create_task({
            "idempotency_key": "i18n-smoke-create", "expected_revision": 0,
            "head_question": f"Please keep user content unchanged: {sentinel}",
            "workspace_name": "Smoke Workspace",
        })
        w, t = created["workspace_id"], created["task"]["task_id"]
        doc = {
            "schema_version": "1.1", "task_id": t, "based_on_task_revision": 1,
            "candidates": [{
                "candidate_id": "c1",
                "text": f"User question with sentinel words: {sentinel}?",
                "angle_tag": "Sentinel",
                "why_asked": {"purpose": "p", "wanted_info": "w", "helps_with": "h"},
                "source_refs": [],
                "options": [f"Option A ({sentinel})", "选项二"],
            }],
        }
        init = cands.commit_initial_candidates({
            "idempotency_key": "i18n-smoke-init", "expected_revision": 1,
            "workspace_id": w, "task_id": t, "candidates": doc,
        })
        cset = init["candidate_set"]["candidate_set_id"]
        cid = init["candidate_set"]["candidates"][0]["candidate_id"]
        cands.select_candidates({
            "idempotency_key": "i18n-smoke-select", "expected_revision": 2,
            "workspace_id": w, "task_id": t,
            "candidate_set_id": cset, "candidate_ids": [cid],
        })
        # Ensure workspace/workspace_id list uses this task when the page boots.
        db.execute("UPDATE tasks SET updated_at = ? WHERE id = ?", ("2099-01-01T00:00:00.000Z", t))
    finally:
        db.close()


def _wait_health(base: str, timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    last_err = None
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(base + "/healthz", timeout=2) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if data.get("status") == "ok":
                    return
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            time.sleep(0.25)
    raise RuntimeError(f"AskMe daemon did not become healthy: {last_err}")


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="askme-i18n-smoke-"))
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    proc: subprocess.Popen | None = None
    try:
        _seed(tmp, port)
        config = tmp / "config.toml"
        config.write_text(f"[server]\nport = {port}\n", encoding="utf-8")
        env = dict(os.environ)
        env["PYTHONUTF8"] = "1"
        env["ASKME_HOME"] = str(tmp)
        # Do not inherit a user config pointer.
        env.pop("ASKME_CONFIG", None)
        proc = subprocess.Popen(
            [sys.executable, "-m", "askme.cli", "--home", str(tmp), "serve"],
            cwd=ROOT, env=env,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        _wait_health(base)
        node = shutil.which("node")
        if not node:
            print("SKIP: node is required to run the UI smoke")
            return 2
        smoke = ROOT / "tests" / "ui" / "i18n_smoke.mjs"
        res = subprocess.run(
            [node, str(smoke), "--url", base + "/", "--sentinels", ",".join(SENTINELS)],
            cwd=ROOT,
        )
        return res.returncode
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except Exception:
                proc.kill()
        # Best-effort cleanup (Windows may hold files briefly).
        for _ in range(5):
            shutil.rmtree(tmp, ignore_errors=True)
            if not tmp.exists():
                break
            time.sleep(0.3)


if __name__ == "__main__":
    raise SystemExit(main())