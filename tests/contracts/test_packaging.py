"""Packaging contract: wheels must ship schemas, migrations and policies."""
from __future__ import annotations

import tomllib

from askme.config import PROJECT_ROOT, PROJECT_ROOT as runtime_root


def test_wheel_force_includes_runtime_data():
    data = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    force = data["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    for key in ("schemas", "migrations", "policies"):
        assert key in force, f"missing force-include for {key}"
        assert (PROJECT_ROOT / key).is_dir(), f"missing runtime data dir {key}"


def test_runtime_data_roots_exist_under_project_root():
    assert (runtime_root / "schemas" / "mcp-tools.v1.json").exists()
    assert (runtime_root / "migrations" / "0001_init.sql").exists()
    assert (runtime_root / "policies" / "general-balanced" / "manifest.json").exists()
    assert (runtime_root / "schemas" / "policy-manifest.v1.schema.json").exists()
