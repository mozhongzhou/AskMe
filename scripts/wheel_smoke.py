#!/usr/bin/env python3
"""Clean-venv wheel installation smoke test (stdlib only).

Verifies the published wheel in an isolated environment:
1. wheel contains runtime data (schemas, migrations, policies, i18n/web assets)
   and no historical/internal or legacy frontend files;
2. a fresh venv can install the wheel with no extra flags and no source tree
   on PYTHONPATH;
3. `askme init`, `askme serve`, and `GET /healthz` work;
4. `askme mcp-stdio` starts the daemon automatically, exposes 20 tools, and
   `askme_list_workspaces` returns a successful envelope.

All runtime state uses a temporary ASKME_HOME and a free loopback port;
temporary directories/processes are cleaned up on exit.
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

REQUIRED_WHEEL_ENTRIES = (
    "askme/_data/schemas/mcp-tools.v1.json",
    "askme/_data/schemas/mcp-envelope.v1.schema.json",
    "askme/_data/schemas/policy-manifest.v1.schema.json",
    "askme/_data/migrations/0001_init.sql",
    "askme/_data/policies/general-balanced/manifest.json",
    "askme/web/i18n/en.json",
    "askme/web/i18n/zh-CN.json",
    "askme/web/i18n/runtime.js",
    "askme/web/workbench.html",
    "askme/web/vendor/katex/katex.min.js",
)
FORBIDDEN_WHEEL_FRAGMENTS = (
    "docs/internal",
    "docs/phase-0",
    "phase-0",
    "askme_v1_1_package",
    "/scratch/",
    "workbench-i18n.js",
    "askme/web/index.html",
    "askme/web/app.js",
    "askme/web/style.css",
    ".privacy-words.local",
    "/tests/",
)


def _clean_env(home: Path | None = None) -> dict[str, str]:
    env = dict(os.environ)
    for key in (
        "PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV", "ASKME_HOME",
        "ASKME_CONFIG", "ASKME_RELAX_OPTIONS_VALIDATION", "KATEX_MODULE",
    ):
        env.pop(key, None)
    env["PYTHONUTF8"] = "1"
    if home is not None:
        env["ASKME_HOME"] = str(home)
    return env


def _run(cmd: list[str], *, cwd: Path, env: dict[str, str], timeout: int = 180) -> subprocess.CompletedProcess[str]:
    res = subprocess.run(
        cmd, cwd=str(cwd), env=env, timeout=timeout,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if res.returncode != 0:
        print(f"COMMAND FAILED ({res.returncode}): {' '.join(map(str, cmd))}", file=sys.stderr)
        if res.stdout:
            print(res.stdout[-4000:], file=sys.stderr)
        if res.stderr:
            print(res.stderr[-4000:], file=sys.stderr)
        raise SystemExit(1)
    return res


def _find_wheel(arg: str | None) -> Path:
    if arg:
        p = Path(arg)
        if not p.is_absolute():
            candidate = ROOT / p
            p = candidate if candidate.exists() else Path.cwd() / p
        if not p.is_file():
            raise SystemExit(f"wheel not found: {arg}")
        return p.resolve()
    candidates = sorted(
        (ROOT / "dist").glob("askme-*-py3-none-any.whl"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not candidates:
        raise SystemExit("no wheel found under dist/; run `uv build` first or pass --wheel")
    return candidates[0].resolve()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _verify_wheel(wheel: Path) -> int:
    with zipfile.ZipFile(wheel) as zf:
        names = zf.namelist()
    name_set = set(names)
    missing = [e for e in REQUIRED_WHEEL_ENTRIES if e not in name_set]
    if missing:
        raise SystemExit(f"wheel missing required entries: {missing}")
    bad = sorted(n for n in names if any(frag in n for frag in FORBIDDEN_WHEEL_FRAGMENTS))
    if bad:
        raise SystemExit(f"wheel contains forbidden entries: {bad[:10]}")
    return len(names)


def _health(port: int) -> dict | None:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/healthz", headers={"Host": f"127.0.0.1:{port}"},
    )
    try:
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            if resp.status == 200:
                return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    return None


def _wait_health(port: int, expected_version: str, proc: subprocess.Popen | None = None, timeout: float = 45.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        data = _health(port)
        if data and data.get("status") == "ok":
            if data.get("version") != expected_version:
                raise SystemExit(f"/healthz version mismatch: {data.get('version')!r} != {expected_version!r}")
            return data
        if proc is not None and proc.poll() is not None:
            raise SystemExit(f"daemon exited early with code {proc.returncode}")
        time.sleep(0.25)
    raise SystemExit("timed out waiting for /healthz")


def _wait_down(port: int, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _health(port) is None:
            return
        time.sleep(0.25)
    raise SystemExit("daemon still healthy after stop")


def _stop_daemon(cli: Path, home: Path, work: Path, port: int) -> None:
    env = _clean_env(home)
    try:
        subprocess.run(
            [str(cli), "stop"], cwd=str(work), env=env,
            capture_output=True, text=True, timeout=30,
        )
    except Exception:
        pass
    try:
        _wait_down(port, timeout=10.0)
    except SystemExit:
        pass


def _mcp_smoke(cli: Path, home: Path, work: Path) -> tuple[int, int]:
    log_path = work / "mcp-stdio.stderr.log"
    errf = open(log_path, "wb")
    proc = subprocess.Popen(
        [str(cli), "mcp-stdio"], cwd=str(work), env=_clean_env(home),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errf,
        text=True, encoding="utf-8", bufsize=1,
    )
    assert proc.stdin is not None and proc.stdout is not None
    lines: queue.Queue[str | None] = queue.Queue()

    def reader() -> None:
        try:
            for line in proc.stdout:
                lines.put(line)
        finally:
            lines.put(None)

    threading.Thread(target=reader, daemon=True).start()

    def send(obj: dict) -> None:
        proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        proc.stdin.flush()

    def wait_response(wanted_id: int, timeout: float = 60.0) -> dict:
        deadline = time.time() + timeout
        while time.time() < deadline:
            remaining = max(0.05, deadline - time.time())
            try:
                line = lines.get(timeout=remaining)
            except queue.Empty:
                break
            if line is None:
                raise SystemExit("mcp-stdio closed before sending a response")
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") == wanted_id:
                return msg
        raise SystemExit(f"timed out waiting for MCP response id={wanted_id}")

    try:
        send({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "askme-wheel-smoke", "version": "1.0"},
            },
        })
        init = wait_response(1)
        if "result" not in init:
            raise SystemExit(f"MCP initialize failed: {init}")
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        listed = wait_response(2)
        tools = sorted(t["name"] for t in listed.get("result", {}).get("tools", []))
        if len(tools) != 20 or "askme_list_workspaces" not in tools:
            raise SystemExit(f"unexpected tools/list result: count={len(tools)}")
        send({
            "jsonrpc": "2.0", "id": 3, "method": "tools/call",
            "params": {"name": "askme_list_workspaces", "arguments": {"schema_version": "1.0"}},
        })
        called = wait_response(3)
        result = called.get("result", {})
        if result.get("isError"):
            raise SystemExit(f"askme_list_workspaces returned an error: {called}")
        content = result.get("content") or []
        if not content or "text" not in content[0]:
            raise SystemExit(f"askme_list_workspaces missing text content: {called}")
        env = json.loads(content[0]["text"])
        if env.get("ok") is not True or not isinstance(env.get("result", {}).get("workspaces"), list):
            raise SystemExit(f"askme_list_workspaces envelope invalid: {env}")
        return len(tools), len(env["result"]["workspaces"])
    finally:
        try:
            proc.stdin.close()
        except Exception:
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        errf.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--wheel", help="path to the built wheel (default: newest under dist/)")
    ap.add_argument("--keep", action="store_true", help="keep the temporary directory for debugging")
    args = ap.parse_args()

    uv = shutil.which("uv")
    if not uv:
        raise SystemExit("uv is required to create the clean smoke environment")
    wheel = _find_wheel(args.wheel)
    wheel_entries = _verify_wheel(wheel)
    print(f"wheel: {wheel.name} ({wheel_entries} entries, contents OK)")

    tmp = Path(tempfile.mkdtemp(prefix="askme-wheel-smoke-"))
    home = tmp / "home"
    work = tmp / "work"
    venv = tmp / "venv"
    home.mkdir()
    work.mkdir()
    port = _free_port()
    (home / "config.toml").write_text(f"[server]\nport = {port}\n", encoding="utf-8")
    base_env = _clean_env()

    try:
        base_python = getattr(sys, "_base_executable", None)
        python_for_venv = base_python if base_python and Path(base_python).exists() else sys.executable
        _run([uv, "venv", "--python", python_for_venv, str(venv)], cwd=work, env=base_env)
        venv_python = venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        _run(
            [uv, "pip", "install", "--python", str(venv_python), str(wheel)],
            cwd=work, env=base_env, timeout=300,
        )
        bindir = venv / ("Scripts" if os.name == "nt" else "bin")
        cli = next((p for p in (bindir / "askme.exe", bindir / "askme") if p.exists()), None)
        if cli is None:
            raise SystemExit(f"askme entry point not found under {bindir}")

        env_home = _clean_env(home)
        version = _run([str(cli), "--version"], cwd=work, env=env_home, timeout=60).stdout.strip()
        if not version:
            raise SystemExit("askme --version produced no output")
        init_res = _run([str(cli), "init"], cwd=work, env=env_home, timeout=120)
        init_payload = json.loads(init_res.stdout)
        if init_payload.get("ok") is not True:
            raise SystemExit(f"askme init did not report ok: {init_payload}")
        print(f"venv: clean install OK, askme {version}, init OK")

        log_path = work / "serve.log"
        logf = open(log_path, "wb")
        serve = subprocess.Popen(
            [str(cli), "serve"], cwd=str(work), env=env_home,
            stdin=subprocess.DEVNULL, stdout=logf, stderr=subprocess.STDOUT,
        )
        stopped_by_us = False
        try:
            health = _wait_health(port, version, serve)
            print(f"serve: /healthz ok (status={health.get('status')}, version={health.get('version')})")
        finally:
            _stop_daemon(cli, home, work, port)
            # `askme stop` returns once /healthz is unreachable, but uvicorn may
            # still be finishing graceful shutdown (WAL checkpoint + lock release).
            try:
                serve.wait(timeout=15)
            except subprocess.TimeoutExpired:
                stopped_by_us = True
                serve.terminate()
                try:
                    serve.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    serve.kill()
                    try:
                        serve.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        pass
            logf.close()
        if not stopped_by_us and serve.returncode not in (0, None):
            text = log_path.read_text(encoding="utf-8", errors="replace")[-2000:]
            raise SystemExit(f"askme serve exited with {serve.returncode}:\n{text}")

        try:
            tool_count, workspace_count = _mcp_smoke(cli, home, work)
            print(f"mcp-stdio: tools/list={tool_count}, askme_list_workspaces ok ({workspace_count} workspaces)")
        finally:
            _stop_daemon(cli, home, work, port)
        print("wheel smoke OK")
        return 0
    finally:
        if args.keep:
            print(f"kept temporary directory: {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())