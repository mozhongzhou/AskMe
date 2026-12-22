"""Browser/API security helpers: token hashing, cookie, Host/Origin, CSP, safe paths."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from pathlib import Path
from typing import Iterable

from ...errors import CsrfError, HostForbiddenError, OriginForbiddenError, ValidationError

SESSION_COOKIE = "askme_session"


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def new_secret(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def constant_time_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


def allowed_hosts(port: int) -> set[str]:
    return {
        f"127.0.0.1:{port}",
        f"localhost:{port}",
        f"[::1]:{port}",
    }


def validate_host_header(host_header: str | None, port: int) -> None:
    """Reject DNS-rebinding style Host headers (only loopback names/port allowed)."""
    if not host_header or host_header.strip().lower() not in allowed_hosts(port):
        raise HostForbiddenError("Host header must be loopback with the configured port")


def allowed_origins(port: int) -> set[str]:
    return {
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
        f"http://[::1]:{port}",
    }


def validate_origin_header(origin: str | None, port: int) -> None:
    """If Origin is present it must be the local Panel origin; never emit CORS headers."""
    if origin is None or origin == "" or origin == "null":
        if origin == "null":
            raise OriginForbiddenError("Origin 'null' is not allowed")
        return
    if origin.rstrip("/").lower() not in {o.lower() for o in allowed_origins(port)}:
        raise OriginForbiddenError("cross-origin request rejected")


def cookie_value(cookie_header: str | None, name: str) -> str | None:
    if not cookie_header:
        return None
    for part in cookie_header.split(";"):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        if key.strip() == name:
            return value.strip()
    return None


def make_session_cookie(session_token: str, *, max_age: int, secure: bool = False) -> str:
    value = f"{SESSION_COOKIE}={session_token}; HttpOnly; SameSite=Strict; Path=/; Max-Age={max_age}"
    if secure:
        value += "; Secure"
    return value


def clear_session_cookie() -> str:
    return f"{SESSION_COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"


def verify_csrf(provided: str | None, expected_hash: str) -> None:
    if not provided or not constant_time_equal(sha256_hex(provided), expected_hash):
        raise CsrfError("CSRF token missing or invalid")


def security_headers(*, csp: bool = True) -> dict[str, str]:
    headers = {
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
        "Cache-Control": "no-store",
    }
    if csp:
        headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
    return headers


def safe_join(base: str | Path, relative: str) -> Path:
    """Resolve a user-supplied relative path under base; reject traversal/absolute paths."""
    base_path = Path(base).resolve()
    if not relative or "\x00" in relative:
        raise ValidationError("invalid path")
    candidate = (base_path / relative)
    # reject absolute / drive-qualified inputs before resolve
    if Path(relative).is_absolute() or ":" in relative or ".." in Path(relative).parts:
        raise ValidationError("path traversal rejected")
    resolved = candidate.resolve()
    try:
        resolved.relative_to(base_path)
    except ValueError as exc:
        raise ValidationError("path traversal rejected") from exc
    return resolved


def file_mode_private(path: str | Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
