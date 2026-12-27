from __future__ import annotations

import asyncio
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

from app.mcp_servers import logs_server
from app.mcp_servers._common import PROJECT_ROOT, ServerConfigError, ToolFault
from app.mcp_servers.logs_server import (
    LogsReadOnlyBackend,
    LogsSourceConfig,
    create_server,
    load_logs_config,
    parse_logs_config,
    render_template,
)
from tests.mcp.helpers import call_tool, decode_error, decode_success, list_tools

NOW = datetime(2026, 12, 19, 10, 0, 0, tzinfo=UTC)
END_NS = int(NOW.timestamp() * 1_000_000_000)
SECRET_TOKEN = "super-secret-loki-token"


def _ns(seconds_ago: int) -> str:
    return str(END_NS - seconds_ago * 1_000_000_000)


def _raw_config() -> dict[str, Any]:
    return {
        "version": "1.0.0",
        "base_url": "https://loki.test",
        "token": SECRET_TOKEN,
        "tenant_id": "tenant-a",
        "timeout_seconds": 2,
        "verify_tls": True,
        "templates": {
            "timeout_logs": (
                '{service="{{service}}",environment="{{environment}}"} |~ "(?i)(timeout|deadline)"'
            ),
            "all_logs": '{service="{{service}}",environment="{{environment}}"}',
        },
        "limits": {"default": 2, "maximum": 3, "max_minutes": 60, "max_response_bytes": 65536},
    }


def make_config() -> LogsSourceConfig:
    return parse_logs_config(_raw_config())


def _with_limits(config: LogsSourceConfig, **changes: Any) -> LogsSourceConfig:
    return replace(config, limits=replace(config.limits, **changes))


def _loki_body(streams: list[tuple[dict[str, str], list[tuple[str, str]]]]) -> dict[str, Any]:
    return {
        "status": "success",
        "data": {
            "resultType": "streams",
            "result": [
                {"stream": labels, "values": [[ts, line] for ts, line in values]}
                for labels, values in streams
            ],
        },
    }


def _standard_body() -> dict[str, Any]:
    labels_a = {"service": "payment-service", "environment": "production", "pod": "pod-a"}
    labels_b = {"service": "payment-service", "environment": "production", "pod": "pod-b"}
    return _loki_body(
        [
            (labels_a, [(_ns(10), "newest timeout line"), (_ns(40), "oldest timeout line")]),
            (labels_b, [(_ns(20), "middle timeout line")]),
        ]
    )


