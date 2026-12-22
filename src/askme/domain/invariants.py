"""Content quality and answer rules (Phase 1)."""

from __future__ import annotations

import unicodedata

from .enums import ContentQuality, ExitKind


def classify_content_quality(raw_text: str | None) -> ContentQuality:
    text = (raw_text or "").strip()
    if not text:
        return ContentQuality.EMPTY
    meaningful = [ch for ch in text if not ch.isspace() and not unicodedata.category(ch).startswith("P") and unicodedata.category(ch) != "So"]
    if not meaningful:
        return ContentQuality.PUNCTUATION_ONLY
    return ContentQuality.SUBSTANTIVE


def is_empty_answer(exit_kind: str, raw_text: str | None) -> bool:
    """SKIP or EMPTY/PUNCTUATION_ONLY answers never create InfoNodes."""
    if exit_kind == ExitKind.SKIP:
        return True
    return classify_content_quality(raw_text) != ContentQuality.SUBSTANTIVE


def validate_exit_kind(exit_kind: str, *, raw_text: str | None, selected_option_index: int | None) -> None:
    from ..errors import ValidationError
    try:
        kind = ExitKind(exit_kind)
    except ValueError as exc:
        raise ValidationError(f"invalid exit_kind: {exit_kind}") from exc
    if kind == ExitKind.CHOICE:
        if selected_option_index is None or selected_option_index < 0:
            raise ValidationError("CHOICE requires selected_option_index")
    elif selected_option_index is not None:
        raise ValidationError("selected_option_index is only valid for CHOICE")
