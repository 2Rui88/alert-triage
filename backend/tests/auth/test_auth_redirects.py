"""Open-redirect protection: ``next`` sanitisation and login error redirects."""

from __future__ import annotations

from urllib.parse import unquote

import pytest

from app.auth.redirects import (
    build_frontend_url,
    build_login_error_path,
    normalise_allowed_prefixes,
    sanitize_next_path,
)

PREFIXES = ("/incidents", "/notifications")
DEFAULT = "/incidents"


def _sanitize(candidate: str | None, prefixes: tuple[str, ...] = PREFIXES, default: str = DEFAULT) -> str:
    return sanitize_next_path(candidate, allowed_prefixes=prefixes, default_path=default)


@pytest.mark.parametrize(
    "candidate",
    [
        "/incidents",
        "/incidents/",
        "/incidents/inc-123",
        "/incidents/inc_123?status=open&service=checkout",
        "/incidents/abc?tab=report",
        "/notifications",
        "/notifications?unread_only=true",
        "/notifications/abc",
    ],
)
def test_safe_in_site_paths_are_preserved(candidate: str) -> None:
    if candidate == "/incidents/":
        # Trailing slash is normalised away conservatively (falls back to default).
        assert _sanitize(candidate) == "/incidents"
    else:
        assert _sanitize(candidate) == candidate


@pytest.mark.parametrize(
    "candidate",
    [
        None,
        "",
        "incidents",
        "https://evil.example/incidents",
        "http://evil.example/incidents",
        "//evil.example/incidents",
        "///evil.example",
        "/\\evil.example",
        "/incidents\\..\\admin",
        "/incidents/../admin",
        "/incidents/..",
        "/incidents/./x",
        "/incidents/%2e%2e/admin",
        "/incidents/%2F%2Fevil.example",
        "/%2F%2Fevil.example",
        "/incidents\r\nSet-Cookie: pwned=1",
        "/incidents\nX-Injected: yes",
        "/incidents\r",
        "/incidents#fragment",
        "/incidents?x=1#fragment",
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "/login",
        "/admin",
        "/incidents-evil",
        "/notifications-evil",
        "/incidents//other",
        "/incidents/",
        " /incidents",
        "/incidents ",
        "/incidents?x=<script>alert(1)</script>",
        "/incidents?x=%2F%2Fevil",
        "//app.example.test/incidents",
        "///app.example.test/incidents",
        "\\\\evil.example\\incidents",
        "/incidents\u0000",
        "/incidents?next=https://evil.example",
        "/" + "a" * 600,
    ],
)
def test_unsafe_or_unlisted_next_falls_back(candidate: str | None) -> None:
    assert _sanitize(candidate) == "/incidents"


def test_decoded_payloads_cannot_bypass() -> None:
    # Browsers/FastAPI URL-decode the query once; check both single and double encodings.
    encoded = "next=%2F%2Fevil.example%2Fincidents"
    assert _sanitize(unquote(encoded.split("=", 1)[1])) == "/incidents"
    double_encoded = "%252F%252Fevil.example"
    assert _sanitize(unquote(double_encoded)) == "/incidents"
    assert _sanitize(unquote("%2fincidents%2f..%2fadmin")) == "/incidents"
    assert _sanitize(unquote("%2Fincidents%0d%0aSet-Cookie%3A%20x%3D1")) == "/incidents"


def test_crlf_and_control_chars_never_survive() -> None:
    for candidate in (
        "/incidents\r\nX-Evil: 1",
        "/incidents\nX-Evil: 1",
        "/incidents\tfoo",
        "/incidents\x00",
        "/incidents\x7f",
    ):
        result = _sanitize(candidate)
        assert result == "/incidents"
        assert "\r" not in result and "\n" not in result and "\x00" not in result


def test_prefix_boundary_is_enforced() -> None:
    assert _sanitize("/incidents/abc") == "/incidents/abc"
    assert _sanitize("/incidents-other/abc") == "/incidents"
    assert _sanitize("/incidents2") == "/incidents"
    assert _sanitize("/notifications/abc") == "/notifications/abc"
    assert _sanitize("/notifications-admin") == "/incidents"


def test_configurable_prefixes_and_default() -> None:
    prefixes = ("/incidents", "/reports")
    assert _sanitize("/reports/r1", prefixes, "/reports") == "/reports/r1"
    assert _sanitize("https://evil.example", prefixes, "/reports") == "/reports"
    assert _sanitize("/notifications", prefixes, "/reports") == "/reports"
    assert _sanitize(None, prefixes, "/reports") == "/reports"
    # An invalid configured default falls back to the first valid prefix.
    assert _sanitize("/reports", prefixes, "https://evil.example") == "/incidents"
    assert _sanitize("/reports", (), "/incidents") == "/"


def test_normalise_allowed_prefixes_drops_unsafe_entries() -> None:
    assert normalise_allowed_prefixes(["/incidents", "/incidents/", "/notifications"]) == (
        "/incidents",
        "/notifications",
    )
    assert normalise_allowed_prefixes(["incidents", "//evil.example", "/a/../b", "/x?y=1", 42]) == ()  # type: ignore[list-item]


def test_build_frontend_url_joins_safely() -> None:
    assert build_frontend_url("https://app.example.test", "/incidents") == (
        "https://app.example.test/incidents"
    )
    assert build_frontend_url("https://app.example.test/", "/incidents/1") == (
        "https://app.example.test/incidents/1"
    )
    assert build_frontend_url("", "/login?error=oidc_failed") == "/login?error=oidc_failed"


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("oidc_state_invalid", "/login?error=oidc_state_invalid"),
        ("oidc_failed", "/login?error=oidc_failed"),
        ("oidc_denied", "/login?error=oidc_denied"),
        ("oidc_unavailable", "/login?error=oidc_unavailable"),
        ("", "/login?error=oidc_failed"),
        ("access_denied by IdP: secret", "/login?error=oidc_failed"),
        ("../admin", "/login?error=oidc_failed"),
        ("oidc_failed\r\nX-Evil: 1", "/login?error=oidc_failed"),
        ("A" * 80, "/login?error=oidc_failed"),
    ],
)
def test_login_error_codes_are_fixed_enums(code: str, expected: str) -> None:
    path = build_login_error_path(code)
    assert path == expected
    assert "\r" not in path and "\n" not in path
