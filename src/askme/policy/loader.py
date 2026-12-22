"""Policy manifest loader and validator (Phase 1: general-balanced only)."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import jsonschema

from ..config import PROJECT_ROOT
from ..errors import ConfigError, PolicyNotFoundError


@dataclass(frozen=True)
class Policy:
    policy_id: str
    version: str
    manifest: dict[str, Any]
    policy_md: str
    manifest_hash: str

    @property
    def config_hash(self) -> str:
        return self.manifest_hash

    @property
    def default_config(self) -> dict[str, Any]:
        return dict(self.manifest.get("default_config", {}))

    @property
    def focus_areas(self) -> list[str]:
        return list(self.manifest.get("focus_areas", []))

    @property
    def possible_omissions(self) -> list[str]:
        return list(self.manifest.get("possible_omissions", []))

    @property
    def limitations(self) -> list[str]:
        return list(self.manifest.get("limitations", []))


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def load_policy(policy_id: str, *, policies_root: Path | None = None) -> Policy:
    root = policies_root or (PROJECT_ROOT / "policies")
    base = root / policy_id
    manifest_path = base / "manifest.json"
    policy_md_path = base / "policy.md"
    if not manifest_path.exists() or not policy_md_path.exists():
        raise PolicyNotFoundError(f"policy not found: {policy_id}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"invalid policy manifest JSON: {exc}") from exc
    schema_path = PROJECT_ROOT / "schemas" / "policy-manifest.v1.schema.json"
    if schema_path.exists():
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        try:
            jsonschema.validate(manifest, schema)
        except jsonschema.ValidationError as exc:
            raise ConfigError(f"policy manifest schema invalid: {exc.message}") from exc
    if manifest.get("id") != policy_id:
        raise ConfigError("policy manifest id mismatch")
    manifest_hash = hashlib.sha256(_canonical_json(manifest).encode("utf-8")).hexdigest()
    return Policy(
        policy_id=policy_id,
        version=str(manifest["version"]),
        manifest=manifest,
        policy_md=policy_md_path.read_text(encoding="utf-8"),
        manifest_hash=manifest_hash,
    )


def resolve_policy(config: Any, policy_id: str | None = None) -> Policy:
    chosen = policy_id or config.get("policy.default")
    enabled = list(config.get("policy.enabled", []))
    if chosen not in enabled:
        raise PolicyNotFoundError(f"policy not enabled: {chosen}")
    try:
        return load_policy(chosen)
    except PolicyNotFoundError:
        raise