def _make_backend(
    handler: Any, *, config: LogsSourceConfig | None = None
) -> tuple[LogsReadOnlyBackend, list[httpx.Request]]:
    requests: list[httpx.Request] = []

    async def recording(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        result = handler(request)
        if inspect.isawaitable(result):
            return await result
        return result

    backend = LogsReadOnlyBackend(
        config or make_config(),
        clock=lambda: NOW,
        transport=httpx.MockTransport(recording),
    )
    return backend, requests


async def _search_fault(backend: LogsReadOnlyBackend, arguments: dict[str, Any]) -> ToolFault:
    with pytest.raises(ToolFault) as exc_info:
        await backend.search(arguments)
    return exc_info.value


# ---------------------------------------------------------------------------
# Configuration / template helpers
# ---------------------------------------------------------------------------


def test_checked_in_logs_yaml_matches_expected_contract() -> None:
    raw = yaml.safe_load((PROJECT_ROOT / "config" / "sources" / "logs.yaml").read_text(encoding="utf-8"))
    raw["base_url"] = ""
    raw["token"] = ""
    raw["tenant_id"] = ""
    config = parse_logs_config(raw)

    assert config.version == "1.0.0"
    assert set(config.templates) == {"timeout_logs", "error_logs", "all_logs"}
    assert config.templates["timeout_logs"] == (
        '{service="{{service}}",environment="{{environment}}"} '
        '|~ "(?i)(timeout|timed out|deadline|connection pool)"'
    )
    assert config.limits.default == 50
    assert config.limits.maximum == 100
    assert config.limits.max_minutes == 1440
    assert config.limits.max_response_bytes == 2_097_152
    assert config.base_url == ""
    assert config.verify_tls is True


def test_load_config_from_file(tmp_path: Any) -> None:
    raw = _raw_config()
    raw["templates"] = {"all_logs": raw["templates"]["all_logs"]}
    path = tmp_path / "logs.yaml"
    path.write_text(yaml.safe_dump(raw), encoding="utf-8")

    config = load_logs_config(path)

    assert config.base_url == "https://loki.test"
    assert config.token == SECRET_TOKEN
    assert sorted(config.templates) == ["all_logs"]


@pytest.mark.parametrize(
    "mutate",
    [
        lambda raw: raw["templates"].update({"bad": '{service="{{secret}}"}'}),
        lambda raw: raw["templates"].update({"bad": '{service="{{service}"'}),
        lambda raw: raw.update({"base_url": "file:///etc/passwd"}),
        lambda raw: raw.update({"base_url": "https://user:pass@loki.test"}),
        lambda raw: raw.update({"base_url": "https://loki.test?x=1"}),
        lambda raw: raw.update({"token": "line1\nline2"}),
        lambda raw: raw.update({"tenant_id": "tenant a"}),
        lambda raw: raw.update({"verify_tls": "yes"}),
        lambda raw: raw.update({"timeout_seconds": 0}),
        lambda raw: raw.update({"templates": {}}),
        lambda raw: raw["limits"].update({"default": 10, "maximum": 5}),
        lambda raw: raw["limits"].update({"max_response_bytes": 0}),
    ],
)
def test_parse_rejects_unsafe_or_malformed_configuration(mutate: Any) -> None:
    raw = _raw_config()
    mutate(raw)
    with pytest.raises(ServerConfigError):
        parse_logs_config(raw)


def test_render_template_substitutes_validated_labels() -> None:
    rendered = render_template(
        '{service="{{service}}",environment="{{environment}}"}',
        service="order-service",
        environment="production",
    )
    assert rendered == '{service="order-service",environment="production"}'

    with pytest.raises(ServerConfigError):
        render_template('{service="{{tenant}}"}', service="order-service", environment="production")


@pytest.mark.parametrize(
    ("base_url", "expected"),
    [
        ("https://loki.test", "https://loki.test/loki/api/v1/query_range"),
        ("https://loki.test/", "https://loki.test/loki/api/v1/query_range"),
        ("https://loki.test/loki", "https://loki.test/loki/api/v1/query_range"),
        ("https://loki.test/loki/api/v1", "https://loki.test/loki/api/v1/query_range"),
        ("https://loki.test/gateway", "https://loki.test/gateway/loki/api/v1/query_range"),
    ],
)
def test_range_url_variants(base_url: str, expected: str) -> None:
    assert logs_server._range_url(base_url) == expected


# ---------------------------------------------------------------------------
# Successful search
# ---------------------------------------------------------------------------


async def test_search_renders_fixed_template_and_bounds_entries() -> None:
    backend, requests = _make_backend(lambda request: httpx.Response(200, json=_standard_body()))

    payload = await backend.search(
        {"service": "payment-service", "environment": "production", "template": "timeout_logs"}
    )

    assert len(requests) == 1
    request = requests[0]
    assert request.method == "GET"
    assert request.url.path == "/loki/api/v1/query_range"
    assert request.url.params["query"] == (
        '{service="payment-service",environment="production"} |~ "(?i)(timeout|deadline)"'
    )
    assert request.url.params["start"] == str(END_NS - 15 * 60 * 1_000_000_000)
    assert request.url.params["end"] == str(END_NS)
    assert request.url.params["limit"] == "3"
    assert request.url.params["direction"] == "backward"
    assert request.headers["authorization"] == f"Bearer {SECRET_TOKEN}"
    assert request.headers["x-scope-orgid"] == "tenant-a"

    assert payload["source_system"] == "logs"
    assert payload["resource"] == "logs:payment-service:production:timeout_logs"
    assert payload["resource_version"].startswith("sha256:")
    assert payload["observed_at"] == "2026-12-19T10:00:00Z"
    assert payload["is_simulated"] is False
    assert payload["service"] == "payment-service"
    assert payload["environment"] == "production"
    assert payload["template"] == "timeout_logs"
    assert payload["query"] == request.url.params["query"]
    assert payload["minutes"] == 15
    assert payload["start"] == "2026-12-19T09:45:00Z"
    assert payload["end"] == "2026-12-19T10:00:00Z"
    assert payload["limit"] == 2
    assert payload["count"] == 2
    assert payload["truncated"] is True
    assert [entry["line"] for entry in payload["entries"]] == [
        "newest timeout line",
        "middle timeout line",
    ]
    assert payload["entries"][0]["timestamp"] == "2026-12-19T09:59:50Z"
    assert payload["entries"][0]["timestamp_ns"] == _ns(10)
    assert payload["entries"][0]["labels"]["pod"] == "pod-a"
    assert payload["entries"][1]["labels"]["pod"] == "pod-b"
    assert SECRET_TOKEN not in json.dumps(payload, ensure_ascii=False)


async def test_search_fewer_entries_than_limit_is_not_truncated() -> None:
    body = _loki_body(
        [
            (
                {"service": "payment-service", "environment": "production"},
                [(_ns(5), "first"), (_ns(6), "second")],
            ),
        ]
    )
    backend, requests = _make_backend(lambda request: httpx.Response(200, json=body))

    payload = await backend.search(
        {
            "service": "payment-service",
            "environment": "production",
            "template": "all_logs",
            "minutes": 60,
            "limit": 2,
        }
    )

    assert payload["count"] == 2
    assert payload["truncated"] is False
    assert payload["minutes"] == 60
    assert payload["query"] == '{service="payment-service",environment="production"}'
    assert requests[0].url.params["start"] == str(END_NS - 60 * 60 * 1_000_000_000)
    assert requests[0].url.params["limit"] == "3"


async def test_search_empty_result_is_a_success() -> None:
    body = {"status": "success", "data": {"resultType": "streams", "result": []}}
    backend, _requests = _make_backend(lambda request: httpx.Response(200, json=body))

    payload = await backend.search(
        {"service": "payment-service", "environment": "production", "template": "all_logs"}
    )

    assert payload["entries"] == []
    assert payload["count"] == 0
    assert payload["truncated"] is False
    assert payload["resource_version"] == logs_server._entries_digest([])


async def test_label_heavy_streams_are_capped_and_flagged() -> None:
    labels = {"pod": "p" * 400}
    labels.update({f"label_{index}": "v" * 300 for index in range(40)})
    body = _loki_body([(labels, [(_ns(1), "line with oversized labels")])])
    backend, _requests = _make_backend(lambda request: httpx.Response(200, json=body))

    payload = await backend.search(
        {"service": "payment-service", "environment": "production", "template": "all_logs"}
    )

    entry = payload["entries"][0]
    assert len(entry["labels"]) == logs_server.MAX_LABEL_KEYS
    assert len(entry["labels"]["pod"]) == logs_server.MAX_LABEL_VALUE_CHARS
    assert all(
        len(key) <= logs_server.MAX_LABEL_KEY_CHARS and len(value) <= logs_server.MAX_LABEL_VALUE_CHARS
        for key, value in entry["labels"].items()
    )
    assert payload["truncated"] is True
    assert payload["count"] == 1


async def test_search_without_optional_credentials_sends_no_auth_headers() -> None:
    config = replace(make_config(), token="", tenant_id="")
    body = {"status": "success", "data": {"resultType": "streams", "result": []}}
    backend, requests = _make_backend(lambda request: httpx.Response(200, json=body), config=config)

    await backend.search({"service": "payment-service", "environment": "production", "template": "all_logs"})

    assert "authorization" not in requests[0].headers
    assert "x-scope-orgid" not in requests[0].headers


async def test_search_uses_configured_base_path() -> None:
    config = replace(make_config(), base_url="https://loki.test/loki")
    body = {"status": "success", "data": {"resultType": "streams", "result": []}}
    backend, requests = _make_backend(lambda request: httpx.Response(200, json=body), config=config)

    await backend.search({"service": "payment-service", "environment": "production", "template": "all_logs"})

    assert requests[0].url.path == "/loki/api/v1/query_range"


# ---------------------------------------------------------------------------
# Argument validation and configuration errors
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("arguments", "expected_code", "category"),
    [
        (
            {"service": "payment-service", "environment": "production", "template": "raw"},
            "LOGS_UNKNOWN_TEMPLATE",
            "invalid_arguments",
        ),
        (
            {"service": 'pay"} or {service="x', "environment": "production", "template": "all_logs"},
            "LOGS_INVALID_LABEL",
            "invalid_arguments",
        ),
        (
            {"service": "payment-service", "environment": 'prod" } or {x="y', "template": "all_logs"},
            "LOGS_INVALID_LABEL",
            "invalid_arguments",
        ),
        (
            {"service": "payment-service", "environment": "production", "template": "all_logs", "query": "*"},
            "LOGS_UNSUPPORTED_ARGUMENT",
            "invalid_arguments",
        ),
        ({"environment": "production", "template": "all_logs"}, "INVALID_ARGUMENT_TYPE", "invalid_arguments"),
        (
            {
                "service": "payment-service",
                "environment": "production",
                "template": "all_logs",
                "minutes": True,
            },
            "INVALID_ARGUMENT_TYPE",
            "invalid_arguments",
        ),
        (
            {"service": "payment-service", "environment": "production", "template": "all_logs", "minutes": 0},
            "ARGUMENT_OUT_OF_RANGE",
            "invalid_arguments",
        ),
        (
            {
                "service": "payment-service",
                "environment": "production",
                "template": "all_logs",
                "minutes": 61,
            },
            "ARGUMENT_OUT_OF_RANGE",
            "invalid_arguments",
        ),
        (
            {"service": "payment-service", "environment": "production", "template": "all_logs", "limit": 4},
            "ARGUMENT_OUT_OF_RANGE",
            "invalid_arguments",
        ),
        (
            {"service": "payment-service", "environment": "production", "template": "all_logs", "limit": 1.0},
            "INVALID_ARGUMENT_TYPE",
            "invalid_arguments",
        ),
        (
            {"service": "payment-service", "environment": "production", "template": "all_logs", "limit": 0},
            "ARGUMENT_OUT_OF_RANGE",
            "invalid_arguments",
        ),
        (
            {"service": "", "environment": "production", "template": "all_logs"},
            "ARGUMENT_OUT_OF_RANGE",
            "invalid_arguments",
        ),
    ],
)
async def test_invalid_arguments_are_rejected_before_any_upstream_call(
    arguments: dict[str, Any], expected_code: str, category: str
) -> None:
    def unexpected(request: httpx.Request) -> httpx.Response:
        raise AssertionError("upstream must not be called for invalid arguments")

    backend, requests = _make_backend(unexpected)
    fault = await _search_fault(backend, arguments)

    assert fault.code == expected_code
    assert fault.category == category
    assert requests == []


