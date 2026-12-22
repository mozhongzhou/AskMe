"""Logging helpers with conservative redaction.

Never log raw answer text, prompts, tokens, cookies, pairing codes or keys.
Only whitelisted scalar metadata is emitted by helpers in this module.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Iterable

SECRET_KEY_RE = re.compile(
    r"(token|secret|password|passwd|authorization|cookie|csrf|pairing|api[_-]?key|credential)",
    re.IGNORECASE,
)
CONTENT_KEY_RE = re.compile(
    r"^(raw_text|content|text|quote|summary|description|notes|message|feedback|delta|delta_json|"
    r"raw|body|prompt|completion|answer_text|head_question)$",
    re.IGNORECASE,
)
BEARER_RE = re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+")
TOKENISH_RE = re.compile(r"\b([A-Za-z0-9_-]{32,})\b")


def redact_string(value: str) -> str:
    value = BEARER_RE.sub(r"\1[REDACTED]", value)
    return TOKENISH_RE.sub("[REDACTED]", value)


def redact_value(value: Any, *, secrets: Iterable[str] = ()) -> Any:
    """Recursively redact sensitive keys and secret substrings."""
    secret_list = [s for s in secrets if s]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key = str(k)
            if SECRET_KEY_RE.search(key) or CONTENT_KEY_RE.match(key):
                out[key] = "[REDACTED]"
            else:
                out[key] = redact_value(v, secrets=secret_list)
        return out
    if isinstance(value, (list, tuple)):
        return [redact_value(v, secrets=secret_list) for v in value]
    if isinstance(value, str):
        result = redact_string(value)
        for secret in secret_list:
            result = result.replace(secret, "[REDACTED]")
        return result
    return value


def configure_logging(log_dir: Path | None = None, *, level: int = logging.INFO) -> logging.Logger:
    """Configure an AskMe logger without touching the root logger."""
    logger = logging.getLogger("askme")
    logger.setLevel(level)
    logger.propagate = False
    if not logger.handlers:
        handler: logging.Handler
        if log_dir is not None:
            log_dir.mkdir(parents=True, exist_ok=True)
            handler = logging.FileHandler(log_dir / "askme.log", encoding="utf-8")
        else:
            handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        logger.addHandler(handler)
    return logger


def safe_log(logger: logging.Logger, level: int, event: str, **fields: Any) -> None:
    """Log a structured whitelisted event; sensitive keys are redacted."""
    safe_fields = redact_value(fields)
    parts = " ".join(f"{k}={safe_fields[k]!r}" for k in sorted(safe_fields))
    logger.log(level, "%s %s", event, parts)
