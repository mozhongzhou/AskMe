"""Stable error codes and exception types for AskMe.

Codes are part of the contract (see docs/contracts/mcp-tools.md and docs/contracts/README.md).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


def i18n_details(key: str, **params: Any) -> dict[str, Any]:
    """Extra error details for UI localization; the canonical ``message`` stays intact."""
    out: dict[str, Any] = {"message_key": key}
    clean = {k: v for k, v in params.items() if v is not None}
    if clean:
        out["params"] = clean
    return out


class AskMeError(Exception):
    """Base error carrying a stable contract error code."""

    code = "INTERNAL_ERROR"

    def __init__(self, message: str = "", *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message or self.code)
        self.message = message or self.code
        self.details: dict[str, Any] = dict(details or {})

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "details": self.details}


class ConfigError(AskMeError):
    code = "CONFIG_INVALID"


class ValidationError(AskMeError):
    code = "SCHEMA_VIOLATION"


class NotFoundError(AskMeError):
    code = "NOT_FOUND"


class WorkspaceNotFoundError(NotFoundError):
    code = "WORKSPACE_NOT_FOUND"


class TaskNotFoundError(NotFoundError):
    code = "TASK_NOT_FOUND"


class QuestionNotFoundError(NotFoundError):
    code = "QUESTION_NOT_FOUND"


class CandidateSetNotFoundError(NotFoundError):
    code = "CANDIDATE_SET_NOT_FOUND"


class InfoNodeNotFoundError(NotFoundError):
    code = "INFO_NODE_NOT_FOUND"


class PolicyNotFoundError(NotFoundError):
    code = "POLICY_NOT_FOUND"


class StaleRevisionError(AskMeError):
    code = "STALE_REVISION"

    def __init__(self, expected: int, actual: int) -> None:
        super().__init__(
            f"expected revision {expected}, actual {actual}",
            details={"expected_revision": expected, "current_revision": actual},
        )


class StaleBranchRevisionError(AskMeError):
    code = "STALE_BRANCH_REVISION"

    def __init__(self, expected: int, actual: int) -> None:
        super().__init__(
            f"expected branch revision {expected}, actual {actual}",
            details={"expected_branch_revision": expected, "current_branch_revision": actual},
        )


class StaleQuestionRevisionError(AskMeError):
    code = "STALE_QUESTION_REVISION"

    def __init__(self, expected: int, actual: int) -> None:
        super().__init__(
            f"expected question revision {expected}, actual {actual}",
            details={"expected_question_revision": expected, "current_question_revision": actual},
        )


class StaleReferenceError(AskMeError):
    code = "STALE_REFERENCE"


class WorkItemCancelledError(AskMeError):
    code = "WORK_ITEM_CANCELLED"


class WorkItemError(AskMeError):
    code = "WORK_ITEM_INVALID"


class BindingConflictError(AskMeError):
    code = "BINDING_CONFLICT"


class BindingNotActiveError(AskMeError):
    code = "BINDING_NOT_ACTIVE"


class BindingCodeError(AskMeError):
    code = "BINDING_CODE_INVALID"


class LegacyReadOnlyError(AskMeError):
    code = "LEGACY_READ_ONLY"


class MultiBranchDisabledError(AskMeError):
    code = "MULTI_BRANCH_DISABLED"


class ResultBarrierPendingError(AskMeError):
    code = "RESULT_BARRIER_PENDING"


class StaleResultBaseError(AskMeError):
    code = "STALE_RESULT_BASE"


class ResultError(AskMeError):
    code = "RESULT_INVALID"


class IdempotencyConflictError(AskMeError):
    code = "IDEMPOTENCY_CONFLICT"


class StateTransitionError(AskMeError):
    code = "INVALID_STATE_TRANSITION"


class AnalysisValidationError(AskMeError):
    code = "ANALYSIS_SCHEMA_INVALID"

    def __init__(self, message: str, *, error_path: str = "$", code: str | None = None) -> None:
        super().__init__(message, details={"path": error_path})
        if code:
            self.code = code


class EvidenceNotAvailableError(AnalysisValidationError):
    code = "EVIDENCE_NOT_AVAILABLE"


class ReferenceResolutionError(AnalysisValidationError):
    code = "REFERENCE_RESOLUTION_FAILED"


class ConfirmationRequiredError(AskMeError):
    code = "CONFIRMATION_REQUIRED"


class AnalysisPendingError(AskMeError):
    code = "ANALYSIS_PENDING"


class AnalysisDomainError(AskMeError):
    code = "ANALYSIS_DOMAIN_INVALID"


class ConfirmationInvalidError(AskMeError):
    code = "CONFIRMATION_INVALID"


class AuthError(AskMeError):
    code = "UNAUTHORIZED"


class PairingCodeError(AuthError):
    code = "PAIRING_CODE_INVALID"


class SessionInvalidError(AuthError):
    code = "SESSION_INVALID"


class CsrfError(AuthError):
    code = "CSRF_INVALID"


class OriginForbiddenError(AuthError):
    code = "ORIGIN_FORBIDDEN"


class HostForbiddenError(AuthError):
    code = "HOST_FORBIDDEN"


class ForbiddenError(AskMeError):
    code = "FORBIDDEN"


class MigrationError(AskMeError):
    code = "MIGRATION_FAILED"


@dataclass(frozen=True)
class ErrorInfo:
    code: str
    message: str
    path: str | None = None
    details: dict[str, Any] = field(default_factory=dict)
