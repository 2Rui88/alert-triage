"""Shared fixtures for auth tests: fake clock, fake OIDC IdP, test app, env factories.

The temporary ``ApplicationError`` -> unified JSON error handler defined here exists only
for these tests; production mapping lives in the lead's ``app.main`` / error module.
"""

from __future__ import annotations

import base64
import hashlib
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.api.routes.auth import router as auth_router
from app.auth import (
    AuthService,
    InMemorySessionRepository,
    RBACPolicy,
    create_auth_service,
    load_rbac,
)
from app.auth.errors import OIDC_STATE_INVALID
from app.core.errors import ApplicationError
from app.domain.models import Session
from app.settings import DevUserConfig, Settings, load_settings


# -- deterministic clock ---------------------------------------------------------------
class FakeClock:
    """Injectable UTC clock. ID-token time checks still use real time (PyJWT)."""

    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 1, 15, 12, 0, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, **kwargs: float) -> datetime:
        self._now = self._now + timedelta(**kwargs)
        return self._now


# -- fake OIDC provider ----------------------------------------------------------------
def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_int(value: int) -> str:
    return _b64url(value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big"))


class FakeIdP:
    """In-process OIDC provider speaking to an injected ``httpx.MockTransport``."""

    def __init__(self, issuer: str = "https://idp.test.invalid") -> None:
        self.issuer = issuer.rstrip("/")
        self.authorization_endpoint = f"{self.issuer}/authorize"
        self.token_endpoint = f"{self.issuer}/token"
        self.jwks_uri = f"{self.issuer}/jwks"
        self.userinfo_endpoint = f"{self.issuer}/userinfo"

        self.discovery_requests = 0
        self.jwks_requests = 0
        self.token_requests = 0
        self.userinfo_requests = 0
        self.token_forms: list[dict[str, str]] = []
        self.last_authorize_params: dict[str, str] = {}
        self.expected_nonce: str | None = None

        # Behaviour overrides for failure-path tests.
        self.discovery_override: dict[str, Any] = {}
        self.jwks_override: dict[str, Any] | None = None
        self.token_error_status: int | None = None
        self.token_error_body: dict[str, Any] = {
            "error": "invalid_grant",
            "error_description": "super-secret-provider-detail",
        }
        self.token_extra: dict[str, Any] = {}
        self.omit_id_token = False
        self.userinfo: dict[str, Any] | None = None
        self.userinfo_status = 200
        self.signing_kid = "rsa-1"
        self.algorithm_override: str | None = None
        self.nonce_override: str | None = None
        self.omit_nonce = False
        self.issuer_override: str | None = None
        self.audience_override: str | list[str] | None = None
        self.iat_offset_seconds = 0
        self.exp_offset_seconds = 300
        self.nbf_offset_seconds: int | None = None
        self.corrupt_signature = False
        self.claims: dict[str, Any] = {}

        self._keys: dict[str, tuple[Any, str]] = {}
        self._jwk_docs: dict[str, dict[str, Any]] = {}
        self.add_rsa_key("rsa-1")
        self.add_ec_key("ec-1")

    # -- key material ------------------------------------------------------------------
    def _register_key(self, kid: str, alg: str, private_key: Any, jwk: dict[str, Any]) -> None:
        self._keys[kid] = (private_key, alg)
        self._jwk_docs[kid] = jwk

    def add_rsa_key(self, kid: str = "rsa-1") -> None:
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        numbers = private_key.public_key().public_numbers()
        jwk = {
            "kty": "RSA",
            "kid": kid,
            "use": "sig",
            "alg": "RS256",
            "n": _b64url_int(numbers.n),
            "e": _b64url_int(numbers.e),
        }
        self._register_key(kid, "RS256", private_key, jwk)

    def add_ec_key(self, kid: str = "ec-1") -> None:
        private_key = ec.generate_private_key(ec.SECP256R1())
        numbers = private_key.public_key().public_numbers()
        jwk = {
            "kty": "EC",
            "kid": kid,
            "use": "sig",
            "alg": "ES256",
            "crv": "P-256",
            "x": _b64url(numbers.x.to_bytes(32, "big")),
            "y": _b64url(numbers.y.to_bytes(32, "big")),
        }
        self._register_key(kid, "ES256", private_key, jwk)

    # -- browser side ------------------------------------------------------------------
    def authorize(self, authorization_url: str, claims: dict[str, Any] | None = None) -> dict[str, str]:
        """Record the authorization request as a real IdP would and return its params."""

        parts = urlsplit(authorization_url)
        params = dict(parse_qsl(parts.query, keep_blank_values=True))
        self.last_authorize_params = params
        self.expected_nonce = params.get("nonce")
        if claims is not None:
            self.claims = dict(claims)
        return params

    @staticmethod
    def pkce_matches(form: dict[str, str], challenge: str) -> bool:
        verifier = form.get("code_verifier", "")
        digest = hashlib.sha256(verifier.encode("ascii")).digest()
        return _b64url(digest) == challenge

    # -- token signing -----------------------------------------------------------------
    def build_id_token(self) -> str:
        now = int(time.time())
        claims: dict[str, Any] = {
            "sub": "alice",
            "name": "Alice Example",
            "email": "alice@example.test",
            "groups": ["alert-triage-responders"],
            "tenant_id": "tenant-a",
            "allowed_services": ["checkout"],
            "aud": "alert-triage-test",
            "iss": self.issuer,
            "iat": now + self.iat_offset_seconds,
            "exp": now + self.exp_offset_seconds,
        }
        claims.update(self.claims)
        if self.issuer_override is not None:
            claims["iss"] = self.issuer_override
        if self.audience_override is not None:
            claims["aud"] = self.audience_override
        if self.omit_nonce:
            claims.pop("nonce", None)
        elif self.nonce_override is not None:
            claims["nonce"] = self.nonce_override
        elif self.expected_nonce is not None:
            claims["nonce"] = self.expected_nonce
        if self.nbf_offset_seconds is not None:
            claims["nbf"] = now + self.nbf_offset_seconds

        key_kid = self.signing_kid if self.signing_kid in self._keys else "rsa-1"
        private_key, alg = self._keys[key_kid]
        if self.algorithm_override is not None:
            token = jwt.encode(
                claims,
                "attacker-shared-secret",
                algorithm=self.algorithm_override,
                headers={"kid": self.signing_kid},
            )
        else:
            token = jwt.encode(claims, private_key, algorithm=alg, headers={"kid": self.signing_kid})
        if self.corrupt_signature:
            head, payload, signature = token.split(".")
            flipped = ("A" if signature[0] != "A" else "B") + signature[1:]
            token = f"{head}.{payload}.{flipped}"
        return token

    # -- HTTP handler ------------------------------------------------------------------
    def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/.well-known/openid-configuration":
            self.discovery_requests += 1
            document: dict[str, Any] = {
                "issuer": self.issuer,
                "authorization_endpoint": self.authorization_endpoint,
                "token_endpoint": self.token_endpoint,
                "jwks_uri": self.jwks_uri,
                "userinfo_endpoint": self.userinfo_endpoint,
                "response_types_supported": ["code"],
                "subject_types_supported": ["public"],
                "id_token_signing_alg_values_supported": ["RS256", "ES256"],
            }
            document.update(self.discovery_override)
            return httpx.Response(200, json=document)
        if path == "/jwks":
            self.jwks_requests += 1
            if self.jwks_override is not None:
                return httpx.Response(200, json=self.jwks_override)
            return httpx.Response(200, json={"keys": list(self._jwk_docs.values())})
        if path == "/token":
            self.token_requests += 1
            form = dict(parse_qsl(request.content.decode("utf-8"), keep_blank_values=True))
            self.token_forms.append(form)
            if self.token_error_status is not None:
                return httpx.Response(self.token_error_status, json=self.token_error_body)
            payload: dict[str, Any] = {
                "access_token": "fake-access-token",
                "token_type": "Bearer",
                "expires_in": 300,
            }
            if not self.omit_id_token:
                payload["id_token"] = self.build_id_token()
            payload.update(self.token_extra)
            return httpx.Response(200, json=payload)
        if path == "/userinfo":
            self.userinfo_requests += 1
            if self.userinfo is None:
                return httpx.Response(404, json={"error": "not_found"})
            return httpx.Response(self.userinfo_status, json=self.userinfo)
        return httpx.Response(404, json={"error": "not_found"})


@dataclass
class OIDCFlow:
    """Small convenience wrapper driving a full browser-like OIDC round trip."""

    idp: FakeIdP
    client: httpx.AsyncClient

    async def start(
        self, *, next_path: str | None = None, claims: dict[str, Any] | None = None
    ) -> tuple[httpx.Response, dict[str, str]]:
        params = {"next": next_path} if next_path is not None else None
        response = await self.client.get("/api/v1/auth/oidc/login", params=params)
        assert response.status_code == 302, response.text
        authorization_url = response.headers["location"]
        return response, self.idp.authorize(authorization_url, claims=claims)

    async def callback(self, auth_params: dict[str, str], *, code: str = "test-auth-code") -> httpx.Response:
        return await self.client.get(
            "/api/v1/auth/oidc/callback",
            params={"code": code, "state": auth_params.get("state", "")},
        )

    async def login(
        self, *, next_path: str | None = None, claims: dict[str, Any] | None = None
    ) -> tuple[dict[str, str], httpx.Response]:
        _, auth_params = await self.start(next_path=next_path, claims=claims)
        return auth_params, await self.callback(auth_params)


# -- app wiring ------------------------------------------------------------------------
def build_test_app(service: AuthService) -> FastAPI:
    """Minimal FastAPI app with the auth router and a contract-shaped error handler."""

    app = FastAPI()
    app.state.auth_service = service
    app.include_router(auth_router, prefix=service.settings.app.api_prefix)

    @app.exception_handler(ApplicationError)
    async def _application_error_handler(request: Request, exc: ApplicationError) -> JSONResponse:
        request_id = (
            getattr(request.state, "request_id", None)
            or request.headers.get("X-Request-ID")
            or "test-request-id"
        )
        error: dict[str, Any] = {
            "code": exc.code,
            "message": exc.message,
            "request_id": request_id,
        }
        if exc.details is not None:
            error["details"] = exc.details
        return JSONResponse(status_code=exc.http_status, content={"error": error})

    return app


def make_oidc_settings(
    base: Settings,
    *,
    frontend_base_url: str = "https://app.example.test",
    secure_cookie: bool | None = None,
    issuer: str = "https://idp.test.invalid",
    client_id: str = "alert-triage-test",
    jwks_cache_seconds: int = 300,
    environment: str | None = None,
    dev_users: list[DevUserConfig] | None = None,
) -> Settings:
    """Return an OIDC-mode copy of the test settings (bypasses production env checks)."""

    if secure_cookie is None:
        secure_cookie = environment == "production"
    oidc = base.auth.oidc.model_copy(
        update={
            "issuer": issuer,
            "client_id": client_id,
            "jwks_cache_seconds": jwks_cache_seconds,
        }
    )
    auth = base.auth.model_copy(
        update={
            "mode": "oidc",
            "oidc": oidc,
            "dev_users": list(dev_users) if dev_users is not None else [],
        }
    )
    app_config = base.app.model_copy(update={"frontend_base_url": frontend_base_url})
    if environment is not None:
        app_config = app_config.model_copy(update={"environment": environment})
    security = base.security.model_copy(update={"session_cookie_secure": secure_cookie})
    return base.model_copy(update={"auth": auth, "app": app_config, "security": security})


def make_dev_settings(
    base: Settings,
    *,
    dev_users: list[DevUserConfig] | None = None,
    role_mapping_file: str | None = None,
    secure_cookie: bool | None = None,
    environment: str | None = None,
    mode: str | None = None,
    frontend_base_url: str | None = None,
) -> Settings:
    """Return a modified dev settings copy for edge-case tests."""

    updates: dict[str, Any] = {}
    if dev_users is not None:
        updates["dev_users"] = list(dev_users)
    if mode is not None:
        updates["mode"] = mode
    if role_mapping_file is not None:
        updates["oidc"] = base.auth.oidc.model_copy(update={"role_mapping_file": role_mapping_file})
    auth = base.auth.model_copy(update=updates) if updates else base.auth
    app_config = base.app
    if environment is not None:
        app_config = app_config.model_copy(update={"environment": environment})
    if frontend_base_url is not None:
        app_config = app_config.model_copy(update={"frontend_base_url": frontend_base_url})
    security = base.security
    if secure_cookie is not None:
        security = security.model_copy(update={"session_cookie_secure": secure_cookie})
    return base.model_copy(update={"auth": auth, "app": app_config, "security": security})


# -- fixtures --------------------------------------------------------------------------
@pytest.fixture(scope="session")
def base_settings() -> Settings:
    return load_settings(environment="test", environ={})


@pytest.fixture(scope="session")
def rbac_policy(base_settings: Settings) -> RBACPolicy:
    return load_rbac(settings=base_settings)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def clock_factory():
    return FakeClock


@pytest.fixture
def idp_factory():
    return FakeIdP


@pytest.fixture
def settings_factory():
    return make_oidc_settings


@pytest.fixture
def dev_settings_factory():
    return make_dev_settings


@pytest.fixture
def app_factory():
    return build_test_app


@pytest.fixture
def flow_factory():
    return OIDCFlow


@pytest.fixture
async def dev_env(
    base_settings: Settings, rbac_policy: RBACPolicy, clock: FakeClock
) -> AsyncIterator[SimpleNamespace]:
    repo = InMemorySessionRepository()
    service = create_auth_service(base_settings, repo, clock=clock, rbac=rbac_policy)
    app = build_test_app(service)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield SimpleNamespace(
            client=client,
            service=service,
            repo=repo,
            clock=clock,
            app=app,
            settings=base_settings,
            rbac=rbac_policy,
        )
    await service.aclose()


@pytest.fixture
async def oidc_env(
    base_settings: Settings, rbac_policy: RBACPolicy, clock: FakeClock
) -> AsyncIterator[SimpleNamespace]:
    settings = make_oidc_settings(base_settings)
    idp = FakeIdP(issuer=settings.auth.oidc.issuer)
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(idp.handle))
    repo = InMemorySessionRepository()
    service = create_auth_service(settings, repo, clock=clock, rbac=rbac_policy, http_client=http_client)
    app = build_test_app(service)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield SimpleNamespace(
            client=client,
            service=service,
            repo=repo,
            clock=clock,
            app=app,
            settings=settings,
            rbac=rbac_policy,
            idp=idp,
            http_client=http_client,
        )
    await service.aclose()
    await http_client.aclose()


@pytest.fixture
def oidc_flow(oidc_env: SimpleNamespace) -> OIDCFlow:
    return OIDCFlow(oidc_env.idp, oidc_env.client)


@pytest.fixture
def dev_user_factory():
    def _make(
        user_id: str,
        *,
        roles: list[str] | None = None,
        tenant_id: str = "default",
        allowed_services: list[str] | None = None,
        display_name: str | None = None,
    ) -> DevUserConfig:
        return DevUserConfig(
            id=user_id,
            display_name=display_name or user_id,
            email=f"{user_id}@example.invalid",
            tenant_id=tenant_id,
            roles=roles if roles is not None else ["viewer"],
            allowed_services=allowed_services,
        )

    return _make


# Re-exported helper names used by tests through imports from this conftest are
# intentionally avoided; tests consume fixtures/factories instead.
__all__ = [
    "FakeClock",
    "FakeIdP",
    "OIDCFlow",
    "OIDC_STATE_INVALID",
    "Session",
    "build_test_app",
    "make_dev_settings",
    "make_oidc_settings",
]
