"""Contract tests for documentation and integration consistency checks."""
from __future__ import annotations

import importlib.util
import subprocess
import sys

from askme.config import PROJECT_ROOT

SCRIPTS = PROJECT_ROOT / "scripts"


def _load_docs_check():
    path = SCRIPTS / "docs_check.py"
    spec = importlib.util.spec_from_file_location("askme_docs_check", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_docs_check_passes():
    findings = _load_docs_check().check()
    assert not findings, "\n".join(findings)


def test_integration_copies_match_sources():
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "sync_integrations.py"), "--check"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "integration sync OK" in proc.stdout


def test_docs_check_helpers_reject_internal_and_validate_paths():
    mod = _load_docs_check()
    assert mod._looks_like_path("src/askme/cli.py")
    assert not mod._looks_like_path("docs/internal/secret.md")
    assert not mod._looks_like_path("migrations/000N_*.sql")
    assert not mod._looks_like_path("src/askme/application/learning_strategies/<id>.py")
    assert mod._looks_like_path("tests/contracts/test_phase0_contracts.py::test_schema_meta_validity")
    assert mod._path_exists("src/askme/cli.py")
    assert not mod._path_exists("src/askme/does_not_exist.py")