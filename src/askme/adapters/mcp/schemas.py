"""JSON Schema loading, external-ref bundling and input validation for MCP tools."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import jsonschema

from ...config import PROJECT_ROOT
from ...errors import ValidationError

_SCHEMA_CACHE: dict[str, Any] | None = None


def _load_store() -> dict[str, Any]:
    global _SCHEMA_CACHE
    if _SCHEMA_CACHE is not None:
        return _SCHEMA_CACHE
    store: dict[str, Any] = {}
    schema_dir = PROJECT_ROOT / "schemas"
    for path in sorted(schema_dir.glob("*.json")):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        sid = data.get("$id")
        if sid:
            store[sid] = data
    _SCHEMA_CACHE = store
    return store


def load_schema(name: str) -> dict[str, Any]:
    return json.loads((PROJECT_ROOT / "schemas" / name).read_text(encoding="utf-8"))


def _resolve_pointer(doc: Any, pointer: str) -> Any:
    if not pointer or pointer == "/":
        return doc
    if pointer.startswith("/"):
        pointer = pointer[1:]
    cur = doc
    for part in pointer.split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, list):
            cur = cur[int(part)]
        else:
            cur = cur[part]
    return cur


def bundle_schema(schema: dict[str, Any], *, _store: dict[str, Any] | None = None, _stack: tuple[str, ...] = ()) -> dict[str, Any]:
    """Inline all external and local $refs into a standalone schema for MCP inputSchema."""
    store = _store or _load_store()
    base_id = schema.get("$id", "")

    def walk(node: Any, current_base: str) -> Any:
        if isinstance(node, list):
            return [walk(x, current_base) for x in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node and isinstance(node["$ref"], str):
            ref = node["$ref"]
            if ref.startswith("#"):
                target_base = current_base or base_id
                target_doc = store.get(target_base, schema) if target_base else schema
                target = _resolve_pointer(target_doc, ref[1:])
                marker = f"{target_base}{ref}"
                if marker in _stack:
                    return {"type": "object"}
                return walk(copy.deepcopy(target), target_base)
            if "#" in ref:
                url, frag = ref.split("#", 1)
            else:
                url, frag = ref, ""
            target_doc = store.get(url)
            if target_doc is None:
                # leave unresolved external ref untouched (should not happen for bundled contracts)
                return dict(node)
            marker = f"{url}#{frag}"
            if marker in _stack:
                return {"type": "object"}
            target = _resolve_pointer(target_doc, frag)
            merged = walk(copy.deepcopy(target), url)
            return merged
        out = {}
        for k, v in node.items():
            if k in ("$defs", "$id", "$schema"):
                continue
            out[k] = walk(v, current_base)
        return out

    return walk(copy.deepcopy(schema), base_id)


def tool_catalog() -> dict[str, Any]:
    return load_schema("mcp-tools.v1.json")


def phase1_tools() -> dict[str, dict[str, Any]]:
    cat = tool_catalog()
    return {name: spec for name, spec in cat["tools"].items() if spec.get("phase1_exposed")}


def bundled_input_schema(tool_name: str) -> dict[str, Any]:
    cat = tool_catalog()
    if tool_name not in cat["tools"]:
        raise ValidationError(f"unknown tool: {tool_name}")
    return bundle_schema(cat["tools"][tool_name]["input_schema"])


def validate_tool_input(tool_name: str, arguments: Any) -> None:
    cat = tool_catalog()
    if tool_name not in cat["tools"]:
        raise ValidationError(f"unknown tool: {tool_name}")
    schema = bundled_input_schema(tool_name)
    try:
        jsonschema.validate(arguments, schema)
    except jsonschema.ValidationError as exc:
        path = "/" + "/".join(str(p) for p in list(exc.absolute_path)[:8])
        raise ValidationError(exc.message[:500], details={"path": path}) from exc


def validate_envelope(envelope: dict[str, Any]) -> None:
    schema = load_schema("mcp-envelope.v1.schema.json")
    jsonschema.validate(envelope, schema)
