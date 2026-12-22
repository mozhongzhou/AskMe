"""Daemon lifecycle: single-instance lock, health check, autostart/stop."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from ..config import Config
from ..errors import AskMeError


class DaemonError(AskMeError):
    code = "DAEMON_ERROR"


def lock_path(cfg: Config) -> Path:
    return cfg.runtime_dir / "daemon.lock"


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return code.value == STILL_ACTIVE
            return False
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def health(cfg: Config, timeout: float = 0.8) -> dict[str, Any] | None:
    url = f"http://127.0.0.1:{cfg.port}/healthz"
    req = urllib.request.Request(url, headers={"Host": f"127.0.0.1:{cfg.port}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    return None


def _looks_like_python_process(pid: int) -> bool:
    """Guard against recycled PIDs: a stale daemon.lock PID may now belong to an unrelated app."""
    if pid <= 0:
        return False
    try:
        if os.name == "nt":
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not handle:
                return True  # cannot inspect -> keep conservative alive decision
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = ctypes.c_ulong(1024)
                if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                    name = os.path.basename(buf.value).lower()
                    return "python" in name
                return True
            finally:
                kernel32.CloseHandle(handle)
        try:
            cmd = Path(f"/proc/{pid}/cmdline").read_bytes().decode("utf-8", "replace").lower()
            return "python" in cmd or "askme" in cmd
        except OSError:
            return True
    except Exception:
        return True


def read_lock(cfg: Config) -> dict[str, Any] | None:
    path = lock_path(cfg)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def acquire_lock(cfg: Config) -> Path:
    cfg.ensure_dirs()
    path = lock_path(cfg)
    if path.exists():
        info = read_lock(cfg) or {}
        pid = int(info.get("pid", 0) or 0)
        if pid and _pid_alive(pid) and _looks_like_python_process(pid):
            raise DaemonError(f"daemon already running (pid={pid})")
        try:
            path.unlink()
        except OSError:
            pass
    fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        os.write(fd, json.dumps({"pid": os.getpid(), "port": cfg.port, "started_at": time.time()}).encode("utf-8"))
    finally:
        os.close(fd)
    return path


def release_lock(cfg: Config) -> None:
    path = lock_path(cfg)
    info = read_lock(cfg) or {}
    if info.get("pid") == os.getpid():
        try:
            path.unlink()
        except OSError:
            pass


def ensure_daemon(cfg: Config, *, timeout: float = 10.0) -> bool:
    """Start the daemon if not healthy. Returns True if this call started it."""
    if health(cfg):
        return False
    cfg.ensure_dirs()
    env = dict(os.environ)
    env["ASKME_HOME"] = str(cfg.data_dir)
    creationflags = 0
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
    subprocess.Popen(
        [sys.executable, "-m", "askme.cli", "serve"],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
        close_fds=True,
    )
    deadline = time.time() + timeout
    while time.time() < deadline:
        if health(cfg):
            return True
        time.sleep(0.2)
    raise DaemonError("daemon did not become healthy in time")


def _request_graceful_shutdown(cfg: Config, timeout: float = 3.0) -> bool:
    """Ask the daemon to flush SQLite and stop via uvicorn's graceful shutdown."""
    token_path = cfg.runtime_dir / "agent.token"
    try:
        token = token_path.read_text(encoding="utf-8").strip()
    except OSError:
        token = ""
    if not token:
        return False
    req = urllib.request.Request(
        f"http://127.0.0.1:{cfg.port}/internal/shutdown",
        data=b"{}",
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
            "Host": f"127.0.0.1:{cfg.port}",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def stop_daemon(cfg: Config) -> bool:
    info = read_lock(cfg)
    if not info:
        return False
    pid = int(info.get("pid", 0) or 0)
    if pid <= 0:
        release_lock(cfg)
        return False
    # Prefer graceful shutdown: flush WAL / close DB / release lock cleanly.
    graceful = False
    if health(cfg):
        graceful = _request_graceful_shutdown(cfg)
        if graceful:
            deadline = time.time() + 8
            while time.time() < deadline and health(cfg):
                time.sleep(0.2)
    if not graceful:
        # Fallback only if graceful shutdown was unavailable/did not complete.
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                capture_output=True,
                text=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        deadline = time.time() + 5
        while time.time() < deadline and health(cfg):
            time.sleep(0.2)
    try:
        lock_path(cfg).unlink()
    except OSError:
        pass
    return True


def daemon_status(cfg: Config) -> dict[str, Any]:
    h = health(cfg)
    info = read_lock(cfg) or {}
    pid = int(info.get("pid", 0) or 0)
    # Only report running when this home's lock exists and belongs to a live process;
    # a different AskMe home on the same port must not masquerade as this daemon.
    running = bool(h) and bool(info) and (not pid or _pid_alive(pid))
    return {
        "running": running,
        "health": h if running else None,
        "pid": info.get("pid"),
        "port": cfg.port,
        "data_dir": str(cfg.data_dir),
    }