async def test_missing_base_url_returns_not_configured() -> None:
    config = replace(make_config(), base_url="")

    def unexpected(request: httpx.Request) -> httpx.Response:
        raise AssertionError("upstream must not be called when unconfigured")

    backend, requests = _make_backend(unexpected, config=config)
    fault = await _search_fault(
        backend, {"service": "payment-service", "environment": "production", "template": "all_logs"}
    )

    assert fault.code == "LOGS_NOT_CONFIGURED"
    assert fault.category == "not_configured"
    assert requests == []


async def test_invalid_filter_like_values_cannot_reach_logql() -> None:
    # ``render_template`` itself refuses unknown placeholders; service/environment are regex
    # validated before rendering. Verify the template itself only contains fixed structure.
    template = make_config().templates["timeout_logs"]
    rendered = render_template(template, service="payment-service", environment="production")
    assert rendered.count("{") == 1
    assert rendered.count("}") == 1
    assert "{{" not in rendered


# ---------------------------------------------------------------------------
# Upstream failures
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", [401, 403, 429, 500, 503])
async def test_upstream_http_errors_become_structured_faults(status: int) -> None:
    backend, requests = _make_backend(
        lambda request: httpx.Response(status, json={"error": "upstream says " + SECRET_TOKEN})
    )
    fault = await _search_fault(
        backend, {"service": "payment-service", "environment": "production", "template": "all_logs"}
    )

    assert fault.code == "LOGS_UPSTREAM_STATUS"
    assert fault.category == "upstream_error"
    assert str(status) in fault.message
    assert SECRET_TOKEN not in fault.message
    assert len(requests) == 1


