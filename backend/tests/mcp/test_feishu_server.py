from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import logging
import time
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import yaml

from app.mcp_servers._common import PROJECT_ROOT, ServerConfigError, ToolFault
from app.mcp_servers.feishu_server import (
    FeishuLimits,
    FeishuReadOnlyBackend,
    FeishuSourceConfig,
    create_server,
    load_feishu_config,
    parse_feishu_config,
)
from tests.mcp.helpers import call_tool, decode_error, decode_success, list_tools

NOW = datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC)
API_BASE = "https://open.feishu.test/open-apis"
APP_ID = "cli_test_app_id"
APP_SECRET = "super-secret-feishu-app-secret"
TOKEN = "t-super-secret-tenant-token"
DOC_ID = "doccnPaymentDoc123"
OTHER_DOC_ID = "doccnOrderDoc456"
TOKEN_PATH = "/open-apis/auth/v3/tenant_access_token/internal"

RUNBOOK = "\n".join(
    [
        "# Payment Service Runbook",
        "Intro line.",
        "## Diagnosis",
        "Check connection pool waiting.",
        "## Rollback",
        "Revert the last deployment.",
        "## Contacts",
        "On-call owner.",
    ]
)
RUNBOOK_SECTIONS = [
    "# Payment Service Runbook",
    "## Diagnosis",
    "## Rollback",
    "## Contacts",
]


def _raw_config() -> dict[str, Any]:
    return {
        "version": "1.0.0",
        "api_base_url": API_BASE,
        "app_id": APP_ID,
        "app_secret": APP_SECRET,
        "timeout_seconds": 2,
        "documents": {
            "payment_service_runbook": {
                "document_id": DOC_ID,
                "title": "Payment Service Runbook",
            },
            "order_service_runbook": {
                "document_id": OTHER_DOC_ID,
                "title": "Order Service Runbook",
            },
        },
        "limits": {"max_content_chars": 200, "max_section_chars": 90},
    }


def make_config() -> FeishuSourceConfig:
    return parse_feishu_config(_raw_config())


def _with_limits(config: FeishuSourceConfig, **changes: Any) -> FeishuSourceConfig:
    return replace(config, limits=replace(config.limits, **changes))


def _token_ok() -> dict[str, Any]:
    return {"code": 0, "msg": "ok", "tenant_access_token": TOKEN, "expire": 7200}


def _raw_ok(content: str = RUNBOOK) -> dict[str, Any]:
    return {"code": 0, "msg": "success", "data": {"content": content}}


def _ok_handler(content: str = RUNBOOK) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == TOKEN_PATH:
            return httpx.Response(200, json=_token_ok())
        if (
            request.method == "GET"
            and path.startswith("/open-apis/docx/v1/documents/")
            and path.endswith("/raw_content")
        ):
            return httpx.Response(200, json=_raw_ok(content))
        return httpx.Response(500, json={"code": 500, "msg": "unexpected route"})

    return handler


def _make_backend(
    handler: Any, *, config: FeishuSourceConfig | None = None
) -> tuple[FeishuReadOnlyBackend, list[httpx.Request]]:
    requests: list[httpx.Request] = []

    async def recording(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        result = handler(request)
        if inspect.isawaitable(result):
            return await result
        return result

    backend = FeishuReadOnlyBackend(
        config or make_config(),
        clock=lambda: NOW,
        transport=httpx.MockTransport(recording),
    )
    return backend, requests


async def _doc_fault(backend: FeishuReadOnlyBackend, arguments: dict[str, Any]) -> ToolFault:
    with pytest.raises(ToolFault) as exc_info:
        await backend.get_document(arguments)
    return exc_info.value


def _raw_failure_handler(raw_response: Any) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json=_token_ok())
        return raw_response()

    return handler


