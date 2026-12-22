"""Windows daemon window-hiding regression tests (CR-001)."""
from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from askme.application import lifecycle


class DummyConfig:
    def __init__(self, tmp_path):
        self.data_dir = tmp_path / "home"
        self.runtime_dir = self.data_dir / "runtime"
        self.port = 18741

    def ensure_dirs(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.runtime_dir.mkdir(parents=True, exist_ok=True)


@pytest.mark.skipif(os.name != "nt", reason="Windows creation flags only")
def test_windows_daemon_uses_no_window_flags(tmp_path, monkeypatch):
    cfg = DummyConfig(tmp_path)
    popen_calls = []

    def fake_popen(args, **kwargs):
        popen_calls.append((args, kwargs))
        return SimpleNamespace(pid=123)

    health_calls = []

    def fake_health(_cfg):
        health_calls.append(1)
        return {"ok": True} if popen_calls else None

    monkeypatch.setattr(lifecycle.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(lifecycle, "health", fake_health)

    assert lifecycle.ensure_daemon(cfg, timeout=1.0) is True
    assert len(popen_calls) == 1
    args, kwargs = popen_calls[0]
    assert args == [sys.executable, "-m", "askme.cli", "serve"]
    assert kwargs["env"]["ASKME_HOME"] == str(cfg.data_dir)
    flags = kwargs["creationflags"]
    assert flags & getattr(subprocess, "CREATE_NO_WINDOW", 0)
    assert not flags & getattr(subprocess, "DETACHED_PROCESS", 0)


@pytest.mark.skipif(os.name != "nt", reason="Windows creation flags only")
def test_windows_stop_uses_no_window_flag(tmp_path, monkeypatch):
    cfg = DummyConfig(tmp_path)
    run_calls = []

    def fake_run(args, **kwargs):
        run_calls.append((args, kwargs))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(lifecycle, "read_lock", lambda _cfg: {"pid": 4321})
    monkeypatch.setattr(lifecycle, "health", lambda _cfg: None)
    monkeypatch.setattr(lifecycle.subprocess, "run", fake_run)

    assert lifecycle.stop_daemon(cfg) is True
    assert len(run_calls) == 1
    args, kwargs = run_calls[0]
    assert args[:3] == ["taskkill", "/PID", "4321"]
    assert kwargs["creationflags"] & getattr(subprocess, "CREATE_NO_WINDOW", 0)
