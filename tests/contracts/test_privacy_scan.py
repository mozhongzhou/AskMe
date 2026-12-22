"""Regression tests for the pre-release privacy scanner's file selection."""
from __future__ import annotations

import importlib.util
import shutil
import subprocess
from pathlib import Path

from askme.config import PROJECT_ROOT


def _load_privacy_scan():
    path = PROJECT_ROOT / "scripts" / "privacy_scan.py"
    spec = importlib.util.spec_from_file_location("askme_privacy_scan", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_default_workspace_scan_includes_untracked_non_ignored_files(tmp_path: Path):
    if not shutil.which("git"):
        return
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
    (root / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    (root / "tracked.txt").write_text("tracked\n", encoding="utf-8")
    (root / "new.txt").write_text("new\n", encoding="utf-8")
    (root / "ignored.txt").write_text("ignored\n", encoding="utf-8")
    subprocess.run(["git", "add", "tracked.txt", ".gitignore"], cwd=root, check=True, capture_output=True)

    mod = _load_privacy_scan()
    tracked = {p.name for p in mod.tracked_files(root)}
    workspace = {p.name for p in mod.workspace_files(root)}

    assert tracked == {"tracked.txt", ".gitignore"}
    assert workspace == {"tracked.txt", ".gitignore", "new.txt"}