def _token_failure_handler(token_response: Any) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return token_response()
        raise AssertionError("raw_content must not be requested without a valid token")

    return handler


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def test_checked_in_feishu_yaml_matches_expected_contract() -> None:
    raw = yaml.safe_load((PROJECT_ROOT / "config" / "sources" / "feishu.yaml").read_text(encoding="utf-8"))
    raw["app_id"] = ""
    raw["app_secret"] = ""
    for document in raw["documents"].values():
        document["document_id"] = ""
    config = parse_feishu_config(raw)

    assert config.version == "1.0.0"
    assert config.api_base_url == "https://open.feishu.cn/open-apis"
    assert set(config.documents) == {
        "order_service_runbook",
        "payment_service_runbook",
        "incident_response_guide",
    }
    assert config.documents["payment_service_runbook"].title == "Payment Service Runbook"
    assert config.documents["payment_service_runbook"].document_id == ""
    assert config.documents["incident_response_guide"].title == "Incident Response Guide"
    assert config.limits == FeishuLimits(max_content_chars=50000, max_section_chars=12000)
    assert config.timeout_seconds == 10
    assert config.app_id == ""
    assert config.app_secret == ""


def test_load_config_from_file(tmp_path: Any) -> None:
    path = tmp_path / "feishu.yaml"
    path.write_text(yaml.safe_dump(_raw_config()), encoding="utf-8")

    config = load_feishu_config(path)

    assert config.api_base_url == API_BASE
    assert config.documents["payment_service_runbook"].document_id == DOC_ID
    assert config.app_secret == APP_SECRET


@pytest.mark.parametrize(
    "mutate",
    [
        lambda raw: raw.update({"api_base_url": ""}),
        lambda raw: raw.update({"api_base_url": "http://open.feishu.test/open-apis"}),
        lambda raw: raw.update({"api_base_url": "https://user:pass@open.feishu.test/open-apis"}),
        lambda raw: raw.update({"api_base_url": "https://open.feishu.test/open-apis?debug=1"}),
        lambda raw: raw.update({"api_base_url": "ftp://open.feishu.test/open-apis"}),
        lambda raw: raw.update({"app_secret": "line1\nline2"}),
        lambda raw: raw.update({"timeout_seconds": 0}),
        lambda raw: raw.update({"documents": {}}),
        lambda raw: raw["documents"].update({"Bad Key": {"document_id": DOC_ID}}),
        lambda raw: raw["documents"]["payment_service_runbook"].update({"document_id": "../other-document"}),
        lambda raw: raw["documents"]["payment_service_runbook"].update({"document_id": "doccn/x?x=1"}),
        lambda raw: raw["documents"]["payment_service_runbook"].update({"title": ""}),
        lambda raw: raw["documents"]["payment_service_runbook"].update({"title": "bad\ntitle"}),
        lambda raw: raw["limits"].update({"max_content_chars": 0}),
        lambda raw: raw["limits"].update({"max_section_chars": 0}),
    ],
)
def test_parse_rejects_unsafe_or_malformed_configuration(mutate: Any) -> None:
    raw = _raw_config()
    mutate(raw)
    with pytest.raises(ServerConfigError):
        parse_feishu_config(raw)


def test_loopback_http_api_base_url_is_allowed() -> None:
    raw = _raw_config()
    raw["api_base_url"] = "http://127.0.0.1:9000/open-apis/"
    config = parse_feishu_config(raw)
    assert config.api_base_url == "http://127.0.0.1:9000/open-apis"


# ---------------------------------------------------------------------------
# Successful reads
# ---------------------------------------------------------------------------


async def test_get_document_exchanges_token_and_reads_raw_content() -> None:
    backend, requests = _make_backend(_ok_handler())

    payload = await backend.get_document({"document": "payment_service_runbook"})

    assert len(requests) == 2
    token_request, raw_request = requests
    assert token_request.method == "POST"
    assert token_request.url == httpx.URL(f"{API_BASE}/auth/v3/tenant_access_token/internal")
    assert token_request.url.query == b""
    assert json.loads(token_request.content) == {"app_id": APP_ID, "app_secret": APP_SECRET}
    assert "authorization" not in token_request.headers
    assert raw_request.method == "GET"
    assert raw_request.url.path == f"/open-apis/docx/v1/documents/{DOC_ID}/raw_content"
    assert raw_request.url.query == b""
    assert raw_request.headers["authorization"] == f"Bearer {TOKEN}"
    assert "x-api-key" not in raw_request.headers
    assert APP_SECRET not in str(raw_request.url)
    assert TOKEN not in str(raw_request.url)

    assert payload["source_system"] == "feishu"
    assert payload["resource"] == "feishu:payment_service_runbook"
    expected_version = "sha256:" + hashlib.sha256(RUNBOOK.encode("utf-8")).hexdigest()
    assert payload["resource_version"] == expected_version
    assert payload["observed_at"] == "2026-12-19T10:00:00Z"
    assert payload["is_simulated"] is False
    assert payload["document"] == "payment_service_runbook"
    assert payload["title"] == "Payment Service Runbook"
    assert payload["section"] is None
    assert payload["matched_section"] is None
    assert payload["content"] == RUNBOOK
    assert payload["content_chars"] == len(RUNBOOK)
    assert payload["total_chars"] == len(RUNBOOK)
    assert payload["document_chars"] == len(RUNBOOK)
    assert payload["truncated"] is False
    assert payload["sections"] == RUNBOOK_SECTIONS
    assert payload["sections_truncated"] is False
    serialized = json.dumps(payload, ensure_ascii=False)
    for secret in (APP_SECRET, TOKEN, DOC_ID):
        assert secret not in serialized


