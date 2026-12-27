"""Safe redirect helpers for browser-facing auth flows.

``next`` values are untrusted client input. They must be same-site absolute paths under an
explicitly allowed prefix; everything else falls back to the configured default path. The
candidate arrives URL-decoded from the query string. We also reject any percent sign so a
double-encoded payload (``%252F%252Fevil``) cannot be decoded again downstream, and reject
backslashes, control characters (CR/LF), schemes, network-path references and dot segments.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from urllib.parse import urlsplit

_MAX_NEXT_PATH_LENGTH = 512
_SAFE_NEXT_PATH = re.compile(r"^[A-Za-z0-9_\-./?=&~]+$")
_SAFE_ERROR_CODE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
_SAFE_PREFIX = re.compile(r"^/[A-Za-z0-9_\-]+(?:/[A-Za-z0-9_\-]+)*$")
_DEFAULT_ERROR_CODE = "oidc_failed"


def normalise_allowed_prefixes(allowed_prefixes: Sequence[str]) -> tuple[str, ...]:
    """Return clean path prefixes; invalid entries are dropped (fail closed)."""

    prefixes: list[str] = []
    for raw in allowed_prefixes:
        if not isinstance(raw, str):
            continue
        candidate = raw.rstrip("/")
        if not candidate or not _SAFE_PREFIX.fullmatch(candidate):
            continue
        if ".." in candidate.split("/"):
            continue
        if candidate not in prefixes:
            prefixes.append(candidate)
    return tuple(prefixes)


def _is_safe_candidate(candidate: str, prefixes: tuple[str, ...]) -> bool:
    if not candidate or len(candidate) > _MAX_NEXT_PATH_LENGTH:
        return False
    if not candidate.startswith("/") or candidate.startswith("//"):
        return False
    if "\\" in candidate or ".." in candidate:
        return False
    try:
        # The regex only admits printable ASCII; reject control characters explicitly
        # as well so CR/LF header injection can never survive into a Location header.
        if any(ord(char) < 0x20 or ord(char) == 0x7F for char in candidate):
            return False
    except TypeError:  # pragma: no cover - defensive for non-str input
        return False
    if not _SAFE_NEXT_PATH.fullmatch(candidate):
        return False
    try:
        parts = urlsplit(candidate)
    except ValueError:
        return False
    if parts.scheme or parts.netloc or parts.fragment:
        return False
    if not parts.path.startswith("/"):
        return False
    segments = parts.path.split("/")[1:]
    if not segments or any(segment in {"", ".", ".."} for segment in segments):
        return False
    return any(parts.path == prefix or parts.path.startswith(prefix + "/") for prefix in prefixes)


def sanitize_next_path(
    candidate: str | None,
    *,
    allowed_prefixes: Sequence[str],
    default_path: str,
) -> str:
    """Return a safe in-site path, or the configured fallback.

    If the configured fallback itself is invalid the first valid allowed prefix is used;
    when no prefix is usable the only safe fallback is ``"/"``.
    """

    prefixes = normalise_allowed_prefixes(allowed_prefixes)
    if prefixes and _is_safe_candidate(default_path, prefixes):
        fallback = default_path
    elif prefixes:
        # A malformed configured fallback is a configuration/security failure. Fail
        # closed to the first trusted prefix even when the supplied candidate happens
        # to be valid; never silently normalise around a broken security default.
        return prefixes[0]
    else:
        fallback = "/"
    if not isinstance(candidate, str):
        return fallback
    if not _is_safe_candidate(candidate, prefixes):
        return fallback
    return candidate


def build_frontend_url(frontend_base_url: str, path: str) -> str:
    """Join the configured frontend origin with an already-sanitised absolute path."""

    base = frontend_base_url.rstrip("/")
    if not path.startswith("/"):
        path = "/" + path
    return f"{base}{path}" if base else path


def build_login_error_path(code: str) -> str:
    """Build ``/login?error=<fixed code>``; unknown codes collapse to ``oidc_failed``."""

    safe_code = code if isinstance(code, str) and _SAFE_ERROR_CODE.fullmatch(code) else _DEFAULT_ERROR_CODE
    return f"/login?error={safe_code}"


__all__ = [
    "build_frontend_url",
    "build_login_error_path",
    "normalise_allowed_prefixes",
    "sanitize_next_path",
]
