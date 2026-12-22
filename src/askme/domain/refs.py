"""Entity reference syntax and Phase 1 resolution helpers.

Syntax (mirrors Schema entity_ref):
    (proposal|info_node|info_version|answer|answer_revision|evidence|question|conflict|todo|event|task):<id>
Bare URLs are not references and must be rejected by callers.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from ..errors import ReferenceResolutionError

REF_RE = re.compile(
    r"^(proposal|info_node|info_version|answer|answer_revision|evidence|question|conflict|todo|event|task):"
    r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"
)
REF_KINDS = ("proposal", "info_node", "info_version", "answer", "answer_revision", "evidence",
             "question", "conflict", "todo", "event", "task")
# Server-id kinds carry UUIDv7-hex style ids; proposal uses client_token.
SERVER_ID_PREFIX = {
    "info_node": "node_",
    "info_version": "nver_",
    "answer": "ans_",
    "answer_revision": "arev_",
    "evidence": "evd_",
    "question": "q_",
    "conflict": "conf_",
    "todo": "todo_",
    "event": "evt_",
    "task": "task_",
}
CLIENT_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


@dataclass(frozen=True)
class Ref:
    kind: str
    value: str

    def __str__(self) -> str:
        return f"{self.kind}:{self.value}"


def parse_ref(ref: str) -> Ref:
    if not isinstance(ref, str) or not REF_RE.match(ref):
        raise ReferenceResolutionError(f"invalid entity_ref: {ref!r}", error_path="source_refs")
    kind, value = ref.split(":", 1)
    if kind == "proposal":
        if not CLIENT_TOKEN_RE.match(value):
            raise ReferenceResolutionError(f"invalid proposal token: {value!r}", error_path="source_refs")
    else:
        prefix = SERVER_ID_PREFIX.get(kind)
        if prefix is not None:
            if not value.startswith(prefix):
                raise ReferenceResolutionError(
                    f"ref kind {kind} expects prefix {prefix}", error_path="source_refs"
                )
            rest = value[len(prefix):]
            if len(rest) != 32 or any(c not in "0123456789abcdef" for c in rest):
                raise ReferenceResolutionError(f"invalid id in ref: {ref}", error_path="source_refs")
    return Ref(kind=kind, value=value)


def is_valid_ref(ref: str) -> bool:
    try:
        parse_ref(ref)
        return True
    except ReferenceResolutionError:
        return False


def validate_refs(refs: Sequence[str], *, field: str = "source_refs", require: bool = False) -> None:
    if require and not refs:
        raise ReferenceResolutionError(f"{field} must not be empty", error_path=field)
    for ref in refs:
        try:
            parse_ref(ref)
        except ReferenceResolutionError as exc:
            raise ReferenceResolutionError(str(exc), error_path=f"{field}") from exc


def resolve_refs(
    refs: Sequence[str],
    *,
    task_id: str,
    proposals: Mapping[str, Mapping[str, Any]],
    answers: Mapping[str, Mapping[str, Any]],
    info_versions: Mapping[str, Mapping[str, Any]],
    questions: Mapping[str, str] | None = None,
    conflicts: Mapping[str, str] | None = None,
    evidence: Mapping[str, Mapping[str, Any]] | None = None,
    allow_external_evidence: bool = False,
) -> list[dict[str, Any]]:
    """Resolve refs against objects accessible to the task.

    Phase 1 rejects evidence refs (even if supplied) with EVIDENCE_NOT_AVAILABLE;
    cross-task info nodes, unknown ids and bare URLs fail with
    REFERENCE_RESOLUTION_FAILED.
    """
    resolved: list[dict[str, Any]] = []
    for ref in refs:
        parsed = parse_ref(ref)
        kind, value = parsed.kind, parsed.value
        if kind == "proposal":
            if value not in proposals:
                raise ReferenceResolutionError(f"unknown proposal ref: {ref}", error_path="source_refs")
            resolved.append({"ref": ref, "kind": kind, "id": value, "object": proposals[value]})
        elif kind == "answer":
            if value not in answers:
                raise ReferenceResolutionError(f"answer not found in task: {ref}", error_path="source_refs")
            resolved.append({"ref": ref, "kind": kind, "id": value, "object": answers[value]})
        elif kind == "info_version":
            if value not in info_versions:
                raise ReferenceResolutionError(f"info_version not accessible: {ref}", error_path="source_refs")
            resolved.append({"ref": ref, "kind": kind, "id": value, "object": info_versions[value]})
        elif kind == "info_node":
            # acceptable only if a matching accessible version exists
            if not any(v.get("info_node_id") == value for v in info_versions.values()):
                raise ReferenceResolutionError(f"info_node not accessible: {ref}", error_path="source_refs")
            resolved.append({"ref": ref, "kind": kind, "id": value, "object": None})
        elif kind == "question":
            if questions is not None and value not in questions:
                raise ReferenceResolutionError(f"question not found: {ref}", error_path="source_refs")
            resolved.append({"ref": ref, "kind": kind, "id": value, "object": None})
        elif kind == "conflict":
            if conflicts is not None and value not in conflicts:
                raise ReferenceResolutionError(f"conflict not found: {ref}", error_path="source_refs")
            resolved.append({"ref": ref, "kind": kind, "id": value, "object": None})
        elif kind == "evidence":
            if not allow_external_evidence:
                from ..errors import EvidenceNotAvailableError
                raise EvidenceNotAvailableError("evidence is not available in Phase 1", error_path="source_refs")
            if evidence is None or value not in evidence:
                raise ReferenceResolutionError(f"evidence not found: {ref}", error_path="source_refs")
            resolved.append({"ref": ref, "kind": kind, "id": value, "object": evidence[value]})
        else:
            raise ReferenceResolutionError(f"unsupported ref kind in Phase 1: {ref}", error_path="source_refs")
    return resolved


def proposal_ref(proposal_id: str) -> str:
    return f"proposal:{proposal_id}"


def info_version_ref(version_id: str) -> str:
    return f"info_version:{version_id}"


def answer_ref(answer_id: str) -> str:
    return f"answer:{answer_id}"