async def test_redirects_are_not_followed_and_tokens_are_not_forwarded() -> None:
    backend, requests = _make_backend(
        lambda request: httpx.Response(302, headers={"Location": "https://evil.test/steal"})
    )
    fault = await _search_fault(
        backend, {"service": "payment-service", "environment": "production", "template": "all_logs"}
    )

    assert fault.code == "LOGS_UPSTREAM_STATUS"
    assert len(requests) == 1
    assert requests[0].url.host == "loki.test"
    assert "evil.test" not in fault.message


@pytest.mark.parametrize(
    ("content", "expected_code"),
    [
        (b"not-json", "LOGS_INVALID_RESPONSE"),
        (json.dumps({"status": "error", "data": "bad query"}).encode(), "LOGS_UPSTREAM_ERROR"),
        (
            json.dumps({"status": "success", "data": {"resultType": "matrix", "result": []}}).encode(),
            "LOGS_INVALID_RESPONSE",
        ),
        (
            json.dumps(
                {
                    "status": "success",
                    "data": {
                        "resultType": "streams",
                        "result": [{"stream": {"service": "x"}, "values": [["not-a-timestamp", "line"]]}],
                    },
                }
            ).encode(),
            "LOGS_INVALID_RESPONSE",
        ),
        (
            json.dumps(
                {
                    "status": "success",
                    "data": {
                        "resultType": "streams",
                        "result": [{"stream": {"service": 1}, "values": []}],
                    },
                }
            ).encode(),
            "LOGS_INVALID_RESPONSE",
        ),
        (
            json.dumps({"status": "success", "data": {"resultType": "streams", "result": "nope"}}).encode(),
            "LOGS_INVALID_RESPONSE",
        ),
        (
            json.dumps(
                {
                    "status": "success",
                    "data": {"resultType": "streams", "result": [{"stream": {}, "values": [["1"]]}]},
                }
            ).encode(),
            "LOGS_INVALID_RESPONSE",
        ),
    ],
)
async def test_malformed_upstream_payloads_are_not_treated_as_empty_results(
    content: bytes, expected_code: str
) -> None:
    backend, _requests = _make_backend(
        lambda request: httpx.Response(200, content=content, headers={"content-type": "application/json"})
    )
    fault = await _search_fault(
        backend, {"service": "payment-service", "environment": "production", "template": "all_logs"}
    )
    assert fault.code == expected_code
    assert fault.category == "upstream_error"


