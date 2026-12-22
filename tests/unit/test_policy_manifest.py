import json
from pathlib import Path

import jsonschema
import pytest

from askme.config import PROJECT_ROOT, load_config
from askme.errors import ConfigError, PolicyNotFoundError
from askme.policy.loader import load_policy, resolve_policy


def test_general_balanced_manifest_matches_baseline_schema():
    manifest = json.loads((PROJECT_ROOT / "policies" / "general-balanced" / "manifest.json").read_text(encoding="utf-8"))
    schema = json.loads(
        (PROJECT_ROOT / "schemas" / "policy-manifest.v1.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(manifest, schema)
    policy = load_policy("general-balanced")
    assert policy.policy_id == "general-balanced"
    assert policy.version == "1.0.0"
    assert len(policy.config_hash) == 64
    assert policy.focus_areas and policy.limitations
    assert "Why" not in policy.policy_md  # doc is Chinese, nonempty
    assert policy.policy_md.strip()
    assert policy.default_config["brainstorm_min_candidates"] == 2


def test_policy_loader_unknown_and_validation(tmp_path):
    with pytest.raises(PolicyNotFoundError):
        load_policy("does-not-exist")
    cfg = load_config(env={}, path=None)
    assert resolve_policy(cfg).policy_id == "general-balanced"
    with pytest.raises(PolicyNotFoundError):
        resolve_policy(cfg, "not-enabled")
    # manifest id mismatch fails
    bad = tmp_path / "bad-policy"
    bad.mkdir()
    (bad / "manifest.json").write_text(json.dumps({"id": "x"}), encoding="utf-8")
    (bad / "policy.md").write_text("x", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_policy("bad-policy", policies_root=tmp_path)
