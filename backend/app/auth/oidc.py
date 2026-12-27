"""OIDC authorization-code + PKCE client, login-state codec and claim resolution.

This module contains all OIDC protocol/HTTP logic and no FastAPI or Mongo imports. It is
deliberately independent from session persistence: :class:`OIDCService` returns a validated
:class:`OIDCIdentity`; ``AuthService`` turns that into a server-side session.

Security properties:
- Authorization request: random ``state``, ``nonce`` and PKCE ``code_verifier`` (S256).
  They travel in an AES-256-GCM encrypted, HttpOnly, short-lived cookie (key derived from
  the OIDC client secret via HKDF), so no plaintext verifier is exposed and no process
  memory or Redis is authoritative for login state.
- Callback: cookie is authenticated/decrypted and expiry-checked, ``state`` is compared in
  constant time, the code is exchanged at the discovered token endpoint with the PKCE
  verifier, and the ID token is verified against the discovered JWKS (RS256/ES256 only,
  ``iss``/``aud``/``exp``/``nbf``/``iat`` required and checked, nonce compared in constant
  time). JWKS is cached for ``settings.auth.oidc.jwks_cache_seconds`` and refreshed once
  when an unknown ``kid`` is seen.
- Claims: claim names come from ``settings.auth.oidc``; role mapping comes from
  ``config/policies/rbac.yaml``. Userinfo (when advertised and an access token is present)
  only fills claims missing from the ID token and must carry the same ``sub``.
- ``allowed_services``: a list restricts to those services; missing/null becomes ``[]``
  unless the mapped roles include a ``tenant_wide`` role (admin), where null means all
  services in the tenant. Admin with an explicit list is still restricted to that list.
- All failures raise :class:`OIDCError` subclasses carrying a fixed public code; provider
  bodies are never reflected to the browser.

Known limitations: client authentication uses ``client_secret_post``; no token revocation,
no ``at_hash``/``c_hash`` checks, no back-channel logout. These are acceptable for Phase 1
and documented for lead/operations.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
import jwt
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.auth.errors import (
    OIDC_UNAVAILABLE,
    OIDCClaimsError,
    OIDCProviderError,
    OIDCStateError,
)
from app.auth.rbac import RBACPolicy, permissions_for_roles, resolve_oidc_roles
from app.auth.redirects import sanitize_next_path
from app.core.clock import Clock, ensure_utc
from app.core.hashing import constant_time_equals
from app.settings import OidcConfig

ALLOWED_ID_TOKEN_ALGORITHMS = frozenset({"RS256", "ES256"})
_STATE_TOKEN_VERSION = 1
_STATE_AAD = b"alert-triage-oidc-login-state-v1"
_STATE_KDF_SALT = b"alert-triage-oidc-state-kdf-v1"
_STATE_KDF_INFO = b"oidc-login-state-encryption-key"
_STATE_FUTURE_SKEW_SECONDS = 5
_STATE_NONCE_BYTES = 12


# -- small encoding / PKCE helpers -------------------------------------------------
def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    if not isinstance(value, str) or not value:
        raise ValueError("empty base64url value")
    padding = "=" * (-len(value) % 4)
    raw = (value + padding).encode("ascii")
    return base64.b64decode(raw, altchars=b"-_", validate=True)


def generate_pkce_pair() -> tuple[str, str]:
    """Return ``(code_verifier, code_challenge)`` using the S256 method (RFC 7636)."""

    verifier = secrets.token_urlsafe(64)  # 86 unreserved characters, within 43..128
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = _b64url_encode(digest)
    return verifier, challenge


def _random_token() -> str:
    return secrets.token_urlsafe(32)  # 256 bits


def _append_query(url: str, params: Mapping[str, str]) -> str:
    parts = urlsplit(url)
    existing = parse_qsl(parts.query, keep_blank_values=True)
    query = urlencode([*existing, *params.items()])
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, parts.fragment))


# -- encrypted short-lived login state ----------------------------------------------
@dataclass(frozen=True, slots=True)
class OIDCLoginState:
    """Everything that must survive the round trip to the IdP without server state."""

    state: str
    nonce: str
    code_verifier: str
    next_path: str
    issued_at: int  # Unix epoch seconds, used to enforce the short TTL


class OIDCStateCodec:
    """AES-256-GCM codec for the short-lived OIDC login-state cookie.

    The key is derived from a secret (the OIDC client secret by default) with HKDF-SHA256
    and a fixed domain-separation salt/info. The cookie is authenticated: any tampering
    fails decryption; it is also encrypted so the PKCE verifier is not readable by the
    browser or its extensions.
    """

    def __init__(self, secret: str | bytes, *, clock: Clock, ttl_seconds: int) -> None:
        if not secret:
            raise ValueError("OIDC login-state codec requires a non-empty secret")
        if ttl_seconds <= 0:
            raise ValueError("OIDC login-state ttl_seconds must be positive")
        material = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)
        key = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=_STATE_KDF_SALT,
            info=_STATE_KDF_INFO,
        ).derive(material)
        self._aead = AESGCM(key)
        self._clock = clock
        self._ttl_seconds = ttl_seconds

    def encode(self, login_state: OIDCLoginState) -> str:
        payload = {
            "v": _STATE_TOKEN_VERSION,
            "state": login_state.state,
            "nonce": login_state.nonce,
            "verifier": login_state.code_verifier,
            "next": login_state.next_path,
            "iat": login_state.issued_at,
        }
        plaintext = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode("utf-8")
        nonce = os.urandom(_STATE_NONCE_BYTES)
        ciphertext = self._aead.encrypt(nonce, plaintext, _STATE_AAD)
        return _b64url_encode(nonce + ciphertext)

    def decode(self, token: str) -> OIDCLoginState:
        try:
            raw = _b64url_decode(token)
            if len(raw) <= _STATE_NONCE_BYTES:
                raise ValueError("truncated login state")
            nonce, ciphertext = raw[:_STATE_NONCE_BYTES], raw[_STATE_NONCE_BYTES:]
            plaintext = self._aead.decrypt(nonce, ciphertext, _STATE_AAD)
            data = json.loads(plaintext.decode("utf-8"))
            if not isinstance(data, dict) or data.get("v") != _STATE_TOKEN_VERSION:
                raise ValueError("unsupported login state version")
            state = data.get("state")
            token_nonce = data.get("nonce")
            verifier = data.get("verifier")
            next_path = data.get("next")
            issued_at = data.get("iat")
            if not all(isinstance(value, str) and value for value in (state, token_nonce, verifier)):
                raise ValueError("malformed login state")
            if not isinstance(next_path, str) or not next_path.startswith("/"):
                raise ValueError("malformed next path in login state")
            if isinstance(issued_at, bool) or not isinstance(issued_at, int):
                raise ValueError("malformed login state timestamp")
            now = int(ensure_utc(self._clock.now()).timestamp())
            if now - issued_at > self._ttl_seconds:
                raise ValueError("login state expired")
            if issued_at > now + _STATE_FUTURE_SKEW_SECONDS:
                raise ValueError("login state issued in the future")
            return OIDCLoginState(
                state=state,
                nonce=token_nonce,
                code_verifier=verifier,
                next_path=next_path,
                issued_at=issued_at,
            )
        except OIDCStateError:
            raise
        except Exception as exc:
            # Never echo decryption/JSON/padding details to the caller.
            raise OIDCStateError("OIDC login state is invalid, tampered or expired") from exc


# -- claim resolution ----------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class OIDCIdentity:
    """Validated local identity derived from OIDC claims (not yet a session)."""

    user_id: str
    display_name: str
    email: str | None
    tenant_id: str
    roles: tuple[str, ...]
    permissions: tuple[str, ...]
    allowed_services: tuple[str, ...] | None


def _non_empty_string(claims: Mapping[str, Any], name: str) -> str | None:
    value = claims.get(name)
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned:
            return cleaned
    return None


def _normalise_role_claim(claims: Mapping[str, Any], claim_name: str) -> tuple[str, ...]:
    raw = claims.get(claim_name)
    if raw is None:
        return ()
    if isinstance(raw, str):
        return (raw,) if raw else ()
    if isinstance(raw, list):
        values: list[str] = []
        for item in raw:
            if not isinstance(item, str):
                raise OIDCClaimsError(f"OIDC roles claim {claim_name!r} must contain strings")
            values.append(item)
        return tuple(values)
    raise OIDCClaimsError(f"OIDC roles claim {claim_name!r} must be a string or list of strings")


def _resolve_allowed_services(
    claims: Mapping[str, Any], *, oidc: OidcConfig, policy: RBACPolicy, roles: Sequence[str]
) -> tuple[str, ...] | None:
    """Resolve the service scope; see module docstring for the exact null/missing rules."""

    raw = claims.get(oidc.allowed_services_claim)
    tenant_wide = policy.has_tenant_wide_access(roles)
    if raw is None:
        return None if tenant_wide else ()
    if isinstance(raw, (str, bytes)) or not isinstance(raw, list):
        raise OIDCClaimsError(f"OIDC claim {oidc.allowed_services_claim!r} must be a list or null")
    services: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item.strip():
            raise OIDCClaimsError(
                f"OIDC claim {oidc.allowed_services_claim!r} entries must be non-empty strings"
            )
        cleaned = item.strip()
        if cleaned not in services:
            services.append(cleaned)
    return tuple(services)


def resolve_oidc_identity(claims: Mapping[str, Any], *, oidc: OidcConfig, policy: RBACPolicy) -> OIDCIdentity:
    """Turn verified ID-token (and optional userinfo) claims into a local identity.

    Pure function: callers must only pass claims from a signature-verified ID token. Role
    names come from the YAML mapping; the tenant is a trusted IdP claim (with a configurable
    fallback) and is never taken from the browser.
    """

    if not isinstance(claims, Mapping):
        raise OIDCClaimsError("OIDC claims must be a mapping")
    subject = _non_empty_string(claims, oidc.subject_claim)
    if subject is None:
        raise OIDCClaimsError(f"OIDC claim {oidc.subject_claim!r} is required")

    role_values = _normalise_role_claim(claims, oidc.roles_claim)
    roles = resolve_oidc_roles(policy, role_values)

    raw_tenant = claims.get(oidc.tenant_claim)
    if raw_tenant is None or (isinstance(raw_tenant, str) and not raw_tenant.strip()):
        tenant_id = oidc.default_tenant_id.strip()
        if not tenant_id:
            raise OIDCClaimsError(
                f"OIDC claim {oidc.tenant_claim!r} is missing and no default tenant is configured"
            )
    elif isinstance(raw_tenant, str):
        tenant_id = raw_tenant.strip()
    else:
        raise OIDCClaimsError(f"OIDC claim {oidc.tenant_claim!r} must be a string")

    email = _non_empty_string(claims, oidc.email_claim)
    display_name = _non_empty_string(claims, oidc.display_name_claim) or email or subject
    allowed_services = _resolve_allowed_services(claims, oidc=oidc, policy=policy, roles=roles)
    permissions = tuple(sorted(permissions_for_roles(policy, roles)))
    return OIDCIdentity(
        user_id=subject,
        display_name=display_name,
        email=email,
        tenant_id=tenant_id,
        roles=roles,
        permissions=permissions,
        allowed_services=allowed_services,
    )


# -- OIDC service --------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class OIDCLoginStart:
    """Result of ``start_login``: where to redirect and which cookie to set."""

    authorization_url: str
    state_cookie: str
    state_ttl_seconds: int


@dataclass(frozen=True, slots=True)
class OIDCCallbackResult:
    """Result of a successful callback: local identity + sanitised post-login path."""

    identity: OIDCIdentity
    next_path: str


class OIDCService:
    """Discovery, authorization redirect, code exchange, ID token verification, claims."""

    def __init__(
        self,
        *,
        oidc: OidcConfig,
        policy: RBACPolicy,
        clock: Clock,
        http_client: httpx.AsyncClient | None = None,
        state_secret: str | None = None,
    ) -> None:
        missing = [
            field
            for field in ("issuer", "client_id", "client_secret", "redirect_uri")
            if not getattr(oidc, field)
        ]
        if missing:
            raise ValueError(f"OIDC configuration is incomplete: {', '.join(missing)}")
        self._oidc = oidc
        self._policy = policy
        self._clock = clock
        self._external_client = http_client
        self._owned_client: httpx.AsyncClient | None = None
        self._state_codec = OIDCStateCodec(
            state_secret or oidc.client_secret,
            clock=clock,
            ttl_seconds=policy.login_state_ttl_seconds,
        )
        self._discovery: dict[str, Any] | None = None
        self._discovery_expires_at: datetime | None = None
        self._jwks: jwt.PyJWKSet | None = None
        self._jwks_expires_at: datetime | None = None

    # -- lifecycle / cache ------------------------------------------------------------
    @property
    def state_codec(self) -> OIDCStateCodec:
        return self._state_codec

    def _client(self) -> httpx.AsyncClient:
        if self._external_client is not None:
            return self._external_client
        if self._owned_client is None:
            self._owned_client = httpx.AsyncClient(
                timeout=self._policy.http_timeout_seconds,
                follow_redirects=False,
            )
        return self._owned_client

    async def aclose(self) -> None:
        if self._owned_client is not None:
            await self._owned_client.aclose()
            self._owned_client = None

    def _now(self) -> datetime:
        return ensure_utc(self._clock.now())

    def _cache_valid(self, expires_at: datetime | None) -> bool:
        return expires_at is not None and self._now() < expires_at

    # -- HTTP helpers -----------------------------------------------------------------
    async def _request_json(self, method: str, url: str, **kwargs: Any) -> Any:
        try:
            response = await self._client().request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise OIDCProviderError(f"OIDC {method} request failed: {url}") from exc
        if response.status_code < 200 or response.status_code >= 300:
            raise OIDCProviderError(f"OIDC endpoint returned HTTP {response.status_code}: {url}")
        try:
            return response.json()
        except ValueError as exc:
            raise OIDCProviderError(f"OIDC endpoint returned invalid JSON: {url}") from exc

    @staticmethod
    def _require_https_endpoint(discovery: Mapping[str, Any], key: str, *, required: bool) -> str | None:
        value = discovery.get(key)
        if value is None:
            if required:
                raise OIDCProviderError(f"OIDC discovery document is missing {key!r}")
            return None
        if not isinstance(value, str) or not value:
            raise OIDCProviderError(f"OIDC discovery {key!r} must be an absolute https URL")
        parts = urlsplit(value)
        if parts.scheme != "https" or not parts.netloc:
            raise OIDCProviderError(f"OIDC discovery {key!r} must be an absolute https URL")
        return value

    async def _get_discovery(self, *, force_refresh: bool = False) -> dict[str, Any]:
        if (
            not force_refresh
            and self._discovery is not None
            and self._cache_valid(self._discovery_expires_at)
        ):
            return self._discovery
        issuer = self._oidc.issuer.rstrip("/")
        url = f"{issuer}/.well-known/openid-configuration"
        try:
            data = await self._request_json("GET", url, headers={"Accept": "application/json"})
            if not isinstance(data, dict):
                raise OIDCProviderError("OIDC discovery document must be a JSON object")
            discovered_issuer = data.get("issuer")
            if not isinstance(discovered_issuer, str) or discovered_issuer.rstrip("/") != issuer:
                raise OIDCProviderError("OIDC discovery issuer does not match the configured issuer")
            validated: dict[str, Any] = {
                "issuer": discovered_issuer,
                "authorization_endpoint": self._require_https_endpoint(
                    data, "authorization_endpoint", required=True
                ),
                "token_endpoint": self._require_https_endpoint(data, "token_endpoint", required=True),
                "jwks_uri": self._require_https_endpoint(data, "jwks_uri", required=True),
                "userinfo_endpoint": self._require_https_endpoint(data, "userinfo_endpoint", required=False),
            }
        except OIDCProviderError as exc:
            # Discovery/network problems are reported as "unavailable" to the browser.
            raise OIDCProviderError(str(exc), public_code=OIDC_UNAVAILABLE) from exc
        self._discovery = validated
        self._discovery_expires_at = self._now() + timedelta(seconds=self._oidc.jwks_cache_seconds)
        return validated

    async def _get_jwks(self, *, force_refresh: bool = False) -> jwt.PyJWKSet:
        if not force_refresh and self._jwks is not None and self._cache_valid(self._jwks_expires_at):
            return self._jwks
        discovery = await self._get_discovery()
        data = await self._request_json("GET", discovery["jwks_uri"], headers={"Accept": "application/json"})
        try:
            jwks = jwt.PyJWKSet.from_dict(data)
        except Exception as exc:
            raise OIDCProviderError("OIDC JWKS document is invalid") from exc
        self._jwks = jwks
        self._jwks_expires_at = self._now() + timedelta(seconds=self._oidc.jwks_cache_seconds)
        return jwks

    @staticmethod
    def _keys_for(jwks: jwt.PyJWKSet, *, kid: str | None, alg: str) -> list[jwt.PyJWK]:
        expected_type = "RSA" if alg.startswith("RS") else "EC"
        matched: list[jwt.PyJWK] = []
        for jwk in jwks.keys:
            if kid is not None and jwk.key_id != kid:
                continue
            try:
                key_type = jwk.key_type
            except Exception:  # pragma: no cover - malformed JWK
                continue
            if key_type != expected_type:
                continue
            matched.append(jwk)
        return matched

    # -- flow steps -------------------------------------------------------------------
    async def start_login(self, next_path: str | None = None) -> OIDCLoginStart:
        """Build the authorization redirect and the encrypted login-state cookie."""

        next_safe = sanitize_next_path(
            next_path,
            allowed_prefixes=self._policy.allowed_next_prefixes,
            default_path=self._policy.default_next_path,
        )
        discovery = await self._get_discovery()
        state = _random_token()
        nonce = _random_token()
        verifier, challenge = generate_pkce_pair()
        issued_at = int(self._now().timestamp())
        state_cookie = self._state_codec.encode(
            OIDCLoginState(
                state=state,
                nonce=nonce,
                code_verifier=verifier,
                next_path=next_safe,
                issued_at=issued_at,
            )
        )
        scopes = list(self._oidc.scopes) or ["openid"]
        if "openid" not in scopes:
            scopes.insert(0, "openid")
        params = {
            "response_type": "code",
            "client_id": self._oidc.client_id,
            "redirect_uri": self._oidc.redirect_uri,
            "scope": " ".join(scopes),
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        authorization_url = _append_query(discovery["authorization_endpoint"], params)
        return OIDCLoginStart(
            authorization_url=authorization_url,
            state_cookie=state_cookie,
            state_ttl_seconds=self._policy.login_state_ttl_seconds,
        )

    async def _exchange_code(
        self, *, code: str, code_verifier: str, discovery: Mapping[str, Any]
    ) -> tuple[str, str | None]:
        form = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self._oidc.redirect_uri,
            "client_id": self._oidc.client_id,
            "client_secret": self._oidc.client_secret,
            "code_verifier": code_verifier,
        }
        data = await self._request_json(
            "POST",
            discovery["token_endpoint"],
            data=form,
            headers={"Accept": "application/json"},
        )
        if not isinstance(data, dict):
            raise OIDCProviderError("OIDC token response must be a JSON object")
        id_token = data.get("id_token")
        if not isinstance(id_token, str) or not id_token:
            raise OIDCProviderError("OIDC token response did not include an ID token")
        access_token = data.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            access_token = None
        return id_token, access_token

    async def _verify_id_token(
        self,
        id_token: str,
        *,
        expected_nonce: str,
        discovery: Mapping[str, Any],
    ) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.InvalidTokenError as exc:
            raise OIDCProviderError("OIDC ID token is malformed") from exc
        alg = header.get("alg")
        if alg not in ALLOWED_ID_TOKEN_ALGORITHMS:
            raise OIDCProviderError("OIDC ID token uses an unsupported algorithm")
        kid = header.get("kid")
        if kid is not None and not isinstance(kid, str):
            raise OIDCProviderError("OIDC ID token has a malformed key id")
        jwks = await self._get_jwks()
        candidates = self._keys_for(jwks, kid=kid, alg=alg)
        if not candidates:
            # Key rotation: refresh once when an unknown kid is encountered.
            jwks = await self._get_jwks(force_refresh=True)
            candidates = self._keys_for(jwks, kid=kid, alg=alg)
        if not candidates:
            raise OIDCProviderError("No matching OIDC signing key for the ID token")
        options = {
            "require": ["exp", "iat", "iss", "aud", "sub", "nonce"],
            "verify_signature": True,
            "verify_exp": True,
            "verify_nbf": True,
            "verify_iat": True,
            "verify_iss": True,
            "verify_aud": True,
            "verify_sub": True,
        }
        claims: dict[str, Any] | None = None
        last_error: Exception | None = None
        for jwk in candidates:
            try:
                claims = jwt.decode(
                    id_token,
                    key=jwk.key,
                    algorithms=[alg],
                    audience=self._oidc.client_id,
                    issuer=self._oidc.issuer,
                    leeway=self._oidc.clock_skew_seconds,
                    options=options,
                )
                break
            except jwt.InvalidTokenError as exc:
                last_error = exc
                claims = None
        if claims is None:
            raise OIDCProviderError("OIDC ID token validation failed") from last_error
        token_nonce = claims.get("nonce")
        if not isinstance(token_nonce, str) or not constant_time_equals(token_nonce, expected_nonce):
            raise OIDCProviderError("OIDC ID token nonce does not match the login request")
        return claims

    async def _fetch_userinfo(
        self, discovery: Mapping[str, Any], *, access_token: str, expected_subject: str
    ) -> dict[str, Any] | None:
        """Best-effort userinfo fetch.

        Userinfo only fills claims the ID token does not contain (the ID token wins on
        conflict) and is ignored unless its ``sub`` matches. Failure never blocks login:
        the ID token is the authoritative authentication artefact.
        """

        endpoint = discovery.get("userinfo_endpoint")
        if not isinstance(endpoint, str) or not access_token:
            return None
        try:
            response = await self._client().get(
                endpoint,
                headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
            )
            if response.status_code != 200:
                return None
            data = response.json()
        except (httpx.HTTPError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        subject = data.get(self._oidc.subject_claim)
        if not isinstance(subject, str) or subject != expected_subject:
            return None
        return data

    async def complete_callback(
        self,
        *,
        code: str | None,
        state: str | None,
        state_cookie: str | None,
    ) -> OIDCCallbackResult:
        """Validate state, exchange the code with PKCE, verify the ID token/claims."""

        if not state_cookie or not isinstance(state_cookie, str):
            raise OIDCStateError("OIDC login state cookie is missing")
        if not state or not isinstance(state, str):
            raise OIDCStateError("OIDC state parameter is missing")
        login_state = self._state_codec.decode(state_cookie)
        if not constant_time_equals(login_state.state, state):
            raise OIDCStateError("OIDC state parameter does not match the login cookie")
        if not code or not isinstance(code, str):
            raise OIDCProviderError("OIDC authorization code is missing")

        discovery = await self._get_discovery()
        id_token, access_token = await self._exchange_code(
            code=code, code_verifier=login_state.code_verifier, discovery=discovery
        )
        id_claims = await self._verify_id_token(
            id_token, expected_nonce=login_state.nonce, discovery=discovery
        )
        merged_claims: dict[str, Any] = dict(id_claims)
        subject = id_claims.get(self._oidc.subject_claim)
        if access_token is not None and isinstance(subject, str) and subject:
            userinfo = await self._fetch_userinfo(
                discovery, access_token=access_token, expected_subject=subject
            )
            if userinfo is not None:
                # ID token claims take precedence; userinfo fills gaps only.
                merged_claims = {**userinfo, **id_claims}
        identity = resolve_oidc_identity(merged_claims, oidc=self._oidc, policy=self._policy)
        next_safe = sanitize_next_path(
            login_state.next_path,
            allowed_prefixes=self._policy.allowed_next_prefixes,
            default_path=self._policy.default_next_path,
        )
        return OIDCCallbackResult(identity=identity, next_path=next_safe)


__all__ = [
    "ALLOWED_ID_TOKEN_ALGORITHMS",
    "OIDCCallbackResult",
    "OIDCIdentity",
    "OIDCLoginStart",
    "OIDCLoginState",
    "OIDCService",
    "OIDCStateCodec",
    "generate_pkce_pair",
    "resolve_oidc_identity",
]
