import json
import os
import socket
import subprocess
import sys

import pytest

from askme.application.lifecycle import (
    DaemonError,
    acquire_lock,
    daemon_status,
    ensure_daemon,
    stop_daemon,
)
from askme.config import PROJECT_ROOT, load_config


def _run_cli(home, *args):
    env = dict(os.environ)
    env["ASKME_HOME"] = str(home)
    return subprocess.run(
        [sys.executable, "-m", "askme.cli", "--home", str(home), *args],
        cwd=str(PROJECT_ROOT), env=env, capture_output=True, text=True, timeout=60,
    )


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_cli_init_pair_doctor_and_status(tmp_path):
    home = tmp_path / "home"
    r = _run_cli(home, "init")
    assert r.returncode == 0, r.stderr
    data = json.loads(r.stdout)
    assert data["ok"] is True and data["migrations_applied"] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13]
    assert (home / "data" / "askme.db").exists()
    assert (home / "runtime" / "agent.token").exists()
    assert (home / "runtime" / "cli.token").exists()
    # doctor clean
    r = _run_cli(home, "doctor")
    assert r.returncode == 0 and json.loads(r.stdout)["ok"] is True
    # pair prints a one-time code
    r = _run_cli(home, "pair", "--ttl", "60")
    assert r.returncode == 0, r.stderr
    pair = json.loads(r.stdout)
    assert pair["pairing_code"].count("-") == 2 and pair["panel_url"].endswith("/")
    # daemon not running -> status exit 1
    r = _run_cli(home, "status")
    assert r.returncode == 1 and json.loads(r.stdout)["running"] is False


def test_daemon_autostart_single_instance_and_stop(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    port = _free_port()
    (home / "config.toml").write_text(f"[server]\nport = {port}\n", encoding="utf-8")
    cfg = load_config(env={"ASKME_HOME": str(home)})
    try:
        started = ensure_daemon(cfg, timeout=20)
        assert started is True
        assert daemon_status(cfg)["running"] is True
        # already healthy -> not started again
        assert ensure_daemon(cfg) is False
        # single-instance lock held by daemon
        with pytest.raises(DaemonError):
            acquire_lock(cfg)
        r = _run_cli(home, "status")
        assert r.returncode == 0 and json.loads(r.stdout)["running"] is True
        stopped = stop_daemon(cfg)
        assert stopped is True
        assert daemon_status(cfg)["running"] is False
    finally:
        stop_daemon(cfg)
