"""Server-side ID generation.

Format: ``<prefix>_<32 lowercase hex>``. UUIDv7 is used when the interpreter
provides it (CPython 3.14 does); otherwise a random 128-bit fallback is used.
"""

from __future__ import annotations

import secrets
import uuid


def _hex32() -> str:
    uuid7 = getattr(uuid, "uuid7", None)
    if uuid7 is not None:
        return uuid7().hex
    return uuid.uuid4().hex


def new_id(prefix: str) -> str:
    if not prefix or len(prefix) > 12 or not prefix.replace("_", "").isalnum():
        raise ValueError(f"invalid id prefix: {prefix!r}")
    return f"{prefix}_{_hex32()}"


def id_for(prefix: str) -> str:
    return new_id(prefix)


def is_valid_id(prefix: str, value: str) -> bool:
    if not isinstance(value, str) or not value.startswith(prefix + "_"):
        return False
    rest = value[len(prefix) + 1:]
    return len(rest) == 32 and all(c in "0123456789abcdef" for c in rest)


def token_urlsafe(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def token_hex(nbytes: int = 32) -> str:
    return secrets.token_hex(nbytes)
