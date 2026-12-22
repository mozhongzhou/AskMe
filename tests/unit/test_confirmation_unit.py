import pytest

from askme.adapters.http import security
from askme.application.confirmation_service import operation_fingerprint
from askme.errors import CsrfError, HostForbiddenError, OriginForbiddenError, ValidationError


def test_token_hash_and_constant_time():
    h = security.sha256_hex("abc")
    assert len(h) == 64 and h == security.sha256_hex("abc")
    assert security.constant_time_equal("abc", "abc")
    assert not security.constant_time_equal("abc", "abd")


def test_cookie_and_csrf():
    cookie = security.make_session_cookie("tok", max_age=3600)
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie and "Path=/" in cookie
    assert cookie.startswith("askme_session=tok;")
    assert security.cookie_value("other=1; askme_session=abc; x=2", "askme_session") == "abc"
    assert security.cookie_value(None, "askme_session") is None
    expected = security.sha256_hex("csrf-token")
    security.verify_csrf("csrf-token", expected)
    with pytest.raises(CsrfError):
        security.verify_csrf("wrong", expected)
    with pytest.raises(CsrfError):
        security.verify_csrf(None, expected)


def test_host_origin_and_headers():
    for host in ("127.0.0.1:18741", "localhost:18741", "[::1]:18741"):
        security.validate_host_header(host, 18741)
    for bad in ("evil.com:18741", "127.0.0.1:9999", None, "127.0.0.1"):
        with pytest.raises(HostForbiddenError):
            security.validate_host_header(bad, 18741)
    security.validate_origin_header("http://127.0.0.1:18741", 18741)
    security.validate_origin_header("http://localhost:18741", 18741)
    security.validate_origin_header(None, 18741)
    for bad in ("http://evil.com", "null", "https://127.0.0.1:18741"):
        with pytest.raises(OriginForbiddenError):
            security.validate_origin_header(bad, 18741)
    headers = security.security_headers()
    assert "Content-Security-Policy" in headers and "frame-ancestors 'none'" in headers["Content-Security-Policy"]
    assert headers["X-Content-Type-Options"] == "nosniff"


def test_safe_join_blocks_traversal(tmp_path):
    base = tmp_path / "exports"
    base.mkdir()
    target = base / "a.txt"
    target.write_text("ok", encoding="utf-8")
    assert security.safe_join(base, "a.txt") == target.resolve()
    for bad in ("../secret", "/etc/passwd", "C:/Windows/win.ini", "a/../../b", "a\x00b", ""):
        with pytest.raises(ValidationError):
            security.safe_join(base, bad)


def test_operation_fingerprint_is_deterministic():
    a = operation_fingerprint({"target": "task_x", "purpose": "EXPORT_RAW_QUOTES", "n": 1})
    b = operation_fingerprint({"purpose": "EXPORT_RAW_QUOTES", "n": 1, "target": "task_x"})
    c = operation_fingerprint({"target": "task_x", "purpose": "EXPORT_RAW_QUOTES", "n": 2})
    assert len(a) == 64 and a == b and a != c