async def test_section_extraction_returns_bounded_section_but_hashes_full_document() -> None:
    backend, _requests = _make_backend(_ok_handler())

    payload = await backend.get_document({"document": "payment_service_runbook", "section": "Diagnosis"})

    expected_content = "## Diagnosis\nCheck connection pool waiting."
    assert payload["content"] == expected_content
    assert payload["section"] == "Diagnosis"
    assert payload["matched_section"] == "## Diagnosis"
    assert payload["content_chars"] == len(expected_content)
    assert payload["total_chars"] == len(expected_content)
    assert payload["document_chars"] == len(RUNBOOK)
    assert payload["truncated"] is False
    assert payload["sections"] == RUNBOOK_SECTIONS
    assert payload["resource_version"] == "sha256:" + hashlib.sha256(RUNBOOK.encode("utf-8")).hexdigest()

    rollback = await backend.get_document({"document": "payment_service_runbook", "section": "## Rollback"})
    assert rollback["content"] == "## Rollback\nRevert the last deployment."
    assert rollback["matched_section"] == "## Rollback"


async def test_document_alias_selects_configured_document_id() -> None:
    backend, requests = _make_backend(_ok_handler())

    payload = await backend.get_document({"document": "order_service_runbook"})

    assert requests[1].url.path == f"/open-apis/docx/v1/documents/{OTHER_DOC_ID}/raw_content"
    assert payload["resource"] == "feishu:order_service_runbook"
    assert payload["document"] == "order_service_runbook"
    assert payload["title"] == "Order Service Runbook"
    assert payload["content"] == RUNBOOK


async def test_content_and_section_truncation_limits_are_applied() -> None:
    config = _with_limits(make_config(), max_content_chars=20, max_section_chars=10)
    backend, _requests = _make_backend(_ok_handler(), config=config)

    full = await backend.get_document({"document": "payment_service_runbook"})
    assert full["content"] == RUNBOOK[:20]
    assert full["content_chars"] == 20
    assert full["total_chars"] == len(RUNBOOK)
    assert full["document_chars"] == len(RUNBOOK)
    assert full["truncated"] is True
    assert full["sections"] == RUNBOOK_SECTIONS
    assert full["resource_version"] == "sha256:" + hashlib.sha256(RUNBOOK.encode("utf-8")).hexdigest()

    selected = await backend.get_document({"document": "payment_service_runbook", "section": "Diagnosis"})
    full_section = "## Diagnosis\nCheck connection pool waiting."
    assert selected["content"] == full_section[:10]
    assert selected["content_chars"] == 10
    assert selected["total_chars"] == len(full_section)
    assert selected["document_chars"] == len(RUNBOOK)
    assert selected["truncated"] is True


async def test_empty_document_is_a_successful_empty_read() -> None:
    backend, _requests = _make_backend(_ok_handler(content=""))

    payload = await backend.get_document({"document": "payment_service_runbook"})

    assert payload["content"] == ""
    assert payload["content_chars"] == 0
    assert payload["total_chars"] == 0
    assert payload["document_chars"] == 0
    assert payload["truncated"] is False
    assert payload["sections"] == []
    assert payload["resource_version"] == "sha256:" + hashlib.sha256(b"").hexdigest()


async def test_missing_section_returns_not_found() -> None:
    backend, requests = _make_backend(_ok_handler())

    fault = await _doc_fault(backend, {"document": "payment_service_runbook", "section": "Missing Heading"})

    assert fault.code == "FEISHU_SECTION_NOT_FOUND"
    assert fault.category == "not_found"
    assert len(requests) == 2
    assert "Missing Heading" not in fault.message