async def test_upstream_timeout_exception_maps_to_timeout_category() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("upstream timed out", request=request)

    backend, _requests = _make_backend(handler)
    fault = await _search_fault(
        backend, {"service": "payment-service", "environment": "production", "template": "all_logs"}
    )
    assert fault.code == "LOGS_TIMEOUT"
    assert fault.category == "timeout"


async def test_wall_clock_timeout_is_enforced() -> None:
    async def slow_handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(5)
        return httpx.Response(
            200, json={"status": "success", "data": {"resultType": "streams", "result": []}}
        )

    config = replace(make_config(), timeout_seconds=0.05)
    backend, _requests = _make_backend(slow_handler, config=config)
    started = time.perf_counter()
    fault = await _search_fault(
        backend, {"service": "payment-service", "environment": "production", "template": "all_logs"}
    )

    assert fault.code == "LOGS_TIMEOUT"
    assert fault.category == "timeout"
    assert time.perf_counter() - started < 1.5


async def test_connection_failure_maps_to_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    backend, _requests = _make_backend(handler)
    fault = await _search_fault(
        backend, {"service": "payment-service", "environment": "production", "template": "all_logs"}
    )
    assert fault.code == "LOGS_UNAVAILABLE"
    assert fault.category == "unavailable"
    assert SECRET_TOKEN not in fault.message


# ---------------------------------------------------------------------------
# Size limits
# ---------------------------------------------------------------------------


async def test_upstream_response_size_limit_is_enforced() -> None:
    body = _loki_body(
        [
            (
                {"service": "payment-service", "environment": "production"},
                [(_ns(1), "X" * 400)],
            )
        ]
    )
    config = _with_limits(make_config(), max_response_bytes=260)
    backend, _requests = _make_backend(lambda request: httpx.Response(200, json=body), config=config)
    fault = await _search_fault(
        backend, {"service": "payment-service", "environment": "production", "template": "all_logs"}
    )
    assert fault.code == "LOGS_RESPONSE_TOO_LARGE"
    assert fault.category == "failed"


async def test_oversized_output_is_trimmed_within_configured_bytes() -> None:
    long_line = "L" * 600
    body = _loki_body(
        [
            (
                {"service": "payment-service", "environment": "production", "pod": "pod-a"},
                [(_ns(1), long_line)],
            )
        ]
    )
    raw = json.dumps(body, separators=(",", ":"))
    assert len(raw.encode("utf-8")) < 900
    config = _with_limits(make_config(), default=1, maximum=1, max_response_bytes=900)
    backend, _requests = _make_backend(
        lambda request: httpx.Response(200, content=raw.encode("utf-8")), config=config
    )

    payload = await backend.search(
        {"service": "payment-service", "environment": "production", "template": "all_logs"}
    )

    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    assert len(encoded.encode("utf-8")) <= 900
    assert payload["count"] == 1
    assert payload["truncated"] is True
    assert len(payload["entries"][0]["line"]) < len(long_line)
    assert payload["resource_version"] == logs_server._entries_digest(payload["entries"])


