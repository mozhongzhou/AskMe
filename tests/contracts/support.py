"""Shared helpers for AskMe contract tests (Phase 0)."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

ROOT = Path(__file__).resolve().parents[2]
SCHEMAS_DIR = ROOT / "schemas"
EXAMPLES_DIR = ROOT / "examples"

FORMAT_CHECKER = FormatChecker()


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache(maxsize=1)
def schema_docs() -> dict[str, dict]:
    docs: dict[str, dict] = {}
    for path in sorted(SCHEMAS_DIR.glob("*.json")):
        data = load_json(path)
        if isinstance(data, dict) and "$id" in data and "$schema" in data:
            docs[data["$id"]] = data
        elif path.name == "domain-events.v1.json":
            env = data["envelope_schema"]
            docs[env["$id"]] = env
    return docs


@lru_cache(maxsize=1)
def registry() -> Registry:
    resources = [
        (uri, Resource.from_contents(doc, default_specification=DRAFT202012))
        for uri, doc in schema_docs().items()
    ]
    return Registry().with_resources(resources)


def validator_for(uri: str) -> Draft202012Validator:
    doc = schema_docs()[uri]
    return Draft202012Validator(doc, registry=registry(), format_checker=FORMAT_CHECKER)


def validate_instance(instance: Any, uri: str) -> None:
    validator_for(uri).validate(instance)


def errors_for(instance: Any, uri: str) -> list[str]:
    validator = validator_for(uri)
    return [f"{'/'.join(map(str, e.path))}: {e.message}" for e in validator.iter_errors(instance)]


def resolve_ref(ref: str, current_root: dict) -> tuple[dict, dict]:
    """Resolve a JSON pointer ref (local or absolute-URI + pointer) to (target, root_doc)."""
    if ref.startswith("#/"):
        target = current_root
        for part in ref[2:].split("/"):
            target = target[part.replace("~1", "/").replace("~0", "~")]
        return target, current_root
    if "#" in ref:
        base, pointer = ref.split("#", 1)
        root = schema_docs()[base]
        target = root
        if pointer.startswith("/"):
            for part in pointer[1:].split("/"):
                target = target[part.replace("~1", "/").replace("~0", "~")]
        return target, root
    if ref in schema_docs():
        root = schema_docs()[ref]
        return root, root
    raise KeyError(f"Unsupported ref: {ref}")


_ZERO = "0" * 32


def _string_for_pattern(pattern: str) -> str:
    candidates: list[str] = []
    m = re.fullmatch(r"\^([a-z]+)_\[0-9a-f\]\{32\}\$", pattern)
    if m:
        return m.group(1) + "_" + _ZERO
    if pattern == "^[a-z]{1,12}_[0-9a-f]{32}$":
        return "srv_" + _ZERO
    if pattern == "^ws_[A-Za-z0-9_]{1,64}$":
        return "ws_default_learn"
    if "proposal|info_node" in pattern:
        return "answer:aaaaaaaa"
    if pattern == "^[a-f0-9]{64}$":
        return "a" * 64
    if pattern == "^[A-Za-z0-9][A-Za-z0-9_.:-]*$":
        return "idem_0001"
    if pattern == "^\\d+\\.\\d+$":
        return "1.0"
    candidates = ["a" * 8, "a", _ZERO, "answer:aaaaaaaa", "idem_0001"]
    for c in candidates:
        if re.fullmatch(pattern, c):
            return c
    raise ValueError(f"Cannot synthesize string for pattern {pattern!r}")


def minimal_instance(schema: dict, root_doc: dict | None = None) -> Any:
    """Build a minimal instance satisfying a local JSON Schema (enough for contract smoke tests)."""
    if root_doc is None:
        root_doc = schema
    if "$ref" in schema:
        target, target_root = resolve_ref(schema["$ref"], root_doc)
        return minimal_instance(target, target_root)
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    if "oneOf" in schema:
        for branch in schema["oneOf"]:
            if branch.get("type") == "null":
                continue
            return minimal_instance(branch, root_doc)
        return None
    if "anyOf" in schema:
        return minimal_instance(schema["anyOf"][0], root_doc)
    if "allOf" in schema:
        merged: dict = {"type": "object", "properties": {}, "required": []}
        for branch in schema["allOf"]:
            inst = minimal_instance(branch, root_doc)
            if isinstance(inst, dict):
                merged["properties"].update(inst)
                merged["required"].extend(inst.keys())
        return {k: minimal_instance({"type": "object"} if False else {}, root_doc) for k in []} or _merge_allof(schema, root_doc)

    t = schema.get("type")
    if isinstance(t, list):
        non_null = [x for x in t if x != "null"]
        t = non_null[0] if non_null else "null"
    if t is None:
        if "properties" in schema:
            t = "object"
        elif "items" in schema:
            t = "array"
        else:
            return None
    if t == "null":
        return None
    if t == "object":
        out = {}
        for key in schema.get("required", []):
            out[key] = minimal_instance(schema["properties"][key], root_doc)
        return out
    if t == "array":
        n = schema.get("minItems", 0)
        if n == 0:
            return []
        item_schema = schema.get("items", {})
        return [minimal_instance(item_schema, root_doc) for _ in range(n)]
    if t == "string":
        if "pattern" in schema:
            s = _string_for_pattern(schema["pattern"])
        elif schema.get("format") == "date-time":
            s = "2026-12-18T00:00:00Z"
        elif schema.get("format") == "date":
            s = "2026-12-18"
        else:
            s = "a" * max(1, schema.get("minLength", 1))
        if len(s) < schema.get("minLength", 0):
            s = s + "a" * (schema["minLength"] - len(s))
        return s
    if t == "integer":
        return schema.get("minimum", 0)
    if t == "number":
        return schema.get("minimum", 0)
    if t == "boolean":
        return True
    return None


def _merge_allof(schema: dict, root_doc: dict) -> Any:
    obj: dict = {}
    for branch in schema["allOf"]:
        inst = minimal_instance(branch, root_doc)
        if isinstance(inst, dict):
            obj.update(inst)
    return obj
