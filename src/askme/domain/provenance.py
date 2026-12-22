"""Server-side provenance derivation and activation clamping (ADR-013/008)."""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from .enums import (
    ActivationState,
    ContentForm,
    InfoNodeKind,
    OriginType,
    Sensitivity,
    Verification,
)

SPECULATIVE_KINDS = {InfoNodeKind.BELIEF, InfoNodeKind.VALUE, InfoNodeKind.ASSUMPTION, InfoNodeKind.PREDICTION}
NEVER_AUTO_ACTIVE_KINDS = {InfoNodeKind.BELIEF, InfoNodeKind.VALUE, InfoNodeKind.ASSUMPTION}
WEAK_VERIFICATION = {Verification.UNVERIFIED, Verification.DISPUTED, Verification.REFUTED}


def answer_origin_for(channel: str, actor_type: str) -> OriginType:
    """Normal answers: panel + PANEL_USER -> PANEL_USER; MCP/HOST_AGENT -> HOST_REPORTED_USER_INPUT."""
    if channel == "panel" and actor_type == "PANEL_USER":
        return OriginType.PANEL_USER
    if channel == "mcp" and actor_type == "HOST_AGENT":
        return OriginType.HOST_REPORTED_USER_INPUT
    raise ValueError(f"unsupported answer channel/actor combination: {channel}/{actor_type}")


def _strip(text: str) -> str:
    return (text or "").strip()


def derive_info_node_provenance(
    *,
    content: str,
    source_refs: Iterable[str],
    kind: str,
    answers: Mapping[str, Mapping[str, Any]],
    evidence_quotes: Mapping[str, str] | None = None,
    panel_author: bool = False,
) -> tuple[OriginType, ContentForm]:
    """Derive (origin_type, content_form) without trusting model self-report.

    Rules (priority order, ADR-013 §4):
    1. Panel author -> PANEL_USER (+ VERBATIM_QUOTE if content is a verbatim
       substring of an answer text, else STRUCTURED_SUMMARY)
    2. content is a verbatim substring of a referenced answer -> that answer's
       origin_type + VERBATIM_QUOTE
    3. content is a verbatim substring of referenced evidence quote (Phase 2)
       -> TOOL_EVIDENCE + EXTERNAL_EXCERPT
    4. otherwise LLM analysis -> AGENT_INFERENCE + INFERENCE for speculative
       kinds, STRUCTURED_SUMMARY otherwise
    """
    stripped = _strip(content)
    refs = list(source_refs)

    referenced_answer_texts: list[tuple[str, str]] = []
    for ref in refs:
        if ref.startswith("answer:"):
            aid = ref.split(":", 1)[1]
            answer = answers.get(aid)
            if answer is not None:
                text = answer.get("raw_text") or answer.get("text") or ""
                if text:
                    referenced_answer_texts.append((answer.get("origin_type", OriginType.HOST_REPORTED_USER_INPUT), text))

    def matches_answer() -> tuple[OriginType, ContentForm] | None:
        if not stripped:
            return None
        for origin, text in referenced_answer_texts:
            if stripped in _strip(text):
                return OriginType(origin), ContentForm.VERBATIM_QUOTE
        return None

    def matches_any_answer() -> bool:
        if not stripped:
            return False
        for answer in answers.values():
            text = answer.get("raw_text") or answer.get("text") or ""
            if text and stripped in _strip(text):
                return True
        return False

    if panel_author:
        if matches_any_answer():
            return OriginType.PANEL_USER, ContentForm.VERBATIM_QUOTE
        return OriginType.PANEL_USER, ContentForm.STRUCTURED_SUMMARY

    matched = matches_answer()
    if matched is not None:
        return matched

    if evidence_quotes and stripped:
        for quote in evidence_quotes.values():
            if stripped in _strip(quote):
                return OriginType.TOOL_EVIDENCE, ContentForm.EXTERNAL_EXCERPT

    if InfoNodeKind(kind) in SPECULATIVE_KINDS:
        return OriginType.AGENT_INFERENCE, ContentForm.INFERENCE
    return OriginType.AGENT_INFERENCE, ContentForm.STRUCTURED_SUMMARY


def has_direct_answer_source(source_refs: Iterable[str]) -> bool:
    return any(str(r).startswith("answer:") for r in source_refs)


def clamp_activation(
    *,
    proposal_activation: str,
    kind: str,
    sensitivity: str,
    verification: str,
    origin_type: str,
    content_form: str,
    source_refs: Iterable[str],
    activation_policy: str = "recommended",
    type_policy: Mapping[str, str] | None = None,
) -> tuple[ActivationState | None, str]:
    """Clamp a model proposal according to Server policy.

    Returns (state, reason_code). ``None`` means DO_NOT_ACTIVATE (no reference).
    Models can only downgrade; Server never upgrades PENDING/DO_NOT proposals.
    ``HOST_REPORTED_CONSENT`` cannot auto-activate high-risk nodes.
    """
    kind_enum = InfoNodeKind(kind)
    sens = Sensitivity(sensitivity)
    ver = Verification(verification)
    if proposal_activation == "DO_NOT_ACTIVATE":
        return None, "DO_NOT_ACTIVATE"

    policy = activation_policy
    if policy == "type_based":
        mapped = (type_policy or {}).get(str(kind_enum))
        policy = mapped if mapped in ("confirm_all", "recommended") else "recommended"

    # High-risk nodes can never be auto-activated from a model proposal.
    if proposal_activation == "PENDING_CONFIRMATION":
        return ActivationState.PENDING_CONFIRMATION, "PROPOSAL_PENDING_CONFIRMATION"
    if policy == "confirm_all":
        return ActivationState.PENDING_CONFIRMATION, "POLICY_CONFIRM_ALL"
    if sens != Sensitivity.NORMAL:
        return ActivationState.PENDING_CONFIRMATION, "SENSITIVITY_REQUIRES_CONFIRMATION"
    if kind_enum in NEVER_AUTO_ACTIVE_KINDS:
        return ActivationState.PENDING_CONFIRMATION, "KIND_REQUIRES_CONFIRMATION"
    if origin_type == OriginType.HOST_REPORTED_CONSENT:
        return ActivationState.PENDING_CONFIRMATION, "CONSENT_NOT_ENOUGH_FOR_AUTO_ACTIVATION"
    if not has_direct_answer_source(source_refs):
        return ActivationState.PENDING_CONFIRMATION, "NO_DIRECT_ANSWER_SOURCE"
    if ver in WEAK_VERIFICATION and content_form == ContentForm.INFERENCE:
        return ActivationState.PENDING_CONFIRMATION, "WEAK_INFERENCE"
    if content_form in (ContentForm.INFERENCE, ContentForm.EXTERNAL_EXCERPT):
        return ActivationState.PENDING_CONFIRMATION, "WEAK_INFERENCE"
    if origin_type not in (OriginType.AGENT_INFERENCE, OriginType.PANEL_USER, OriginType.HOST_REPORTED_USER_INPUT):
        return ActivationState.PENDING_CONFIRMATION, "ORIGIN_REQUIRES_CONFIRMATION"
    return ActivationState.ACTIVE, "AUTO_POLICY"