# ---------------------------------------------------------------------------
# Argument validation and unconfigured state
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("arguments", "expected_code"),
    [
        ({"document": "unknown_document"}, "FEISHU_UNKNOWN_DOCUMENT"),
        ({"document": DOC_ID}, "FEISHU_UNKNOWN_DOCUMENT"),
        ({"document": "https://open.feishu.cn/docx/" + DOC_ID}, "FEISHU_UNKNOWN_DOCUMENT"),
        ({"document": "payment-service-runbook"}, "FEISHU_UNKNOWN_DOCUMENT"),
        ({"document": "payment_service_runbook", "document_id": DOC_ID}, "FEISHU_UNSUPPORTED_ARGUMENT"),
        ({"document": "payment_service_runbook", "url": "https://evil.test"}, "FEISHU_UNSUPPORTED_ARGUMENT"),
        ({}, "INVALID_ARGUMENT_TYPE"),
        ({"document": 123}, "INVALID_ARGUMENT_TYPE"),
        ({"document": "x" * 101}, "ARGUMENT_OUT_OF_RANGE"),
        ({"document": "payment_service_runbook", "section": ""}, "ARGUMENT_OUT_OF_RANGE"),
        ({"document": "payment_service_runbook", "section": "   "}, "FEISHU_INVALID_ARGUMENT"),
        ({"document": "payment_service_runbook", "section": 123}, "INVALID_ARGUMENT_TYPE"),
        ({"document": "payment_service_runbook", "section": "x" * 201}, "ARGUMENT_OUT_OF_RANGE"),
    ],
)
async def test_invalid_arguments_are_rejected_before_http(
    arguments: dict[str, Any], expected_code: str
) -> None:
    def unexpected(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Feishu must not be called for invalid arguments")

    backend, requests = _make_backend(unexpected)
    fault = await _doc_fault(backend, arguments)

    assert fault.code == expected_code
    assert fault.category == "invalid_arguments"
    assert requests == []


async def test_missing_credentials_return_not_configured_without_http() -> None:
    def unexpected(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Feishu must not be called when unconfigured")

    missing_app_id = _raw_config()
    missing_app_id["app_id"] = ""
    missing_app_secret = _raw_config()
    missing_app_secret["app_secret"] = ""
    for raw in (missing_app_id, missing_app_secret):
        backend, requests = _make_backend(unexpected, config=parse_feishu_config(raw))
        fault = await _doc_fault(backend, {"document": "payment_service_runbook"})
        assert fault.code == "FEISHU_NOT_CONFIGURED"
        assert fault.category == "not_configured"
        assert requests == []
        assert APP_SECRET not in fault.message

    raw = _raw_config()
    raw["documents"]["payment_service_runbook"]["document_id"] = ""
    backend, requests = _make_backend(unexpected, config=parse_feishu_config(raw))
    fault = await _doc_fault(backend, {"document": "payment_service_runbook"})
    assert fault.code == "FEISHU_DOCUMENT_NOT_CONFIGURED"
    assert fault.category == "not_configured"
    assert requests == []

    # Other documents remain usable when only one mapping is missing.
    other_backend, _other_requests = _make_backend(_ok_handler(), config=parse_feishu_config(raw))
    payload = await other_backend.get_document({"document": "order_service_runbook"})
    assert payload["document"] == "order_service_runbook"


# ---------------------------------------------------------------------------
# Token / upstream failures
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("token_response", "expected_code", "expected_category"),
    [
        (
            lambda: httpx.Response(200, json={"code": 10003, "msg": "invalid app_secret"}),
            "FEISHU_AUTH_FAILED",
            "upstream_error",
        ),
        (
            lambda: httpx.Response(200, json={"code": 0, "tenant_access_token": ""}),
            "FEISHU_INVALID_RESPONSE",
            "upstream_error",
        ),
        (
            lambda: httpx.Response(200, json={"code": 0, "tenant_access_token": "bad\ntoken"}),
            "FEISHU_INVALID_RESPONSE",
            "upstream_error",
        ),
        (
            lambda: httpx.Response(200, json={"code": 0}),
            "FEISHU_INVALID_RESPONSE",
            "upstream_error",
        ),
        (
            lambda: httpx.Response(500, json={"code": 1, "msg": "boom"}),
            "FEISHU_UPSTREAM_STATUS",
            "upstream_error",
        ),
        (
            lambda: httpx.Response(302, headers={"Location": "https://evil.test/token"}),
            "FEISHU_UPSTREAM_STATUS",
            "upstream_error",
        ),
        (
            lambda: httpx.Response(200, content=b"not-json"),
            "FEISHU_INVALID_RESPONSE",
            "upstream_error",
        ),
    ],
)
async def test_token_failures_are_structured_and_raw_content_is_not_requested(
    token_response: Any, expected_code: str, expected_category: str
) -> None:
    backend, requests = _make_backend(_token_failure_handler(token_response))

    fault = await _doc_fault(backend, {"document": "payment_service_runbook"})

    assert fault.code == expected_code
    assert fault.category == expected_category
    assert len(requests) == 1
    assert requests[0].url.host == "open.feishu.test"
    assert "evil.test" not in fault.message
    assert APP_SECRET not in fault.message
    assert TOKEN not in fault.message


@pytest.mark.parametrize(
    ("raw_response", "expected_code", "expected_category"),
    [
        (
            lambda: httpx.Response(404, json={"code": 1770002, "msg": "not found"}),
            "FEISHU_DOCUMENT_NOT_FOUND",
            "not_found",
        ),
        (
            lambda: httpx.Response(403, json={"code": 1770032, "msg": "forbidden"}),
            "FEISHU_ACCESS_DENIED",
            "upstream_error",
        ),
        (
            lambda: httpx.Response(500, json={"code": 1, "msg": "boom"}),
            "FEISHU_UPSTREAM_STATUS",
            "upstream_error",
        ),
        (
            lambda: httpx.Response(302, headers={"Location": "https://evil.test/raw"}),
            "FEISHU_UPSTREAM_STATUS",
            "upstream_error",
        ),
        (
            lambda: httpx.Response(200, json={"code": 1770002, "msg": "not found"}),
            "FEISHU_UPSTREAM_ERROR",
            "upstream_error",
        ),
        (
            lambda: httpx.Response(200, content=b"not-json"),
            "FEISHU_INVALID_RESPONSE",
            "upstream_error",
        ),
        (
            lambda: httpx.Response(200, json={"code": 0, "data": {}}),
            "FEISHU_INVALID_RESPONSE",
            "upstream_error",
        ),
        (
            lambda: httpx.Response(200, json={"code": 0, "data": {"content": 123}}),
            "FEISHU_INVALID_RESPONSE",
            "upstream_error",
        ),
    ],
)
async def test_raw_content_failures_are_structured_and_do_not_leak(
    raw_response: Any, expected_code: str, expected_category: str
) -> None:
    backend, requests = _make_backend(_raw_failure_handler(raw_response))

    fault = await _doc_fault(backend, {"document": "payment_service_runbook"})

    assert fault.code == expected_code
    assert fault.category == expected_category
    assert len(requests) == 2
    assert {request.url.host for request in requests} == {"open.feishu.test"}
    for text in (fault.message, json.dumps(fault.to_envelope())):
        assert TOKEN not in text
        assert APP_SECRET not in text
        assert "evil.test" not in text
        assert "forbidden" not in text
        assert "boom" not in text


async def test_timeout_is_enforced_across_token_and_raw_content() -> None:
    async def slow_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(200, json=_token_ok())
        await asyncio.sleep(5)
        return httpx.Response(200, json=_raw_ok())

    config = replace(make_config(), timeout_seconds=0.05)
    backend, _requests = _make_backend(slow_handler, config=config)
    started = time.perf_counter()

    fault = await _doc_fault(backend, {"document": "payment_service_runbook"})

    assert fault.code == "FEISHU_TIMEOUT"
    assert fault.category == "timeout"
    assert time.perf_counter() - started < 1.5


async def test_token_timeout_maps_to_timeout_category() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("token endpoint timed out", request=request)

    backend, requests = _make_backend(handler)
    fault = await _doc_fault(backend, {"document": "payment_service_runbook"})

    assert fault.code == "FEISHU_TIMEOUT"
    assert fault.category == "timeout"
    assert len(requests) == 1


async def test_connection_failure_maps_to_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    backend, requests = _make_backend(handler)
    fault = await _doc_fault(backend, {"document": "payment_service_runbook"})

    assert fault.code == "FEISHU_UNAVAILABLE"
    assert fault.category == "unavailable"
    assert len(requests) == 1
    assert APP_SECRET not in fault.message


async def test_oversized_upstream_response_is_rejected() -> None:
    huge_content = "x" * 1_100_000
    backend, _requests = _make_backend(_ok_handler(content=huge_content))

    fault = await _doc_fault(backend, {"document": "payment_service_runbook"})

    assert fault.code == "FEISHU_RESPONSE_TOO_LARGE"
    assert fault.category == "failed"


# ---------------------------------------------------------------------------
# MCP wiring and secret hygiene
# ---------------------------------------------------------------------------


async def test_mcp_tool_schema_and_success_envelope() -> None:
    backend, _requests = _make_backend(_ok_handler())
    server = create_server(make_config(), backend=backend)

    tools = await list_tools(server)
    assert [tool.name for tool in tools] == ["get_document"]
    tool = tools[0]
    assert tool.annotations is not None
    assert tool.annotations.readOnlyHint is True
    assert tool.annotations.destructiveHint is False
    assert tool.annotations.idempotentHint is True
    assert tool.annotations.openWorldHint is False
    schema = tool.inputSchema
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["document"]
    assert schema["properties"]["document"]["enum"] == [
        "order_service_runbook",
        "payment_service_runbook",
    ]
    assert schema["properties"]["section"]["maxLength"] == 200
    assert "payment_service_runbook (Payment Service Runbook)" in tool.description

    result = await call_tool(
        server, "get_document", {"document": "payment_service_runbook", "section": "Rollback"}
    )
    payload = decode_success(result)
    assert payload["source_system"] == "feishu"
    assert payload["content"] == "## Rollback\nRevert the last deployment."
    assert payload["matched_section"] == "## Rollback"
    assert result.structuredContent is None


async def test_mcp_error_envelopes_and_unknown_tool() -> None:
    def unexpected(request: httpx.Request) -> httpx.Response:
        raise AssertionError("Feishu must not be called for rejected requests")

    backend, requests = _make_backend(unexpected)
    server = create_server(make_config(), backend=backend)

    error = decode_error(await call_tool(server, "get_document", {"document": "unknown"}))
    assert set(error) == {"code", "message", "category"}
    assert error["code"] == "FEISHU_UNKNOWN_DOCUMENT"
    assert error["category"] == "invalid_arguments"
    assert requests == []

    error = decode_error(
        await call_tool(server, "get_document", {"document": "payment_service_runbook", "id": DOC_ID})
    )
    assert error["code"] == "FEISHU_UNSUPPORTED_ARGUMENT"
    assert DOC_ID not in json.dumps(error)
    assert requests == []

    error = decode_error(await call_tool(server, "get_document", None))
    assert error["code"] == "INVALID_ARGUMENT_TYPE"
    assert error["category"] == "invalid_arguments"

    error = decode_error(await call_tool(server, "search", {"document": "payment_service_runbook"}))
    assert error["code"] == "FEISHU_UNKNOWN_TOOL"
    assert requests == []

    with pytest.raises(ToolFault) as exc_info:
        await backend.dispatch("get_document", [])  # type: ignore[arg-type]
    assert exc_info.value.code == "INVALID_ARGUMENTS"


async def test_unexpected_exception_becomes_internal_error_without_details() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise RuntimeError("secret internal upstream detail")

    backend, _requests = _make_backend(handler)
    server = create_server(make_config(), backend=backend)

    result = await call_tool(server, "get_document", {"document": "payment_service_runbook"})
    error = decode_error(result)

    assert error["code"] == "FEISHU_INTERNAL_ERROR"
    assert error["category"] == "failed"
    assert "secret internal upstream detail" not in json.dumps(error)


async def test_credentials_are_not_written_to_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="app.mcp_servers.feishu_server")
    backend, _requests = _make_backend(_ok_handler())
    await backend.get_document({"document": "payment_service_runbook"})

    failing_backend, _requests = _make_backend(
        _token_failure_handler(lambda: httpx.Response(200, json={"code": 10003, "msg": "denied"}))
    )
    with pytest.raises(ToolFault):
        await failing_backend.get_document({"document": "payment_service_runbook"})

    assert APP_SECRET not in caplog.text
    assert TOKEN not in caplog.text
    assert "Bearer" not in caplog.text
