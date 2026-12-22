"""External tool authorization policy interface + default (ADR-014)."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol


class ToolCategory(StrEnum):
    LOCAL_COMPUTE = "LOCAL_COMPUTE"
    PUBLIC_READ = "PUBLIC_READ"
    WRITE = "WRITE"
    PAYMENT = "PAYMENT"
    SENSITIVE_SEND = "SENSITIVE_SEND"
    HIGH_IMPACT = "HIGH_IMPACT"
    UNKNOWN = "UNKNOWN"


class AuthAction(StrEnum):
    ALLOW = "ALLOW"
    CONFIRM = "CONFIRM"
    DENY = "DENY"


@dataclass(frozen=True)
class ToolDecision:
    action: AuthAction
    reason_code: str
    requires_external_network: bool = False


class ToolAuthorizationPolicy(Protocol):
    def authorize(self, tool_name: str, category: ToolCategory, *, external_network: bool) -> ToolDecision:
        ...


class DefaultToolAuthorizationPolicy:
    """Two-stage simple rule set:

    - local computation: always allow
    - external network disabled: deny
    - enabled + low-risk public read: allow (no per-call confirmation)
    - enabled + write/payment/sensitive send/high impact: confirm
    - unknown category: confirm (never auto-run)
    """

    def __init__(self, *, external_retrieval_enabled: bool) -> None:
        self.external_retrieval_enabled = bool(external_retrieval_enabled)

    def authorize(self, tool_name: str, category: ToolCategory, *, external_network: bool = True) -> ToolDecision:
        try:
            cat = ToolCategory(category)
        except ValueError:
            cat = ToolCategory.UNKNOWN
        if not external_network or cat == ToolCategory.LOCAL_COMPUTE:
            return ToolDecision(AuthAction.ALLOW, "LOCAL_ONLY", False)
        if not self.external_retrieval_enabled:
            return ToolDecision(AuthAction.DENY, "EXTERNAL_RETRIEVAL_DISABLED", True)
        if cat == ToolCategory.PUBLIC_READ:
            return ToolDecision(AuthAction.ALLOW, "LOW_RISK_PUBLIC_READ", True)
        if cat in (ToolCategory.WRITE, ToolCategory.PAYMENT, ToolCategory.HIGH_IMPACT):
            return ToolDecision(AuthAction.CONFIRM, f"{cat.value}_REQUIRES_CONFIRMATION", True)
        if cat == ToolCategory.SENSITIVE_SEND:
            return ToolDecision(AuthAction.CONFIRM, "SENSITIVE_CONTEXT_SEND_REQUIRES_CONFIRMATION", True)
        return ToolDecision(AuthAction.CONFIRM, "UNKNOWN_TOOL_REQUIRES_CONFIRMATION", True)