def test_fit_entries_drops_oldest_entries_first() -> None:
    base = {"source_system": "logs", "resource_version": "sha256:" + "0" * 64}
    entries = [
        {"line": "A" * 100, "labels": {}, "timestamp": "t", "timestamp_ns": "1"},
        {"line": "B" * 100, "labels": {}, "timestamp": "t", "timestamp_ns": "2"},
        {"line": "C" * 100, "labels": {}, "timestamp": "t", "timestamp_ns": "3"},
    ]
    fitted, truncated = logs_server._fit_entries(base, entries, truncated=False, max_bytes=320)
    assert truncated is True
    assert len(fitted) < 3
    # Dropping always removes from the end (oldest entries, since entries are newest first).
    assert [entry["line"][0] for entry in fitted] == ["A", "B"][: len(fitted)]


# ---------------------------------------------------------------------------
# MCP wiring and secret hygiene
# ---------------------------------------------------------------------------


async def test_mcp_tool_schema_and_success_envelope() -> None:
    body = {"status": "success", "data": {"resultType": "streams", "result": []}}
    backend, _requests = _make_backend(lambda request: httpx.Response(200, json=body))
    config = make_config()
    server = create_server(config, backend=backend)

    tools = await list_tools(server)
    assert [tool.name for tool in tools] == ["search"]
    tool = tools[0]
    assert tool.annotations is not None
    assert tool.annotations.readOnlyHint is True
    assert tool.annotations.destructiveHint is False
    assert tool.annotations.idempotentHint is True
    assert tool.annotations.openWorldHint is False
    schema = tool.inputSchema
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["service", "environment", "template"]
    assert schema["properties"]["template"]["enum"] == ["all_logs", "timeout_logs"]
    assert schema["properties"]["limit"]["maximum"] == 3
    assert schema["properties"]["minutes"]["default"] == 15

    result = await call_tool(
        server,
        "search",
        {"service": "payment-service", "environment": "production", "template": "all_logs"},
    )
    payload = decode_success(result)
    assert payload["source_system"] == "logs"
    assert payload["count"] == 0
    assert result.structuredContent is None


async def test_mcp_error_envelopes_are_structured_and_do_not_leak() -> None:
    def unexpected(request: httpx.Request) -> httpx.Response:
        raise AssertionError("upstream must not be called")

    backend, _requests = _make_backend(unexpected)
    server = create_server(make_config(), backend=backend)

    result = await call_tool(
        server,
        "search",
        {"service": "payment-service", "environment": "production", "template": "nope"},
    )
    error = decode_error(result)
    assert set(error) == {"code", "message", "category"}
    assert error["code"] == "LOGS_UNKNOWN_TEMPLATE"
    assert error["category"] == "invalid_arguments"
    assert SECRET_TOKEN not in json.dumps(error)

    error = decode_error(await call_tool(server, "search", None))
    assert error["code"] == "INVALID_ARGUMENT_TYPE"
    assert error["category"] == "invalid_arguments"
    error = decode_error(
        await call_tool(
            server,
            "read",
            {"service": "payment-service", "environment": "production", "template": "all_logs"},
        )
    )
    assert error["code"] == "LOGS_UNKNOWN_TOOL"

    with pytest.raises(ToolFault) as exc_info:
        await backend.dispatch("search", [])  # type: ignore[arg-type]
    assert exc_info.value.code == "INVALID_ARGUMENTS"


async def test_secrets_are_not_written_to_logs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="app.mcp_servers.logs_server")
    body = {"status": "success", "data": {"resultType": "streams", "result": []}}
    backend, _requests = _make_backend(lambda request: httpx.Response(200, json=body))

    await backend.search({"service": "payment-service", "environment": "production", "template": "all_logs"})
    error_backend, _requests = _make_backend(lambda request: httpx.Response(500))
    with pytest.raises(ToolFault):
        await error_backend.search(
            {"service": "payment-service", "environment": "production", "template": "all_logs"}
        )

    assert SECRET_TOKEN not in caplog.text
    assert "Bearer" not in caplog.text
