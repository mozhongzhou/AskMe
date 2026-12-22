#!/usr/bin/env python3
"""Launch AskMe's MCP stdio bridge with the local AskMe venv Python.

Works from a repo checkout (walks up to pyproject.toml) or from an installed
plugin cache (reads ~/.askme/runtime/install.json written by `askme serve`).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


def home_dir() -> Path:
    return Path(os.environ.get("ASKME_HOME") or str(Path.home() / ".askme")).expanduser()


def find_repo() -> Path | None:
    start = Path(__file__).resolve().parent
    for base in (start, *start.parents):
        if (base / "pyproject.toml").exists() and (base / "src" / "askme").exists():
            return base
    return None


def resolve() -> tuple[list[str], str | None]:
    env_py = os.environ.get("ASKME_PYTHON")
    env_repo = os.environ.get("ASKME_REPO_DIR")
    if env_py:
        args = ["-m", "askme.cli", "mcp-stdio"]
        cwd = env_repo or str(find_repo() or "")
        return [env_py, *args], (cwd or None)
    try:
        install = json.loads((home_dir() / "runtime" / "install.json").read_text(encoding="utf-8"))
    except Exception:
        install = {}
    py = install.get("python")
    cwd = install.get("project_root")
    if py and Path(py).exists() and cwd and Path(cwd).exists():
        return [py, *(install.get("python_args") or ["-m", "askme.cli", "mcp-stdio"])], cwd
    repo = find_repo()
    if repo is not None:
        for candidate in (
            repo / ".venv" / "Scripts" / "python.exe",
            repo / ".venv" / "bin" / "python",
        ):
            if candidate.exists():
                return [str(candidate), "-m", "askme.cli", "mcp-stdio"], str(repo)
    exe = os.environ.get("ASKME_CLI") or shutil.which("askme")
    if exe:
        return [exe, "mcp-stdio"], None
    return [], None


def main() -> int:
    cmd, cwd = resolve()
    if not cmd:
        print(
            "AskMe MCP: cannot find AskMe runtime. Start AskMe once (`askme serve`) "
            "or set ASKME_PYTHON / ASKME_REPO_DIR / ASKME_CLI.",
            file=sys.stderr,
        )
        return 1
    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("ASKME_HOME", str(home_dir()))
    return subprocess.call(cmd, cwd=cwd, env=env)


if __name__ == "__main__":
    raise SystemExit(main())
